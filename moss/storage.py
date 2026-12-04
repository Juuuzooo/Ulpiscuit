"""Folder-local SQLite storage and recoverable two-step turn publication."""

import json
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import timezone
from pathlib import Path
from uuid import uuid4

from . import data_control, long_term, maintenance, memory_records, short_term, turn_memory
from .errors import ConflictError, ModelError
from .judgment import validate_final_reply
from .persona import read_persona
from .summary import validate_handoff, validate_summary


_APP_ID = 0x4D4F5353  # MOSS
_SCHEMA_VERSION = 7
_LEGACY_MODE = "旧版工作区 · 模型来源未知"
AREAS = ("short_term", "long_term", "personality", "behavior", "notes")
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")

# The model's latest-turn slot and the user-facing transcript have separate lifetimes.
_SCHEMA = (
    """CREATE TABLE turns (
           request_id TEXT PRIMARY KEY NOT NULL,
           received_at TEXT NOT NULL,
           committed_at TEXT,
           model_identity TEXT,
           model_mode TEXT NOT NULL
       )""",
    """CREATE TABLE latest (
           slot INTEGER PRIMARY KEY CHECK(slot = 1),
           request_id TEXT NOT NULL REFERENCES turns,
           message TEXT NOT NULL,
           reply TEXT NOT NULL
       )""",
    """CREATE TABLE pending (
           slot INTEGER PRIMARY KEY CHECK(slot = 1),
           request_id TEXT NOT NULL REFERENCES turns,
           message TEXT NOT NULL,
           draft TEXT
       )""",
    """CREATE TABLE operations (
           id INTEGER PRIMARY KEY,
           request_id TEXT NOT NULL REFERENCES turns,
           step TEXT NOT NULL,
           status TEXT NOT NULL,
           reason TEXT NOT NULL,
           occurred_at TEXT NOT NULL
       )""",
    "CREATE TABLE areas (area TEXT PRIMARY KEY NOT NULL)",
    """CREATE TABLE memory_versions (
           record_id TEXT NOT NULL,
           version INTEGER NOT NULL CHECK(version >= 1),
           area TEXT NOT NULL REFERENCES areas,
           content TEXT NOT NULL,
           origin TEXT NOT NULL CHECK(origin IN ('user_statement','model_inference','owner_setting')),
           source_turn TEXT REFERENCES turns,
           active INTEGER NOT NULL CHECK(active IN (0,1)),
           PRIMARY KEY (record_id, version)
       )""",
    """CREATE UNIQUE INDEX current_memory_version
           ON memory_versions(record_id) WHERE active = 1""",
    """CREATE TABLE memory_links (
           from_id TEXT NOT NULL, from_version INTEGER NOT NULL,
           to_id TEXT NOT NULL, to_version INTEGER NOT NULL,
           relation TEXT NOT NULL,
           PRIMARY KEY(from_id, from_version, to_id, to_version, relation),
           FOREIGN KEY(from_id, from_version) REFERENCES memory_versions(record_id, version),
           FOREIGN KEY(to_id, to_version) REFERENCES memory_versions(record_id, version)
       )""",
)

_MAINTENANCE_SCHEMA = (
    """CREATE TABLE maintenance_operations (
           id INTEGER PRIMARY KEY,
           operation_id TEXT NOT NULL, cycle_id TEXT NOT NULL,
           status TEXT NOT NULL CHECK(status IN ('ok', 'failed')),
           reason TEXT NOT NULL, error_code TEXT, occurred_at TEXT NOT NULL
       )""",
    """CREATE UNIQUE INDEX completed_maintenance_cycle
           ON maintenance_operations(operation_id, cycle_id) WHERE status='ok'""",
)


def _maintenance_sql_access(action, table, _detail, database, _trigger):
    # Callbacks can read the workspace and change memory, while the host owns
    # transaction boundaries, the schema and the success receipt.
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE):
        return sqlite3.SQLITE_OK
    if database == "main" and action == sqlite3.SQLITE_READ and table != "conversation_history":
        return sqlite3.SQLITE_OK
    if (database == "main" and table == "memory_clock" and _trigger in turn_memory.CLOCK_TRIGGERS
            and action == sqlite3.SQLITE_UPDATE):
        return sqlite3.SQLITE_OK
    if (database == "main" and table in ("memory_versions", "memory_links")
            and action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE)):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _now(clock):
    moment = clock()
    if moment.utcoffset() is None:
        raise ValueError("时钟必须提供带时区的时间。")
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _row(connection, query):
    row = connection.execute(query).fetchone()
    return dict(row) if row is not None else None


def _latest(connection):
    return _row(connection, """SELECT request_id, message, reply, model_mode
                               FROM latest JOIN turns USING(request_id)""")


def _schema_info(connection):
    app_id = connection.execute("PRAGMA application_id").fetchone()[0]
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    return app_id, version


def _log(connection, request_id, step, status, reason, at):
    connection.execute(
        """INSERT INTO operations(request_id, step, status, reason, occurred_at)
           VALUES(?, ?, ?, ?, ?)""",
        (request_id, step, status, reason, at),
    )


def _publish_reply(connection, request_id, message, reply, at, *, plan=None):
    connection.execute("UPDATE turns SET committed_at=? WHERE request_id=?", (at, request_id))
    if plan is not None:
        memory_records.apply(connection, request_id, message, plan["context"][0], plan["judgment"], plan["material"])
        turn_memory.publish_basis(connection, request_id, plan)
        connection.execute("DELETE FROM memory_plans WHERE request_id=?", (request_id,))
    connection.execute("INSERT OR REPLACE INTO latest VALUES (1, ?, ?, ?)", (request_id, message, reply))
    connection.execute("INSERT INTO conversation_history(request_id,message,reply) VALUES (?,?,?)",
                       (request_id, message, reply))
    connection.execute("DELETE FROM pending WHERE request_id=?", (request_id,))
    _log(connection, request_id, "correct", "ok", "reply_published", at)
    return _latest(connection)


class Store:
    def __init__(self, path):
        folder = Path(path).expanduser().resolve()
        folder.mkdir(parents=True, exist_ok=True)
        self.name = folder.name or str(folder)
        self.path = folder / "moss.sqlite3"
        if self.path.is_symlink():
            raise ValueError("工作区数据库应保存在指定文件夹内。")
        with self._transaction() as connection:
            if _schema_info(connection) == (_APP_ID, _SCHEMA_VERSION):
                return
        with self._transaction(write=True) as connection:
            # A second opener may have created/migrated the database since
            # the initial read transaction.
            app_id, version = _schema_info(connection)
            if (app_id, version) == (_APP_ID, _SCHEMA_VERSION):
                return
            if app_id == _APP_ID and 1 <= version < _SCHEMA_VERSION:
                if version == 1:
                    connection.execute("ALTER TABLE turns ADD COLUMN model_identity TEXT")
                    connection.execute(f"ALTER TABLE turns ADD COLUMN model_mode TEXT NOT NULL DEFAULT '{_LEGACY_MODE}'")
            elif (app_id, version) == (0, 0) and not connection.execute(
                "SELECT 1 FROM sqlite_master LIMIT 1"
            ).fetchone():
                for statement in _SCHEMA:
                    connection.execute(statement)
                connection.executemany("INSERT INTO areas VALUES (?)", [(area,) for area in AREAS])
                connection.execute(f"PRAGMA application_id = {_APP_ID}")
            else:
                raise ValueError("此数据库的工作区版本不受乌尔饼干支持。")
            if version < 3:
                for statement in _MAINTENANCE_SCHEMA:
                    connection.execute(statement)
            if version < 4:
                for statement in short_term.SCHEMA:
                    connection.execute(statement)
            if version < 5:
                for statement in long_term.SCHEMA:
                    connection.execute(statement)
            if version < 6:
                for statement in (*memory_records.SCHEMA, *turn_memory.SCHEMA, *maintenance.SCHEMA):
                    connection.execute(statement)
                memory_records.migrate_index(connection)
            connection.execute("""CREATE TABLE conversation_history (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                request_id TEXT NOT NULL UNIQUE REFERENCES turns,
                message TEXT NOT NULL, reply TEXT NOT NULL
            )""")
            connection.execute("""INSERT INTO conversation_history(request_id,message,reply)
                                  SELECT request_id,message,reply FROM latest JOIN turns USING(request_id)
                                  WHERE committed_at IS NOT NULL""")
            connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

    @contextmanager
    def _transaction(self, *, write=False):
        with closing(sqlite3.connect(self.path, isolation_level=None, timeout=2)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA secure_delete = ON")
            try:
                connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield connection
                connection.commit()
            except sqlite3.OperationalError as exc:
                primary_code = (getattr(exc, "sqlite_errorcode", None) or 0) & 255
                if primary_code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise ConflictError("工作区正在处理另一项操作，请稍后重试。") from exc
                raise
            # Closing an uncommitted connection also rolls the transaction back.

    def snapshot(self):
        with self._transaction() as connection:
            pending = _row(connection, """SELECT request_id, message, model_mode FROM pending
                                          JOIN turns USING(request_id)""")
            return _latest(connection), pending

    def latest(self):
        return self.snapshot()[0]

    def history(self, *, before=None, limit=25):
        """Page through published raw exchanges for display, newest first."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("历史记录每页数量须为 1 至 100 的整数。")
        if before is not None and (type(before) is not int or not 1 <= before <= 2**63 - 1):
            raise ValueError("历史记录游标须为有效的正整数。")
        query = """SELECT h.seq,h.request_id,h.message,h.reply,t.committed_at,t.model_mode
                   FROM conversation_history h JOIN turns t USING(request_id)"""
        params = []
        if before is not None:
            query += " WHERE h.seq < ?"
            params.append(before)
        with self._transaction() as connection:
            rows = connection.execute(query + " ORDER BY h.seq DESC LIMIT ?", (*params, limit + 1)).fetchall()
        page = [dict(row) for row in rows[:limit]]
        next_before = rows[limit - 1]["seq"] if len(rows) > limit else None
        for turn in page:
            del turn["seq"]
        return {"turns": page, "next_before": next_before}

    def pending(self):
        return self.snapshot()[1]

    def operations(self):
        with self._transaction() as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM operations ORDER BY id")]

    def maintenance_operations(self):
        with self._transaction() as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM maintenance_operations ORDER BY id")]

    def maintenance_changes(self):
        with self._transaction() as connection:
            return maintenance.history(connection)

    def handoffs(self):
        with self._transaction() as connection:
            return short_term.handoffs(connection)

    def events(self):
        with self._transaction() as connection:
            return long_term.events(connection)

    def turn_basis(self, request_id):
        with self._transaction() as connection:
            row = connection.execute("SELECT basis FROM turn_basis WHERE request_id=?", (request_id,)).fetchone()
            return json.loads(row["basis"]) if row else None

    def proposals(self):
        with self._transaction() as connection:
            return memory_records.proposals(connection)

    def midterm(self):
        with self._transaction() as connection:
            return memory_records.midterm(connection)

    def forget_event(self, event_id, *, confirmation=None):
        with self._transaction(write=confirmation is not None) as connection:
            return data_control.forget(connection, event_id, confirmation)

    def event_notes(self, record_id):
        with self._transaction() as connection:
            if connection.execute("SELECT 1 FROM trimmed_events WHERE event_id=?", (record_id,)).fetchone():
                raise ValueError("该事件已移出衰减区。")
            if connection.execute("SELECT 1 FROM interaction_catalog WHERE event_id=?", (record_id,)).fetchone():
                notes = memory_records.event_notes(connection, record_id)
                if notes or not connection.execute("SELECT 1 FROM long_events WHERE record_id=?", (record_id,)).fetchone():
                    return notes
            event = connection.execute("SELECT version FROM long_events WHERE record_id=?", (record_id,)).fetchone()
            if event is None:
                raise ValueError("本工作区中找不到该长期事件。")
            rows = connection.execute(
                """SELECT n.record_id,n.version,n.content,n.origin,n.source_turn FROM memory_links l
                   JOIN memory_versions n ON (n.record_id,n.version)=(l.to_id,l.to_version)
                   WHERE l.from_id=? AND l.from_version=? AND l.relation='note' AND n.active=1 ORDER BY n.rowid""",
                (record_id, event["version"]),
            )
            return [dict(row) for row in rows]

    def _classify(self, request_id, model, clock):
        while True:
            with self._transaction(write=True) as connection:
                pending = connection.execute("SELECT classify FROM pending WHERE request_id=?", (request_id,)).fetchone()
                if not pending or not pending["classify"]:
                    return
                batch = long_term.next_batch(connection, request_id)
                if batch is None:
                    return
                batch_id, bound = batch
                planned, error, reason = self._call_model(
                    lambda: long_term.plan_next(connection, batch_id, bound, model.match_event), text=False)
                if error:
                    _log(connection, batch_id, "classify", "failed", reason, _now(clock))
                elif not planned:
                    connection.execute("SAVEPOINT archive_changes")
                    try:
                        long_term.finalize(connection, batch_id, bound)
                    except Exception:
                        connection.execute("ROLLBACK TO archive_changes")
                        error = ModelError("长期事件归档写入失败，请重试本轮。")
                    connection.execute("RELEASE archive_changes")
                    if error:
                        _log(connection, batch_id, "classify", "failed", "archive_write_failed", _now(clock))
                    else:
                        _log(connection, batch_id, "classify", "ok", "batch_classified", _now(clock))
            if error:
                raise error

    def run_maintenance(self, operation_id, cycle_id, clock, change, *, reason="cycle_due"):
        """Commit a local change once per operation and cycle. Return False on replay.

        change(execute) can run parameterized statements against this workspace.
        execute returns a list of sqlite3.Row. Keep side effects inside the
        supplied transaction so failure can roll them back.
        """
        if not all(isinstance(code, str) and _IDENTIFIER.fullmatch(code) for code in (operation_id, cycle_id, reason)):
            raise ValueError("维护操作、周期和原因须为标识符。")
        error = None
        with self._transaction(write=True) as connection:
            completed = connection.execute(
                "SELECT 1 FROM maintenance_operations WHERE operation_id=? AND cycle_id=? AND status='ok'",
                (operation_id, cycle_id),
            ).fetchone()
            if completed:
                return False
            at = _now(clock)
            connection.execute("SAVEPOINT maintenance_change")

            def execute(sql, parameters=()):
                if not connection.in_transaction:
                    raise ValueError("维护变更事务已回滚。")
                return connection.execute(sql, parameters).fetchall()

            connection.set_authorizer(_maintenance_sql_access)
            try:
                change(execute)
            except Exception as exc:
                error = exc
            finally:
                connection.set_authorizer(None)
            if connection.in_transaction:
                if error is not None:
                    connection.execute("ROLLBACK TO maintenance_change")
                connection.execute("RELEASE maintenance_change")
            else:
                # SQLite can abort the enclosing transaction (e.g. ON CONFLICT
                # ROLLBACK). Its writes are gone; persist only the failed attempt.
                connection.execute("BEGIN IMMEDIATE")
                if error is None:
                    error = ValueError("维护变更事务已回滚。")
            status, error_code = ("ok", None) if error is None else ("failed", "change_failed")
            connection.execute(
                """INSERT INTO maintenance_operations(operation_id, cycle_id, status, reason, error_code, occurred_at)
                   VALUES (?, ?, ?, ?, ?, ?)""", (operation_id, cycle_id, status, reason, error_code, at)
            )
        if error is not None:
            raise error
        return True

    def add_record(self, area, content, origin, *, source_turn=None, note_ids=()):
        """Save an explicitly supplied record and pin its local note references."""
        if area not in AREAS:
            raise ValueError("未知记忆区。")
        if origin not in ("user_statement", "model_inference", "owner_setting"):
            raise ValueError("未知记忆来源类型。")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("记忆内容应为非空文本。")
        if source_turn is None and origin != "owner_setting":
            raise ValueError("用户陈述和模型推断需要可追溯的已完成轮次。")
        if source_turn is not None and (not isinstance(source_turn, str) or not _IDENTIFIER.fullmatch(source_turn)):
            raise ValueError("来源轮次标识格式无效。")
        if (not isinstance(note_ids, (tuple, list))
                or not all(isinstance(note_id, str) and note_id for note_id in note_ids)):
            raise ValueError("笔记索引应为标识符列表。")

        record_id = uuid4().hex
        notes = []
        with self._transaction(write=True) as connection:
            if source_turn is not None and not connection.execute(
                "SELECT 1 FROM turns WHERE request_id=? AND committed_at IS NOT NULL", (source_turn,)
            ).fetchone():
                raise ValueError("本工作区找不到已完成的来源轮次。")
            connection.execute("""INSERT INTO memory_versions(record_id, version, area, content, origin, source_turn, active)
                                  VALUES (?, 1, ?, ?, ?, ?, 1)""", (record_id, area, content, origin, source_turn))
            for note_id in sorted(set(note_ids)):
                target = connection.execute("""SELECT version FROM memory_versions
                                               WHERE record_id=? AND area='notes' AND active=1""", (note_id,)).fetchone()
                if target is None:
                    raise ValueError("本工作区找不到所引用的有效笔记。")
                connection.execute("""INSERT INTO memory_links(from_id, from_version, to_id, to_version, relation)
                                      VALUES (?, 1, ?, ?, 'note')""", (record_id, note_id, target["version"]))
                notes.append({"record_id": note_id, "version": target["version"]})
        return {"record_id": record_id, "version": 1, "area": area, "content": content, "origin": origin,
                "source_turn": source_turn, "active": True, "notes": notes}

    def records(self, area):
        """Inspect current records in insertion order, including pinned note versions."""
        if area not in AREAS:
            raise ValueError("未知记忆区。")
        with self._transaction() as connection:
            rows = connection.execute(
                """SELECT m.record_id, m.version, m.area, m.content, m.origin, m.source_turn,
                          l.to_id, l.to_version
                   FROM memory_versions m
                   LEFT JOIN memory_links l ON l.from_id=m.record_id AND l.from_version=m.version AND l.relation='note'
                   WHERE m.area=? AND m.active=1
                   ORDER BY m.rowid, l.to_id""", (area,)
            )
            records = {}
            for row in rows:
                record_id = row["record_id"]
                if record_id not in records:
                    record = {key: row[key] for key in ("record_id", "version", "area", "content", "origin", "source_turn")}
                    record.update(active=True, notes=[])
                    records[record_id] = record
                if row["to_id"] is not None:
                    records[record_id]["notes"].append({"record_id": row["to_id"], "version": row["to_version"]})
        return list(records.values())

    def run_turn(self, request_id, message, clock, model):
        arrival = _now(clock)
        if not isinstance(request_id, str) or not _IDENTIFIER.fullmatch(request_id):
            raise ValueError("轮次标识格式无效。")
        if not isinstance(message, str) or not message.strip():
            raise ValueError("请输入消息。")
        model_identity = getattr(model, "identity", "test-double")
        model_mode = getattr(model, "label", "测试替身")
        memory_pipeline = all(callable(getattr(model, method, None))
                              for method in ("summarize", "handoff", "draft_with_memory"))
        classify = memory_pipeline and callable(getattr(model, "match_event", None))
        judged = memory_pipeline and all(callable(getattr(model, method, None))
                                         for method in ("judge", "draft_selected", "correct_selected"))

        # Reserve the pending slot before calling the model. Another process
        # can resume this request after a restart, even if drafting never ran.
        with self._transaction(write=True) as connection:
            latest = _latest(connection)
            if latest and latest["request_id"] == request_id:
                if latest["message"] != message:
                    raise ConflictError("同一轮次的消息不能更改。")
                return latest
            pending = _row(connection, """SELECT request_id, message, model_identity, model_mode, memory_pipeline, classify FROM pending
                                          JOIN turns USING(request_id)""")
            if pending is not None:
                if pending["request_id"] != request_id or pending["message"] != message:
                    raise ConflictError("请先重试当前待完成的消息。")
                if pending["model_identity"] is None:
                    # v1 drafts have no provenance. Repeat both model steps
                    # after recording which adapter now owns the request.
                    connection.execute("UPDATE pending SET draft=NULL WHERE slot=1")
                    connection.execute("UPDATE turns SET model_identity=?, model_mode=? WHERE request_id=?",
                                       (model_identity, model_mode, request_id))
                    _log(connection, request_id, "receive", "ok", "legacy_model_rebound", _now(clock))
                elif pending["model_identity"] != model_identity:
                    raise ConflictError(f"该轮来自“{pending['model_mode']}”，请使用原模型配置重试。")
                if pending["memory_pipeline"] and not memory_pipeline:
                    raise ConflictError("待处理轮次需要支持短期交接的模型适配器。")
                if pending["classify"] and not classify:
                    raise ConflictError("待处理轮次需要支持事件分流的模型适配器。")
                if classify and not pending["classify"]:
                    connection.execute("UPDATE pending SET classify=1 WHERE slot=1")
                if memory_pipeline and not pending["memory_pipeline"]:
                    connection.execute("UPDATE pending SET draft=NULL, memory_pipeline=1 WHERE slot=1")
                    _log(connection, request_id, "receive", "ok", "short_term_upgrade", arrival)
            else:
                if connection.execute("SELECT 1 FROM turns WHERE request_id=?", (request_id,)).fetchone():
                    raise ConflictError("这条消息已经完成，原问答窗口已滚动。")
                connection.execute("""INSERT INTO turns(request_id, received_at, model_identity, model_mode)
                                      VALUES (?, ?, ?, ?)""", (request_id, arrival, model_identity, model_mode))
                connection.execute("INSERT INTO pending(slot, request_id, message, memory_pipeline, classify) VALUES (1, ?, ?, ?, ?)",
                                   (request_id, message, int(memory_pipeline), int(classify)))
                _log(connection, request_id, "receive", "ok", "new_turn", arrival)
            marker = connection.execute("SELECT 1 FROM memory_plans WHERE request_id=?", (request_id,)).fetchone()
            if marker and not judged:
                raise ConflictError("待处理轮次需要原模型的答前判断与规则校正。")
            if judged and not marker:
                connection.execute("INSERT INTO memory_plans(request_id) VALUES (?)", (request_id,))
                # Old adapters could have saved a draft without a memory judgment.
                connection.execute("UPDATE pending SET draft=NULL WHERE request_id=?", (request_id,))

        # Hold the writer lock during each individual model step. Readers can
        # still see the last committed state; concurrent retries cannot publish
        # twice. A process exit releases the lock without a stale lease.
        steps = ("summarize", "handoff", "classify") if memory_pipeline else ()
        if not judged:
            steps += ("draft", "correct")
        for step in steps:
            if step == "classify":
                if classify:
                    self._classify(request_id, model, clock)
                continue
            with self._transaction(write=True) as connection:
                pending = _row(connection, "SELECT request_id, message, draft, memory_pipeline, classify, handoff_text FROM pending")
                latest = _latest(connection)
                if pending is None or pending["request_id"] != request_id:
                    if latest and latest["request_id"] == request_id:
                        return latest
                    raise ConflictError("这条消息已经完成，原问答窗口已滚动。")
                if bool(pending["memory_pipeline"]) != memory_pipeline or bool(pending["classify"]) != classify:
                    raise ConflictError("该轮次已切换到短期交接流程，请使用对应适配器重试。")
                if not judged and step in ("draft", "correct") and connection.execute(
                        "SELECT 1 FROM memory_plans WHERE request_id=?", (request_id,)).fetchone():
                    raise ConflictError("本轮已开始独立记忆判断，请使用对应适配器重试。")
                if step == "summarize":
                    if not latest or short_term.has_summary(connection, latest["request_id"]):
                        continue
                    def summarize():
                        summary = validate_summary(model.summarize(latest), latest, require_events=classify,
                                                   allow_legacy=True)
                        return memory_records.reconcile_summary(connection, latest["request_id"], summary)
                    connection.execute("SAVEPOINT previous_summary")
                    result, error, reason = self._call_model(summarize, text=False)
                    if error:
                        connection.execute("ROLLBACK TO previous_summary")
                    connection.execute("RELEASE previous_summary")
                elif step == "handoff":
                    if (not latest or pending["handoff_text"] is not None or short_term.has_handoff(connection, request_id)
                            or not short_term.needs_handoff(connection, request_id, latest["request_id"])):
                        continue
                    summaries = short_term.active_summaries(connection)
                    result, error, reason = self._call_model(lambda: validate_handoff(model.handoff(summaries)))
                elif step == "draft":
                    if pending["draft"] is not None:
                        continue
                    if memory_pipeline:
                        context = short_term.draft_context(connection, request_id, latest)
                        result, error, reason = self._call_model(lambda: model.draft_with_memory(message, *context))
                    else:
                        result, error, reason = self._call_model(lambda: model.draft(message, latest))
                else:
                    result, error, reason = self._call_model(lambda: model.correct(message, pending["draft"]))
                at = _now(clock)
                if error:
                    _log(connection, request_id, step, "failed", reason, at)
                elif step == "summarize":
                    short_term.save_summary(connection, latest["request_id"], result)
                    _log(connection, request_id, step, "ok", "previous_turn_summarized", at)
                elif step == "handoff":
                    if classify:
                        connection.execute("UPDATE pending SET handoff_text=? WHERE slot=1", (result,))
                    else:
                        short_term.save_handoff(connection, request_id, result)
                    _log(connection, request_id, step, "ok", "handoff_prepared", at)
                elif step == "draft":
                    connection.execute("UPDATE pending SET draft=? WHERE slot=1", (result,))
                    _log(connection, request_id, step, "ok", "draft_ready", at)
                else:
                    return _publish_reply(connection, request_id, message, result, at)
            if error:
                raise error
        return self._publish_judged(request_id, message, model, clock)

    def _publish_judged(self, request_id, message, model, clock):
        # Each successful model call has its own checkpoint. Reopening a workspace
        # or two clients retrying the same turn continue from the same saved step.
        while True:
            with self._transaction(write=True) as connection:
                row = connection.execute(
                    """SELECT p.draft,m.generation,m.persona_hash,m.payload
                       FROM pending p JOIN memory_plans m USING(request_id)
                       WHERE request_id=?""", (request_id,)
                ).fetchone()
                latest = _latest(connection)
                if row is None:
                    if latest and latest["request_id"] == request_id:
                        return latest
                    raise ConflictError("这条消息已不在待处理轮次中。")

                persona = read_persona(self)
                fingerprint = turn_memory.fingerprint(persona)
                plan = json.loads(row["payload"]) if row["payload"] is not None else None
                fresh = plan is not None and row["persona_hash"] == fingerprint
                if fresh and row["generation"] != turn_memory.generation(connection):
                    fresh = turn_memory.inputs_unchanged(connection, request_id, message, latest, persona, plan)
                    if fresh:
                        connection.execute("UPDATE memory_plans SET generation=? WHERE request_id=?",
                                           (turn_memory.generation(connection), request_id))
                if not fresh:
                    step = "judge"
                    connection.execute("UPDATE pending SET draft=NULL WHERE request_id=?", (request_id,))
                    connection.execute("UPDATE memory_plans SET payload=NULL WHERE request_id=?", (request_id,))
                    plan, error, reason = self._call_model(
                        lambda: turn_memory.prepare(connection, request_id, message, latest, model, persona), text=False)
                    if not error:
                        connection.execute("UPDATE memory_plans SET generation=?,persona_hash=?,payload=? WHERE request_id=?",
                                           (turn_memory.generation(connection), fingerprint, turn_memory.encode(plan), request_id))
                        reason = "memory_selected"
                else:
                    material = plan["material"]
                    if row["draft"] is None:
                        step = "draft"
                        result, error, reason = self._call_model(
                            lambda: model.draft_selected(message, *plan["context"], material))
                        if not error:
                            connection.execute("UPDATE pending SET draft=? WHERE request_id=?", (result, request_id))
                            reason = "draft_ready"
                    else:
                        step = "correct"

                        def correct():
                            reply = model.correct_selected(message, row["draft"], material)
                            return validate_final_reply(reply, material)

                        result, error, reason = self._call_model(correct)
                        if not error:
                            at = _now(clock)
                            connection.execute("SAVEPOINT publish")
                            try:
                                published = _publish_reply(connection, request_id, message, result, at, plan=plan)
                            except (sqlite3.Error, ModelError):
                                connection.execute("ROLLBACK TO publish")
                                error = ModelError("本轮记忆和回复提交失败，请重试本轮。")
                                reason = "publish_failed"
                            connection.execute("RELEASE publish")
                            if not error:
                                return published
                _log(connection, request_id, step, "failed" if error else "ok", reason, _now(clock))
            if error:
                raise error

    @staticmethod
    def _call_model(call, *, text=True):
        try:
            result = call()
        except TimeoutError:
            return None, ModelError("模型响应超时，可以重试这一轮。"), "timeout"
        except ModelError as exc:
            return None, exc, exc.reason
        except Exception:
            return None, ModelError("模型调用失败，可以重试这一轮。"), "model_error"
        if not text:
            return result, None, None
        if not isinstance(result, str) or not result.strip():
            return None, ModelError("模型返回了无效的文本，可以重试这一轮。"), "invalid_output"
        try:
            result.encode("utf-8")
        except UnicodeEncodeError:
            return None, ModelError("模型返回了无效的 Unicode 字符，可以重试这一轮。"), "invalid_output"
        return result, None, None
