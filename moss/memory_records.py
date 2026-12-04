"""Workspace-local evidence, lightweight candidate indexes and attributed rule records."""

import json
import re
from uuid import uuid4

from .errors import ModelError
from .summary import replace_source_value, summary_text


def _json(value):
    return json.dumps(value, ensure_ascii=False)


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS interaction_turns (
           source_turn TEXT PRIMARY KEY REFERENCES turns, status TEXT NOT NULL,
           attribution TEXT NOT NULL, pending TEXT, correction TEXT)""",
    """CREATE TABLE IF NOT EXISTS interaction_catalog (
           event_id TEXT PRIMARY KEY, version INTEGER NOT NULL, title TEXT NOT NULL,
           source_turn TEXT NOT NULL REFERENCES turns)""",
    """CREATE TABLE IF NOT EXISTS interaction_events (
           event_id TEXT NOT NULL REFERENCES interaction_catalog,
           source_turn TEXT NOT NULL REFERENCES interaction_turns, position INTEGER NOT NULL,
           payload TEXT NOT NULL, PRIMARY KEY(source_turn,position))""",
    "CREATE INDEX IF NOT EXISTS interaction_events_by_id ON interaction_events(event_id)",
    """CREATE TABLE IF NOT EXISTS interaction_notes (
           event_id TEXT NOT NULL REFERENCES interaction_catalog, record_id TEXT NOT NULL,
           field TEXT NOT NULL, PRIMARY KEY(event_id,record_id))""",
    """CREATE TABLE IF NOT EXISTS interaction_rules (
           record_id TEXT PRIMARY KEY, kind TEXT NOT NULL, scope TEXT NOT NULL,
           clause_position INTEGER UNIQUE)""",
    """CREATE TABLE IF NOT EXISTS midterm_records (
           source_turn TEXT NOT NULL REFERENCES turns, event_id TEXT NOT NULL REFERENCES interaction_catalog,
           event_version INTEGER NOT NULL, action TEXT NOT NULL, summary TEXT NOT NULL,
           PRIMARY KEY(source_turn,event_id,action))""",
    """INSERT OR IGNORE INTO interaction_catalog
           SELECT e.record_id,e.version,e.title,m.source_turn FROM long_events e JOIN memory_versions m
           ON (m.record_id,m.version)=(e.record_id,e.version)""",
    """INSERT OR IGNORE INTO interaction_notes
           SELECT e.record_id,n.record_id,
              CASE WHEN lower(n.content) LIKE 'http://%' OR lower(n.content) LIKE 'https://%' THEN 'url'
                   WHEN n.content GLOB '*[0-9]*' THEN 'number' ELSE 'name' END
           FROM long_events e JOIN memory_links l ON (l.from_id,l.from_version)=(e.record_id,e.version)
           JOIN memory_versions n ON n.record_id=l.to_id AND n.active=1
           WHERE n.area='notes' AND n.origin='user_statement' AND l.relation='note'""",
)


def _field(value):
    if value.lower().startswith(("http://", "https://")):
        return "url"
    return "number" if re.search(r"\d", value) else "name"


_INDEX_VALUES = re.compile(r"""https?://[^\s<>"'，。！？；、（）【】「」“”]+|\d+""", re.I)


def _light_title(title, values):
    for value in sorted(set(values), key=len, reverse=True):
        title = title.replace(value, "〔笔记〕")
    return _INDEX_VALUES.sub("〔笔记〕", title)


def migrate_index(connection):
    """Older archives sometimes used the full cited sentence as the title."""
    rows = connection.execute(
        """SELECT c.event_id,c.title,n.content FROM interaction_catalog c
           LEFT JOIN interaction_notes i ON i.event_id=c.event_id
           LEFT JOIN memory_versions n ON n.record_id=i.record_id AND n.active=1 ORDER BY c.rowid"""
    )
    entries = {}
    for row in rows:
        title, values = entries.setdefault(row["event_id"], (row["title"], []))
        if row["content"]:
            values.append(row["content"])
    for event_id, (title, values) in entries.items():
        light = _light_title(title, values)
        if title != light:
            connection.execute("UPDATE interaction_catalog SET title=? WHERE event_id=?", (light, event_id))
    if connection.execute("PRAGMA user_version").fetchone()[0] == 5:
        _migrate_open_window(connection)


def _migrate_open_window(connection):
    rows = connection.execute(
        """SELECT s.source_turn,m.* FROM short_summaries s JOIN memory_versions m
           ON (m.record_id,m.version)=(s.record_id,s.version)
           WHERE s.handoff_id IS NULL ORDER BY s.rowid"""
    ).fetchall()
    for row in rows:
        data = json.loads(row["content"])
        if "events" not in data:
            continue  # Older inferred summaries remain available to their legacy archive path.
        refs = connection.execute(
            """SELECT n.origin,n.content FROM memory_links l JOIN memory_versions n
               ON (n.record_id,n.version)=(l.to_id,l.to_version)
               WHERE l.from_id=? AND l.from_version=? AND l.relation='note'
               AND n.area='notes' AND n.active=1 AND n.source_turn=?""",
            (row["record_id"], row["version"], row["source_turn"]))
        notes = [{"source": "user" if n["origin"] == "user_statement" else "assistant",
                  "value": n["content"]} for n in refs]
        recovered = _recover_v5_summary(connection, row["source_turn"], {**data, "notes": notes})
        if data["events"] != recovered["events"]:
            data["events"] = recovered["events"]
            version = _write_record(connection, row["record_id"], "short_term", data, row["origin"], row["source_turn"])
            connection.execute("""INSERT INTO memory_links SELECT from_id,?,to_id,to_version,relation
                                  FROM memory_links WHERE from_id=? AND from_version=?""",
                               (version, row["record_id"], row["version"]))
            connection.execute("UPDATE short_summaries SET version=? WHERE record_id=?", (version, row["record_id"]))
    # An interrupted v5 classifier could have pinned IDs for the old positions.
    connection.execute("""DELETE FROM archive_choices WHERE batch_id IN (
                          SELECT a.batch_id FROM archive_choices a JOIN short_summaries s USING(source_turn)
                          WHERE s.handoff_id IS NULL)""")
    connection.execute("""INSERT OR IGNORE INTO interaction_turns(source_turn,status,attribution)
                          SELECT request_id,'await_v5_summary','[]' FROM latest
                          WHERE NOT EXISTS(SELECT 1 FROM short_summaries WHERE source_turn=latest.request_id)""")


def _recover_v5_summary(connection, source_turn, summary):
    from .judgment import _DAY, _QUOTED_OTHER, _QUOTED_ROLE, empty_judgment, offline_judgment
    from .summary import _check_events

    raw = connection.execute("SELECT message FROM latest WHERE request_id=?", (source_turn,)).fetchone()
    context = raw[0] if raw else summary_text(summary)
    candidates = [dict(r) for r in connection.execute(
        "SELECT event_id AS record_id,title,version FROM interaction_catalog ORDER BY rowid")]
    lookup = {"events": candidates, "rules": [], "pending": None}
    plan = empty_judgment()
    for event in summary.get("events", []):
        quote = event["quote"]
        evidence = context + " " + quote
        prose = _INDEX_VALUES.sub("〔笔记〕", quote)
        if (_QUOTED_ROLE.search(evidence) or _QUOTED_OTHER.search(evidence)
                or re.search(r"角色|转述|台词|假设|假如|如果|例如|据说|朋友说|室友说", evidence)
                or re.search(r"[？?]|呢[。！]?$|(?:那|这)(?:一)?(?:件事|门课|次活动)|"
                             r"^(?:请问|怎么|为什么|是不是)|(?:我(?:的)?|这位)(?:朋友|室友|同学|同事)(?:曾|刚|参|说|报|主)", prose)):
            continue
        try:
            # Pinned notes already passed source validation when v5 summarized
            # this turn. Use only its user-authored values. If raw text survives,
            # also verify that the cited excerpt belongs to it.
            _check_events([event], raw[0] if raw else quote, summary["notes"])
            inferred = offline_judgment(quote, None, [], None, lookup)
        except ModelError:
            continue
        if inferred["intent"] == "recall" or len(inferred["events"]) > 1:
            continue
        # A v5 API model could record specific experiences beyond the demo
        # model's activity vocabulary. Keep explicit first-person statements
        # using their validated v5 title, quote and pinned notes.
        if inferred["events"]:
            identified = inferred["events"][0]
        elif (re.search(r"我(?:们)?|\b(?:I|we|my|our)\b", quote, re.I)
              or (event["notes"] and event["title"] in quote)):
            identified = {"title": event["title"], "summary": event.get("summary") or
                          "用户提到" + _light_title(event["title"], event["notes"]), "experiencer": "user"}
        else:
            continue
        if identified["experiencer"] != "user":
            continue
        old = {**event, "summary": event.get("summary") or identified["summary"],
               "speaker": "user", "experiencer": "user"}
        if _DAY.search(identified["title"]) and not _DAY.search(old["title"]):
            old["title"] = identified["title"]
        if identified.get("record_id"):
            old["record_id"] = identified["record_id"]
        plan["events"].append(old)
    if plan["events"]:
        plan["reference"] = {"status": "new", "ids": [], "reason": "迁移已核对的旧窗口显式证据"}
    material = {**plan, "events": []}
    apply(connection, source_turn, raw[0] if raw else "", None, plan, material)
    return reconcile_summary(connection, source_turn, summary)


def _write_record(connection, record_id, area, data, origin, source_turn):
    current = connection.execute("SELECT MAX(version) FROM memory_versions WHERE record_id=?",
                                 (record_id,)).fetchone()[0] or 0
    connection.execute("UPDATE memory_versions SET active=0 WHERE record_id=? AND active=1", (record_id,))
    connection.execute("INSERT INTO memory_versions VALUES (?, ?, ?, ?, ?, ?, 1)",
                       (record_id, current + 1, area, _json(data), origin, source_turn))
    return current + 1


def _offers_help(clause):
    return ("想办法" in clause and ("关心" in clause or "帮" in clause)
            and re.search(r"愿意|喜欢|乐于|习惯|总想", clause)
            and not re.search(r"不|别|没|除非|才会", clause))


def _persona_rules(connection, persona):
    clauses = [part.strip(" \t-*") for part in re.split(r"[\n。！？]+", persona["settings"])]
    clauses = [part for part in clauses if part and not part.startswith("#")]
    current = {r["clause_position"]: r for r in connection.execute(
        """SELECT r.record_id,r.clause_position,m.content FROM interaction_rules r LEFT JOIN memory_versions m
           ON m.record_id=r.record_id AND m.active=1 WHERE r.kind='persona'""")}
    for position, clause in enumerate(clauses):
        row = current.pop(position, None)
        action = clause
        scope = "与本工作区用户交谈时"
        if _offers_help(clause):
            scope, action = "用户遇到困难时", "听见难题时主动帮助用户梳理可行办法"
        data = {"kind": "persona", "scope": scope, "action": action, "quote": clause,
                "source": persona["source"], "clause_position": position + 1, "target": "本工作区用户"}
        if row and row["content"] and json.loads(row["content"]) == data:
            continue
        record_id = row["record_id"] if row else uuid4().hex
        if row:
            _retire_proposal(connection, record_id)
        _write_record(connection, record_id, "behavior", data, "owner_setting", None)
        connection.execute("""INSERT INTO interaction_rules VALUES (?, 'persona', ?, ?)
                              ON CONFLICT(record_id) DO UPDATE SET scope=excluded.scope""",
                           (record_id, scope, position))
    for row in current.values():
        connection.execute("UPDATE memory_versions SET active=0 WHERE record_id=? AND active=1", (row["record_id"],))
        _retire_proposal(connection, row["record_id"])


def _retire_proposal(connection, base_id):
    connection.execute(
        """UPDATE memory_versions SET active=0 WHERE active=1 AND area='personality'
           AND record_id IN (SELECT from_id FROM memory_links WHERE to_id=? AND relation='base_rule')""",
        (base_id,))


def index(connection, persona):
    """Only identities, version numbers and routing hints leave the workspace here."""
    _persona_rules(connection, persona)
    events = {}
    for row in connection.execute(
        """SELECT c.event_id AS record_id,c.version,c.title,t.received_at AS time,
                  c.source_turn,n.field FROM interaction_catalog c JOIN turns t ON t.request_id=c.source_turn
           LEFT JOIN interaction_notes n ON n.event_id=c.event_id
           WHERE NOT EXISTS(SELECT 1 FROM trimmed_events x WHERE x.event_id=c.event_id) ORDER BY c.rowid"""
    ):
        event = events.setdefault(row["record_id"], {k: row[k] for k in ("record_id", "version", "title", "time", "source_turn")})
        fields = event.setdefault("fields", [])
        if row["field"] and row["field"] not in fields:
            fields.append(row["field"])
    rules = [dict(row) for row in connection.execute(
        """SELECT r.record_id,m.version,r.scope,r.kind,m.source_turn,
                  CASE WHEN r.kind='persona' THEN json_extract(m.content,'$.action') END AS action
           FROM interaction_rules r JOIN memory_versions m ON m.record_id=r.record_id AND m.active=1
           ORDER BY r.rowid""")]
    row = connection.execute("SELECT pending FROM interaction_turns ORDER BY rowid DESC LIMIT 1").fetchone()
    pending = json.loads(row["pending"]) if row and row["pending"] else None
    return {"events": list(events.values()), "rules": rules, "pending": pending}


def _summary(connection, event_id):
    live = connection.execute("""SELECT json_extract(i.payload,'$.summary') FROM interaction_events i
                                 WHERE event_id=? AND NOT EXISTS(SELECT 1 FROM event_evidence v
                                     WHERE v.event_id=i.event_id AND v.source_turn=i.source_turn)
                                 ORDER BY i.rowid DESC LIMIT 1""", (event_id,)).fetchone()
    if live and live[0]:
        return live[0]
    row = connection.execute("""SELECT json_extract(m.content,'$.summary') FROM long_events e
                                JOIN memory_versions m ON (m.record_id,m.version)=(e.record_id,e.version)
                                WHERE e.record_id=? AND m.active=1""", (event_id,)).fetchone()
    return row[0] if row and row[0] else ""


def event_notes(connection, event_id, fields=None):
    """Read the effective note versions referenced by this particular event."""
    if fields is not None and not fields:
        return []
    sql = """SELECT n.record_id,n.version,n.content,n.origin,n.source_turn,i.field
             FROM interaction_notes i JOIN memory_versions n ON n.record_id=i.record_id AND n.active=1
             WHERE i.event_id=? AND n.area='notes' AND n.origin='user_statement'
             AND NOT EXISTS(SELECT 1 FROM trimmed_events x WHERE x.event_id=i.event_id)"""
    params = [event_id]
    if fields is not None:
        sql += " AND i.field IN (" + ",".join("?" for _ in fields) + ")"
        params.extend(fields)
    return [dict(row) for row in connection.execute(sql + " ORDER BY n.rowid", params)]


def resolve(connection, request_id, message, latest, candidates, judgment):
    """Resolve a judgment validated against this transaction's index by the host."""
    reference = judgment["reference"]
    fields = judgment["fields"]
    available = {item["record_id"]: item for item in candidates["events"]}
    selected, choices, rules = [], [], []
    for identifier in reference["ids"]:
        candidate = available[identifier]
        if reference["status"] == "ambiguous":
            choices.append({key: candidate[key] for key in ("record_id", "version", "title")})
        elif reference["status"] == "existing":
            notes = [{"value": n["content"], **{k: n[k] for k in ("record_id", "version", "source_turn", "field")}}
                     for n in event_notes(connection, identifier, fields)]
            # Old archives may include several raw values in a narrative. Exact
            # field lookup only needs the public title and the requested notes.
            summary = candidate["title"] if fields else _summary(connection, identifier)
            selected.append({**candidate, "summary": summary, "notes": notes})
    for choice in judgment["rules"]:
        row = connection.execute("""SELECT content,source_turn FROM memory_versions
                                    WHERE record_id=? AND version=? AND area='behavior' AND active=1""",
                                 (choice["record_id"], choice["version"])).fetchone()
        if row is None:
            raise ModelError("所选规则版本已失效，请重新判断。")
        rules.append({**json.loads(row["content"]), **choice, "source_turn": row["source_turn"]})
    result = {"reference": reference, "fields": fields, "intent": judgment["intent"],
              "events": selected, "rules": rules, "choices": choices}
    if judgment.get("short_reads"):
        result["short_reads"] = judgment["short_reads"]
    correction = judgment.get("correction")
    if correction:
        # Only a specifically identified user's current value may be corrected.
        rows = event_notes(connection, correction["record_id"], [correction["field"]])
        matches = [n for n in rows if n["content"] == correction["old"]]
        if (len(matches) != 1 or reference["ids"] != [correction["record_id"]]
                or reference["status"] != "existing" or _field(correction["value"]) != correction["field"]):
            result["correction_error"] = "我没能在这件事的笔记里唯一核对到你说的旧值。请确认事项和原值好吗？"
            return result
        note = matches[0]
        owners = connection.execute("SELECT COUNT(*) FROM interaction_notes WHERE record_id=?",
                                    (note["record_id"],)).fetchone()[0]
        if owners != 1:
            result["correction_error"] = "这条笔记同时关联了多个事项。想改的是哪一个事项的记录？"
            return result
        result["correction"] = {**correction, "note_id": note["record_id"], "version": note["version"]}
    return result


def _persist_feedback(connection, request_id, latest, item):
    record_id = uuid4().hex
    data = {**item, "target": "本工作区用户", "source_turn": request_id, "speaker": "user",
            "assistant_turn": latest["request_id"] if latest else None,
            "assistant_reply": latest["reply"] if latest else None}
    _write_record(connection, record_id, "behavior", data, "model_inference", request_id)
    connection.execute("INSERT INTO interaction_rules VALUES (?, ?, ?, NULL)", (record_id, item["kind"], item["scope"]))


def _propose(connection, request_id):
    rows = connection.execute("""SELECT r.record_id,r.scope,r.kind,m.version,m.source_turn,m.content
                                 FROM interaction_rules r JOIN memory_versions m
                                 ON m.record_id=r.record_id AND m.active=1 ORDER BY r.rowid""")
    evidence = []
    bases = []
    for row in rows:
        data = json.loads(row["content"])
        item = {key: row[key] for key in ("record_id", "version", "source_turn", "scope", "kind")}
        item.update(quote=data["quote"], action=data["action"])
        if row["kind"] == "persona" and _offers_help(data["quote"]):
            item.update(source=data["source"], clause_position=data["clause_position"])
            bases.append(item)
        elif row["kind"] in ("listen", "help"):
            evidence.append(item)
    # Reproduce the design's example proposal only for different experiences
    # with both supporting and limiting feedback. This never adopts a change.
    listening = [r for r in evidence if r["kind"] == "listen"]
    helping = [r for r in evidence if r["kind"] == "help"]
    sources = {r["source_turn"] for r in evidence}
    if len({r["scope"] for r in listening}) < 2 or not helping or len(sources) < 3:
        return
    for base in bases:
        key = "proposal-" + base["record_id"]
        proposed = {"kind": "persona_rule_proposal", "status": "proposed", "base_rule": base,
                    "old_clause": base["quote"], "new_clause": "我喜欢帮人想办法，也愿意在对方还想说的时候陪他把话说完。",
                    "old_action": base["action"],
                    "new_action": "用户还在讲经历时先听，明确求办法时一起想，意图不清且影响回应时再询问。",
                    "support": listening, "limits": helping}
        previous = connection.execute(
            "SELECT content FROM memory_versions WHERE record_id=? AND active=1", (key,)
        ).fetchone()
        if previous and json.loads(previous["content"]) == proposed:
            continue
        version = _write_record(connection, key, "personality", proposed, "model_inference", request_id)
        refs = [(key, version, base["record_id"], base["version"], "base_rule")]
        refs.extend((key, version, r["record_id"], r["version"], "support" if r["kind"] == "listen" else "limit")
                    for r in evidence)
        connection.executemany("INSERT INTO memory_links VALUES (?, ?, ?, ?, ?)", refs)


def proposals(connection):
    rows = connection.execute("""SELECT record_id,version,source_turn,content FROM memory_versions
                                 WHERE area='personality' AND active=1 AND origin='model_inference'
                                 AND json_valid(content) ORDER BY rowid""")
    result = []
    for row in rows:
        data = json.loads(row["content"])
        if isinstance(data, dict) and data.get("kind") == "persona_rule_proposal":
            result.append({k: row[k] for k in ("record_id", "version", "source_turn")} | data)
    return result


def midterm(connection):
    return [dict(row) for row in connection.execute("SELECT * FROM midterm_records ORDER BY rowid")]


def _correct_note(connection, request_id, change):
    note_id, old_version = change["note_id"], change["version"]
    affected = connection.execute("UPDATE memory_versions SET active=0 WHERE record_id=? AND version=? AND active=1",
                                  (note_id, old_version)).rowcount
    if affected != 1:
        raise ModelError("笔记版本已经改变，请重新判断。")
    version = old_version + 1
    connection.execute("INSERT INTO memory_versions VALUES (?, ?, 'notes', ?, 'user_statement', ?, 1)",
                       (note_id, version, change["value"], request_id))
    derived = connection.execute(
        """SELECT m.* FROM memory_versions m JOIN memory_links l ON (l.from_id,l.from_version)=(m.record_id,m.version)
           WHERE m.active=1 AND l.to_id=? AND l.to_version=? AND l.relation='note'
           AND (EXISTS(SELECT 1 FROM short_summaries s WHERE s.record_id=m.record_id AND s.version=m.version)
                OR EXISTS(SELECT 1 FROM long_events e WHERE e.record_id=m.record_id AND e.version=m.version))""",
        (note_id, old_version)
    ).fetchall()
    for row in derived:
        data = json.loads(row["content"])
        # A published record's links are immutable. Advance the effective
        # summary/event and redirect just its copy of the corrected reference.
        for key in ("subject", "event", "outcome", "summary"):
            if isinstance(data.get(key), str):
                data[key] = replace_source_value(data[key], change["old"], "〔以有效笔记为准〕")
        revision = _write_record(connection, row["record_id"], row["area"], data, row["origin"], row["source_turn"])
        connection.execute("""INSERT INTO memory_links SELECT from_id,?,to_id,
                              CASE WHEN relation='note' AND to_id=? AND to_version=? THEN ? ELSE to_version END,relation
                              FROM memory_links WHERE from_id=? AND from_version=?""",
                           (revision, note_id, old_version, version, row["record_id"], row["version"]))
        table = "short_summaries" if row["area"] == "short_term" else "long_events"
        connection.execute(f"UPDATE {table} SET version=? WHERE record_id=?", (revision, row["record_id"]))
    connection.execute("UPDATE interaction_catalog SET version=version+1 WHERE event_id=?", (change["record_id"],))


def _retain_if_repeated(connection, event_id, source_turn):
    event = connection.execute(
        """SELECT e.version,m.content FROM long_events e JOIN memory_versions m
           ON (m.record_id,m.version)=(e.record_id,e.version)
           WHERE e.record_id=? AND e.tier='decay' AND m.active=1""", (event_id,)).fetchone()
    if event is None:
        return
    prior = connection.execute(
        """SELECT 1 FROM interaction_events WHERE event_id=? AND source_turn<>?
           UNION ALL SELECT 1 FROM event_evidence WHERE event_id=? AND source_turn<>? AND kind='user_statement'
           LIMIT 1""", (event_id, source_turn, event_id, source_turn)).fetchone()
    if prior:
        data = json.loads(event["content"])
        data["tier"] = "retained"
        version = _write_record(connection, event_id, "long_term", data, "model_inference", source_turn)
        connection.execute("""INSERT INTO memory_links SELECT from_id,?,to_id,to_version,relation
                              FROM memory_links WHERE from_id=? AND from_version=?""",
                           (version, event_id, event["version"]))
        connection.execute("UPDATE long_events SET tier='retained',version=? WHERE record_id=?", (version, event_id))


def apply(connection, request_id, message, latest, judgment, material):
    """The caller commits these writes and the corrected reply in the same transaction."""
    reference = material["reference"]
    correction = material.get("correction")
    attribution = [{key: item[key] for key in ("speaker", "experiencer", "quote")}
                   for item in judgment["events"] if item["experiencer"] != "user"]
    pending = None
    if reference["status"] == "ambiguous":
        pending = {"ids": reference["ids"], "fields": material["fields"], "source_turn": request_id}
    elif reference["status"] == "none" and material["intent"] != "recall":
        previous = connection.execute("SELECT pending FROM interaction_turns ORDER BY rowid DESC LIMIT 1").fetchone()
        if previous and previous["pending"]:
            pending = json.loads(previous["pending"])
    connection.execute("INSERT INTO interaction_turns VALUES (?, ?, ?, ?, ?)",
                       (request_id, reference["status"], _json(attribution),
                        _json(pending) if pending else None, _json(correction) if correction else None))
    for event in material["events"]:
        if material["intent"] == "recall" and connection.execute(
                "SELECT 1 FROM long_events WHERE record_id=? AND tier='decay'", (event["record_id"],)).fetchone():
            connection.execute("INSERT INTO midterm_records VALUES (?, ?, ?, 'recalled', ?)",
                               (request_id, event["record_id"], event["version"],
                                _summary(connection, event["record_id"])))
    seen = set()
    for position, item in enumerate(judgment["events"]):
        if (reference["status"] not in ("existing", "new") or item["speaker"] != "user"
                or item["experiencer"] != "user" or correction):
            continue
        key = (item.get("record_id"), item["title"], item["quote"])
        if key in seen:
            continue
        seen.add(key)
        event_id = item.get("record_id")
        if not event_id and reference["status"] == "existing":
            event_id = reference["ids"][0]
        event_id = event_id or uuid4().hex
        title = _light_title(item["title"], item["notes"])
        connection.execute("""INSERT INTO interaction_catalog VALUES (?, 1, ?, ?)
                              ON CONFLICT(event_id) DO UPDATE SET version=version+1""",
                           (event_id, title, request_id))
        connection.execute("INSERT INTO interaction_events VALUES (?, ?, ?, ?)",
                           (event_id, request_id, position, _json(item)))
        _retain_if_repeated(connection, event_id, request_id)
    if correction:
        _correct_note(connection, request_id, correction)
    for item in judgment["feedback"]:
        _persist_feedback(connection, request_id, latest, item)
    if judgment["feedback"]:
        _propose(connection, request_id)


def _bind_note(connection, event_id, source, value):
    row = connection.execute("""SELECT record_id FROM memory_versions WHERE area='notes' AND active=1
                                AND origin='user_statement' AND source_turn=? AND content=? ORDER BY rowid LIMIT 1""",
                             (source, value)).fetchone()
    note_id = row[0] if row else uuid4().hex
    if not row:
        connection.execute("INSERT INTO memory_versions VALUES (?, 1, 'notes', ?, 'user_statement', ?, 1)",
                           (note_id, value, source))
    connection.execute("INSERT OR IGNORE INTO interaction_notes VALUES (?, ?, ?)", (event_id, note_id, _field(value)))


def reconcile_summary(connection, source_turn, summary):
    """A later summarizer can refine an admitted event, never invent an attribution."""
    turn = connection.execute("SELECT * FROM interaction_turns WHERE source_turn=?", (source_turn,)).fetchone()
    if not turn:
        return summary
    if turn["status"] == "await_v5_summary":
        connection.execute("DELETE FROM interaction_turns WHERE source_turn=?", (source_turn,))
        if "events" not in summary:
            return summary
        return _recover_v5_summary(connection, source_turn, summary)
    data = {**summary, "events": [], "notes": list(summary["notes"])}
    correction = json.loads(turn["correction"]) if turn["correction"] else None
    if correction:
        # Its historical old value is provenance, not another effective note.
        data["notes"] = [n for n in data["notes"] if n["value"] != correction["old"]]
        if "summary" in data:
            data["summary"] = replace_source_value(data["summary"], correction["old"], "〔更正前的笔记值〕")
        else:
            data.update(event="用户更正了一项笔记", outcome="已按本轮用户原话更新")
    for row in connection.execute("SELECT event_id,payload FROM interaction_events WHERE source_turn=? ORDER BY position",
                                  (source_turn,)):
        item = json.loads(row["payload"])
        event = {key: item[key] for key in ("title", "quote", "notes", "major", "summary")}
        compatible = [e for e in summary.get("events", []) if e["quote"] == item["quote"]]
        if compatible:
            # The original judgment owns identity and the explicit user quote.
            detail = compatible[0]
            event["summary"] = detail.get("summary", event["summary"])
            event["notes"] = list(dict.fromkeys(event["notes"] + detail["notes"]))
        for value in event["notes"]:
            _bind_note(connection, row["event_id"], source_turn, value)
            note = {"source": "user", "value": value}
            if note not in data["notes"]:
                data["notes"].append(note)
        data["events"].append(event)
    return data


def archive_target(connection, source_turn, position):
    row = connection.execute("""SELECT event_id FROM interaction_events WHERE source_turn=?
                                ORDER BY position LIMIT 1 OFFSET ?""", (source_turn, position)).fetchone()
    return row[0] if row else None


def archived(connection, batch_id, event_id, title, version, summary, source_turn, refs):
    notes = []
    for record_id, _ in refs:
        note = connection.execute("""SELECT content FROM memory_versions WHERE record_id=? AND active=1
                                     AND area='notes' AND origin='user_statement'""", (record_id,)).fetchone()
        if note:
            notes.append((record_id, note[0]))
    title = _light_title(title, [value for _, value in notes])
    connection.execute("""INSERT INTO interaction_catalog VALUES (?, ?, ?, ?)
                          ON CONFLICT(event_id) DO UPDATE SET version=version+1""",
                       (event_id, version, title, source_turn))
    connection.executemany("INSERT OR IGNORE INTO interaction_notes VALUES (?, ?, ?)",
                           [(event_id, record_id, _field(value)) for record_id, value in notes])
    connection.execute("INSERT INTO midterm_records VALUES (?, ?, ?, 'archived', ?)", (batch_id, event_id, version, summary))
