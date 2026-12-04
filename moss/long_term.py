"""Classify a batch using explicit user evidence. All final writes share a transaction."""

import json
from uuid import uuid4

from . import memory_records
from .errors import ModelError
from .short_term import save_handoff


SCHEMA = (
    "ALTER TABLE pending ADD COLUMN handoff_text TEXT",
    "ALTER TABLE pending ADD COLUMN classify INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE handoffs ADD COLUMN classified INTEGER NOT NULL DEFAULT 0",
    """CREATE TABLE archive_choices (
           batch_id TEXT NOT NULL REFERENCES turns, source_turn TEXT NOT NULL REFERENCES turns,
           position INTEGER NOT NULL, event_id TEXT NOT NULL,
           PRIMARY KEY(batch_id,source_turn,position)
       )""",
    """CREATE TABLE long_events (
           record_id TEXT PRIMARY KEY NOT NULL, version INTEGER NOT NULL,
           title TEXT NOT NULL, tier TEXT NOT NULL CHECK(tier IN ('decay','retained')),
           FOREIGN KEY(record_id,version) REFERENCES memory_versions(record_id,version)
       )""",
    # A midpoint occurrence pins the source summary and event position.
    # The immutable source supplies the event-specific description and evidence.
    """CREATE TABLE event_evidence (
           event_id TEXT NOT NULL REFERENCES long_events, batch_id TEXT NOT NULL REFERENCES handoffs,
           source_turn TEXT NOT NULL REFERENCES turns, position INTEGER NOT NULL,
           kind TEXT NOT NULL, quote TEXT, summary_id TEXT NOT NULL, summary_version INTEGER NOT NULL,
           FOREIGN KEY(summary_id,summary_version) REFERENCES memory_versions(record_id,version),
           PRIMARY KEY(batch_id,source_turn,position)
       )""",
    "CREATE INDEX evidence_by_event ON event_evidence(event_id)",
)


def next_batch(connection, request_id):
    previous = connection.execute("SELECT request_id FROM handoffs WHERE classified=0 ORDER BY rowid LIMIT 1").fetchone()
    if previous:
        return previous["request_id"], True
    pending = connection.execute("SELECT handoff_text FROM pending WHERE request_id=?", (request_id,)).fetchone()
    if pending and pending["handoff_text"] is not None:
        return request_id, False
    return None


def _units(connection, batch_id, bound):
    summaries = connection.execute(
        """SELECT s.source_turn,s.record_id,s.version,m.content
           FROM short_summaries s JOIN memory_versions m ON (m.record_id,m.version)=(s.record_id,s.version)
           WHERE s.handoff_id IS ? ORDER BY s.rowid""", (batch_id if bound else None,)
    )
    units = []
    for summary in summaries:
        data = json.loads(summary["content"])
        explicit = "events" in data
        if explicit:
            events = data["events"]
        elif "event" in data:
            events = [_source_event(data, 0)]
        else:
            # Adapters without event extraction may supply just the prose.
            # Its presence alone establishes no concrete event.
            continue
        notes = list(connection.execute(
            """SELECT n.record_id,n.version,n.content,n.origin FROM memory_links l
               JOIN memory_versions n ON n.record_id=l.to_id AND n.active=1
               WHERE l.from_id=? AND l.from_version=? AND l.relation='note' ORDER BY n.rowid""",
            (summary["record_id"], summary["version"]),
        ))
        for position, event in enumerate(events):
            # A legacy note keeps its documented source. It does not establish
            # that the user explicitly mentioned the inferred event.
            refs = [(n["record_id"], n["version"]) for n in notes if not explicit or
                    (n["origin"] == "user_statement" and n["content"] in event["notes"])]
            target = memory_records.archive_target(connection, summary["source_turn"], position)
            if target:
                # A user's correction can advance a note while the unarchived
                # source still quotes its original value.
                attached = {n[0] for n in connection.execute(
                    "SELECT record_id FROM interaction_notes WHERE event_id=?", (target,))}
                refs = [(n["record_id"], n["version"]) for n in notes if n["record_id"] in attached]
            units.append({"source_turn": summary["source_turn"], "summary_id": summary["record_id"],
                          "summary_version": summary["version"], "position": position, "event": event,
                          "kind": "user_statement" if explicit else "legacy_summary", "refs": refs})
    return units


def _candidates(connection):
    candidates = {}
    rows = connection.execute(
        """SELECT e.record_id,e.title,v.quote FROM long_events e JOIN event_evidence v ON v.event_id=e.record_id
           WHERE v.kind='user_statement'
           AND NOT EXISTS(SELECT 1 FROM trimmed_events x WHERE x.event_id=e.record_id) ORDER BY v.rowid"""
    )
    for row in rows:
        candidates[row["record_id"]] = {**dict(row), "notes": []}
    for row in connection.execute(
        """SELECT e.record_id,n.content FROM long_events e JOIN memory_links l
           ON (l.from_id,l.from_version)=(e.record_id,e.version) AND l.relation='note'
           JOIN memory_versions n ON n.record_id=l.to_id AND n.active=1
           WHERE NOT EXISTS(SELECT 1 FROM trimmed_events x WHERE x.event_id=e.record_id) ORDER BY n.rowid"""
    ):
        if row["record_id"] in candidates:
            values = candidates[row["record_id"]]["notes"]
            if row["content"] not in values:
                values.append(row["content"])
    return candidates


def _choices(connection, batch_id):
    rows = connection.execute("SELECT source_turn,position,event_id FROM archive_choices WHERE batch_id=?", (batch_id,))
    return {(row["source_turn"], row["position"]): row["event_id"] for row in rows}


def _legacy_point(data):
    return "；".join(dict.fromkeys(part for part in (data["event"], data["outcome"]) if part != "未知")) or data["event"]


def _point(event):
    return event.get("summary") or event.get("quote") or event["title"]


def _source_event(data, position):
    if "events" in data:
        return data["events"][position]
    return {"title": data["event"], "summary": _legacy_point(data), "quote": None, "notes": [], "major": None}


def plan_next(connection, batch_id, bound, match_event):
    """Checkpoint one successful match. No public memory changes until finalize."""
    choices = _choices(connection, batch_id)
    units = _units(connection, batch_id, bound)
    next_unit = next((unit for unit in units if (unit["source_turn"], unit["position"]) not in choices), None)
    if next_unit is None:
        return False
    key = (next_unit["source_turn"], next_unit["position"])
    fixed_id = memory_records.archive_target(connection, *key)
    if fixed_id or next_unit["kind"] != "user_statement":
        connection.execute("INSERT INTO archive_choices VALUES (?, ?, ?, ?)",
                           (batch_id, *key, fixed_id or uuid4().hex))
        return True
    # A legacy source without a pre-answer decision still needs the old
    # matcher. Managed batches never fetch unrelated archived note values.
    candidates = _candidates(connection)
    for unit in units:
        key = (unit["source_turn"], unit["position"])
        event = unit["event"]
        if key not in choices:
            event_id = None
            if candidates:
                event_id = match_event(event, list(candidates.values()))
                if event_id is not None and (not isinstance(event_id, str) or event_id not in candidates):
                    raise ModelError("模型返回了候选范围之外的事件，请重试本轮。")
            connection.execute("INSERT INTO archive_choices VALUES (?, ?, ?, ?)",
                               (batch_id, *key, event_id or uuid4().hex))
            return True
        if unit["kind"] == "user_statement":
            event_id = choices[key]
            candidate = candidates.setdefault(event_id, {"record_id": event_id, "title": event["title"], "notes": []})
            candidate["quote"] = event["quote"]
            for value in event["notes"]:
                if value not in candidate["notes"]:
                    candidate["notes"].append(value)
    return False


def _store_event(connection, batch_id, event_id, units):
    existing = connection.execute("SELECT * FROM long_events WHERE record_id=?", (event_id,)).fetchone()
    explicit = {u["source_turn"] for u in units if u["kind"] == "user_statement"}
    explicit.update(row[0] for row in connection.execute(
        """SELECT source_turn FROM event_evidence WHERE event_id=? AND kind='user_statement'
           UNION SELECT source_turn FROM interaction_events WHERE event_id=?""", (event_id, event_id)))
    tier = "retained" if len(explicit) >= 2 else "decay"
    title = existing["title"] if existing else units[0]["event"]["title"]
    version = existing["version"] + 1 if existing else 1
    refs = {ref for unit in units for ref in unit["refs"]}
    first_point = _point(units[0]["event"])
    if existing:
        previous = connection.execute(
            """SELECT v.position,m.content FROM event_evidence v JOIN memory_versions m
               ON (m.record_id,m.version)=(v.summary_id,v.summary_version)
               WHERE v.event_id=? ORDER BY v.rowid LIMIT 1""", (event_id,)
        ).fetchone()
        if previous:
            first_point = _point(_source_event(json.loads(previous["content"]), previous["position"]))
        refs.update(tuple(row) for row in connection.execute(
            """SELECT n.record_id,n.version FROM memory_links l JOIN memory_versions n
               ON n.record_id=l.to_id AND n.active=1
               WHERE from_id=? AND from_version=? AND relation='note'""",
            (event_id, existing["version"])))
        connection.execute("UPDATE memory_versions SET active=0 WHERE record_id=? AND active=1", (event_id,))

    compact = "；".join(dict.fromkeys((first_point, _point(units[-1]["event"]))))
    content = json.dumps({"title": title, "tier": tier, "summary": compact}, ensure_ascii=False)
    connection.execute("INSERT INTO memory_versions VALUES (?, ?, 'long_term', ?, 'model_inference', ?, 1)",
                       (event_id, version, content, units[0]["source_turn"]))
    connection.execute("""INSERT INTO long_events VALUES (?, ?, ?, ?) ON CONFLICT(record_id)
                          DO UPDATE SET version=excluded.version, tier=excluded.tier""", (event_id, version, title, tier))
    connection.executemany("INSERT INTO memory_links VALUES (?, ?, ?, ?, 'note')",
                           [(event_id, version, target, target_version) for target, target_version in sorted(refs)])
    memory_records.archived(connection, batch_id, event_id, title, version, compact, units[0]["source_turn"], refs)
    major_keys = set()
    for unit in units:
        event = unit["event"]
        source = unit["source_turn"]
        connection.execute("INSERT INTO event_evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                           (event_id, batch_id, source, unit["position"], unit["kind"], event["quote"],
                            unit["summary_id"], unit["summary_version"]))
        major = event["major"]
        if major is not None:
            key = (source, event["quote"], major["impact"], major["cause"], major["result"])
            if key in major_keys:
                continue
            major_keys.add(key)
            entry = {"kind": "major_event", "event_id": event_id, "title": event["title"], "quote": event["quote"],
                     **major, "source_turn": source, "batch_id": batch_id}
            behavior_id = uuid4().hex
            connection.execute("INSERT INTO memory_versions VALUES (?, 1, 'behavior', ?, 'model_inference', ?, 1)",
                               (behavior_id, json.dumps(entry, ensure_ascii=False), source))
            connection.execute("INSERT INTO memory_links VALUES (?, 1, ?, ?, 'event')", (behavior_id, event_id, version))


def finalize(connection, batch_id, bound):
    units = _units(connection, batch_id, bound)
    choices = _choices(connection, batch_id)
    if not bound:
        text = connection.execute("SELECT handoff_text FROM pending WHERE request_id=?", (batch_id,)).fetchone()[0]
        save_handoff(connection, batch_id, text)
    grouped = {}
    for unit in units:
        event_id = choices[(unit["source_turn"], unit["position"])]
        grouped.setdefault(event_id, []).append(unit)
    for event_id, members in grouped.items():
        _store_event(connection, batch_id, event_id, members)
    connection.execute("UPDATE handoffs SET classified=1 WHERE request_id=?", (batch_id,))
    connection.execute("UPDATE pending SET handoff_text=NULL WHERE request_id=?", (batch_id,))
    connection.execute("DELETE FROM archive_choices WHERE batch_id=?", (batch_id,))


def events(connection):
    entries = {}
    for row in connection.execute("""SELECT e.*,m.content FROM long_events e JOIN memory_versions m
                                     ON (m.record_id,m.version)=(e.record_id,e.version)
                                     WHERE NOT EXISTS(SELECT 1 FROM trimmed_events x WHERE x.event_id=e.record_id)
                                     ORDER BY e.rowid"""):
        fields = {key: row[key] for key in ("record_id","version","title","tier")}
        entries[row["record_id"]] = {**fields, "summary": json.loads(row["content"]).get("summary"),
                                     "source_turns": [], "user_turns": [], "evidence": [], "notes": []}
    for row in connection.execute("""SELECT v.*,m.content FROM event_evidence v JOIN memory_versions m
                                     ON (m.record_id,m.version)=(v.summary_id,v.summary_version)
                                     WHERE NOT EXISTS(SELECT 1 FROM trimmed_events x WHERE x.event_id=v.event_id)
                                     ORDER BY v.rowid"""):
        entry = entries[row["event_id"]]
        source = row["source_turn"]
        if source not in entry["source_turns"]:
            entry["source_turns"].append(source)
        if row["kind"] == "user_statement" and source not in entry["user_turns"]:
            entry["user_turns"].append(source)
        evidence = {key: row[key] for key in ("source_turn", "kind", "quote", "summary_id", "summary_version", "position", "batch_id")}
        source_event = _source_event(json.loads(row["content"]), row["position"])
        entry["evidence"].append({**evidence, "title": source_event["title"], "summary": _point(source_event)})
    # Expose a newly published mention of an archived event before the next
    # handoff. The archive receipt replaces it when the batch is classified.
    for row in connection.execute(
        """SELECT i.*,s.record_id AS summary_id,s.version AS summary_version FROM interaction_events i
           JOIN long_events e ON e.record_id=i.event_id LEFT JOIN short_summaries s USING(source_turn)
           WHERE NOT EXISTS(SELECT 1 FROM event_evidence v WHERE v.source_turn=i.source_turn AND v.event_id=i.event_id)
           AND NOT EXISTS(SELECT 1 FROM trimmed_events x WHERE x.event_id=i.event_id) ORDER BY i.rowid"""
    ):
        entry = entries[row["event_id"]]
        source = row["source_turn"]
        if source not in entry["user_turns"]:
            entry["user_turns"].append(source)
        if source not in entry["source_turns"]:
            entry["source_turns"].append(source)
        item = json.loads(row["payload"])
        entry["evidence"].append({"source_turn": source, "kind": "user_statement", "quote": item["quote"],
                                  "position": row["position"], "summary_id": row["summary_id"],
                                  "summary_version": row["summary_version"], "batch_id": None,
                                  "title": item["title"], "summary": item["summary"]})
    for entry in entries.values():
        if not entry["summary"] and entry["evidence"]:
            points = (entry["evidence"][0]["summary"], entry["evidence"][-1]["summary"])
            entry["summary"] = "；".join(dict.fromkeys(points))
    for row in connection.execute(
        """SELECT e.record_id,l.to_id,n.version AS to_version FROM long_events e JOIN memory_links l
           ON (l.from_id,l.from_version)=(e.record_id,e.version) AND l.relation='note'
           JOIN memory_versions n ON n.record_id=l.to_id AND n.active=1
           WHERE NOT EXISTS(SELECT 1 FROM trimmed_events x WHERE x.event_id=e.record_id) ORDER BY l.rowid"""
    ):
        entries[row["record_id"]]["notes"].append({"record_id": row["to_id"], "version": row["to_version"]})
    return list(entries.values())
