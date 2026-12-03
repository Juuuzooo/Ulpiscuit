"""Preview and erase a local event and the conversation material derived from it."""

import hashlib
import json
import os

from .judgment import exact_values
from .events import extract_events
from .summary import _has_source_value


def _column(connection, query, params=()):
    return {row[0] for row in connection.execute(query, params)}


def _members(connection, name, values):
    connection.execute(f"CREATE TEMP TABLE {name} (id TEXT PRIMARY KEY)")
    connection.executemany(f"INSERT INTO {name} VALUES (?)", ((value,) for value in values))


def _event_material(connection, event_id, title):
    """Include admitted evidence even before the following turn extracts its notes."""
    notes = _column(connection, "SELECT record_id FROM interaction_notes WHERE event_id=?", (event_id,))
    notes.update(_column(connection, """SELECT to_id FROM memory_links
                                      WHERE from_id=? AND relation='note'""", (event_id,)))
    _members(connection, "event_note_ids", notes)
    values = _column(connection, "SELECT content FROM memory_versions WHERE record_id IN event_note_ids")
    titles, quotes = {title}, set()
    items = [json.loads(row[0]) for row in connection.execute(
        "SELECT payload FROM interaction_events WHERE event_id=?", (event_id,))]
    for row in connection.execute("""SELECT v.position,m.content FROM event_evidence v JOIN memory_versions m
        ON (m.record_id,m.version)=(v.summary_id,v.summary_version) WHERE v.event_id=?""", (event_id,)):
        events = json.loads(row["content"]).get("events")
        if events:
            items.append(events[row["position"]])
    for item in items:
        values.update(item.get("notes", ()))
        if item.get("title"):
            titles.add(item["title"])
        if item.get("quote"):
            quotes.add(item["quote"])
    for row in connection.execute("""SELECT correction FROM interaction_turns
                                    WHERE json_extract(correction,'$.record_id')=?""", (event_id,)):
        correction = json.loads(row[0])
        values.update((correction["old"], correction["value"]))
    return notes, values, titles, quotes


def _pending_action(connection, pending, event_id, titles, quotes, values):
    if not pending:
        return None
    message = pending["message"]
    if (any(phrase in message for phrase in titles | quotes)
            or any(_has_source_value(message, value) for value in values)):
        return "cancel"
    saved = connection.execute("SELECT payload FROM memory_plans WHERE request_id=?", (pending["request_id"],)).fetchone()
    if saved and saved["payload"]:
        judgment = json.loads(saved["payload"])["judgment"]
        if ((event_id in judgment["reference"]["ids"] and judgment["events"])
                or any(item.get("record_id") == event_id for item in judgment["events"])):
            return "cancel"
    else:
        # The pending text belongs to the user. A shorter title may describe
        # either the item being erased or a new event in its own right.
        if any(old in event["title"] or event["title"] in old for event in extract_events(message, [])
               for old in titles):
            raise ValueError("待处理消息新陈述的事项与待删事项名称相近，请先完成该轮以核对归属。")
    return "rejudge"


def forget(connection, event_id, confirmation=None):
    """Run inside one Store transaction. A confirmation binds the preview to its scope."""
    event = connection.execute("SELECT * FROM interaction_catalog WHERE event_id=?", (event_id,)).fetchone()
    if not event:
        raise ValueError("当前工作区找不到该事件。")
    turns = _column(connection, "SELECT source_turn FROM interaction_events WHERE event_id=?", (event_id,))
    turns.update(_column(connection, "SELECT source_turn FROM event_evidence WHERE event_id=?", (event_id,)))
    turns.add(event["source_turn"])
    turns.update(_column(connection, """SELECT source_turn FROM interaction_turns
                         WHERE json_extract(correction,'$.record_id')=?""", (event_id,)))
    primary = set(turns)
    identified = set(primary)
    owned_notes, values, titles, quotes = _event_material(connection, event_id, event["title"])
    archived = {}
    for row in connection.execute("SELECT handoff_id,source_turn FROM short_summaries WHERE handoff_id IS NOT NULL"):
        archived.setdefault(row["handoff_id"], set()).add(row["source_turn"])

    # Receipts are chronological. A reply may have paraphrased its inputs. Follow
    # the actual window, handoff and selected records even if their wording changed.
    for row in connection.execute("""SELECT t.request_id,b.basis FROM turns t LEFT JOIN turn_basis b
                                     USING(request_id) WHERE t.committed_at IS NOT NULL ORDER BY t.rowid"""):
        if row["request_id"] in primary:
            continue
        if not row["basis"]:
            if turns.intersection(_column(connection, "SELECT request_id FROM turns WHERE rowid < "
                                          "(SELECT rowid FROM turns WHERE request_id=?)", (row["request_id"],))):
                raise ValueError("后续旧版轮次缺少读取来源，无法确定本次删除范围。")
            continue
        basis = json.loads(row["basis"])
        if basis["reference"]["status"] == "existing" and basis["reference"]["ids"] == [event_id]:
            identified.add(row["request_id"])
        inputs = {basis["previous_turn"], *basis["summarized_turns"]}
        inputs.update(archived.get(basis.get("handoff_id"), ()))
        inputs.update(r.get("source_turn") for r in basis["rules"])
        if turns & inputs or event_id in basis["reference"]["ids"]:
            turns.add(row["request_id"])
    _members(connection, "affected_turns", turns)
    _members(connection, "primary_turns", primary)
    mixed = connection.execute(
        """SELECT 1 FROM interaction_events WHERE source_turn IN affected_turns AND event_id<>?
           UNION ALL SELECT 1 FROM event_evidence WHERE source_turn IN affected_turns AND event_id<>?
           LIMIT 1""", (event_id, event_id)
    ).fetchone()
    if mixed:
        raise ValueError("这些轮次同时支撑其他独立事件，目前无法单独清除该事件。")

    for row in connection.execute("""SELECT record_id,content,source_turn FROM memory_versions WHERE area='notes'
                                     AND origin='user_statement' AND source_turn IN affected_turns"""):
        if row["record_id"] not in owned_notes and (row["source_turn"] not in identified or row["content"] not in values):
            raise ValueError("这些轮次还保存了未归属此事件的用户原始笔记，目前无法安全单独清除。")
    for row in connection.execute("""SELECT request_id,message FROM conversation_history
                                     WHERE request_id IN affected_turns"""):
        exact = set(exact_values(row["message"]))
        if exact and (row["request_id"] not in identified or exact - values):
            raise ValueError("受影响的对话原文含其他精确值，目前无法安全单独清除。")
    if connection.execute("""SELECT 1 FROM interaction_rules r JOIN memory_versions m USING(record_id)
                             WHERE r.kind IN ('listen','help') AND m.source_turn IN affected_turns
                             AND m.source_turn NOT IN primary_turns LIMIT 1""").fetchone():
        raise ValueError("后续轮次含独立的用户互动反馈，目前无法安全单独清除。")

    ids = _column(connection, "SELECT record_id FROM memory_versions WHERE source_turn IN affected_turns")
    ids.update(owned_notes)
    ids.add(event_id)
    _members(connection, "affected_records", ids)
    # Rules, proposals and owner-created records may reference evidence from
    # another turn. Include every version of each dependent record recursively.
    connection.execute("""WITH RECURSIVE affected(id) AS (
                            SELECT id FROM affected_records UNION
                            SELECT l.from_id FROM memory_links l JOIN affected a ON a.id=l.to_id
                          ) INSERT OR IGNORE INTO affected_records SELECT id FROM affected""")
    if connection.execute("""SELECT 1 FROM interaction_notes WHERE event_id<>? AND record_id IN affected_records
                             UNION ALL SELECT 1 FROM interaction_catalog WHERE event_id<>? AND event_id IN affected_records
                             LIMIT 1""", (event_id, event_id)).fetchone():
        raise ValueError("该笔记或派生材料与其他事件共享，需先核对归属。")
    records = sorted(_column(connection, "SELECT id FROM affected_records"))
    pending = connection.execute("SELECT request_id,message FROM pending").fetchone()
    all_values = _column(connection, "SELECT content FROM memory_versions WHERE area='notes' AND record_id IN affected_records")
    pending_action = _pending_action(connection, pending, event_id, titles, quotes, values | all_values)
    report = {"event_id": event_id, "title": event["title"], "turns": sorted(turns),
              "records": records, "pending": pending["request_id"] if pending else None,
              "pending_action": pending_action}
    # Reject stale consent even if a changed record kept its ID.
    generation = connection.execute("SELECT generation FROM memory_clock").fetchone()[0]
    database = next(r["file"] for r in connection.execute("PRAGMA database_list") if r["name"] == "main")
    material = json.dumps([os.path.normcase(os.path.realpath(database)), report, generation],
                          ensure_ascii=False, sort_keys=True).encode("utf-8")
    report["confirmation"] = hashlib.sha256(material).hexdigest()
    if confirmation is None:
        return report
    if confirmation != report["confirmation"]:
        raise ValueError("删除范围已变化或确认码不符，请重新预览。")

    connection.execute("""UPDATE handoffs SET summary='先前的接续材料已清除。'
                          WHERE request_id IN (SELECT handoff_id FROM short_summaries
                                               WHERE source_turn IN affected_turns) OR request_id IN affected_turns""")
    if pending:
        connection.execute("DELETE FROM archive_choices WHERE batch_id=?", (pending["request_id"],))
        if pending_action == "cancel":
            connection.execute("DELETE FROM memory_plans WHERE request_id=?", (pending["request_id"],))
            connection.execute("DELETE FROM pending")
        else:
            connection.execute("UPDATE memory_plans SET payload=NULL")
            connection.execute("UPDATE pending SET draft=NULL,handoff_text=NULL")
    connection.execute("DELETE FROM latest WHERE request_id IN affected_turns")
    connection.execute("DELETE FROM conversation_history WHERE request_id IN affected_turns")
    connection.execute("DELETE FROM turn_basis WHERE request_id IN affected_turns")
    connection.execute("DELETE FROM archive_choices WHERE source_turn IN affected_turns OR event_id=?", (event_id,))
    connection.execute("DELETE FROM event_evidence WHERE event_id=?", (event_id,))
    connection.execute("DELETE FROM long_events WHERE record_id=?", (event_id,))
    connection.execute("DELETE FROM midterm_records WHERE event_id=?", (event_id,))
    connection.execute("DELETE FROM interaction_events WHERE event_id=?", (event_id,))
    connection.execute("DELETE FROM interaction_notes WHERE event_id=?", (event_id,))
    connection.execute("DELETE FROM interaction_catalog WHERE event_id=?", (event_id,))
    connection.execute("DELETE FROM interaction_turns WHERE source_turn IN affected_turns")
    connection.execute("DELETE FROM interaction_rules WHERE record_id IN affected_records")
    connection.execute("DELETE FROM short_summaries WHERE source_turn IN affected_turns")
    connection.execute("DELETE FROM memory_links WHERE from_id IN affected_records OR to_id IN affected_records")
    connection.execute("DELETE FROM memory_versions WHERE record_id IN affected_records")
    return {"event_id": event_id, "affected_turns": len(turns), "removed_records": len(records),
            "pending_action": report["pending_action"], "deleted": True}
