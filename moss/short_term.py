"""Short-window summaries and staged batches awaiting long-term classification."""

import json
from datetime import datetime, timedelta
from uuid import uuid4

from . import short_budget


SCHEMA = (
    "ALTER TABLE pending ADD COLUMN memory_pipeline INTEGER NOT NULL DEFAULT 0",
    """CREATE TABLE handoffs (
           request_id TEXT PRIMARY KEY NOT NULL REFERENCES turns,
           summary TEXT NOT NULL
       )""",
    """CREATE TABLE short_summaries (
           source_turn TEXT PRIMARY KEY NOT NULL REFERENCES turns,
           record_id TEXT NOT NULL,
           version INTEGER NOT NULL,
           handoff_id TEXT REFERENCES handoffs(request_id),
           FOREIGN KEY (record_id, version) REFERENCES memory_versions(record_id, version)
       )""",
    "CREATE INDEX short_summaries_by_batch ON short_summaries(handoff_id)",
)


def needs_handoff(connection, current, previous):
    times = connection.execute(
        """SELECT current.received_at, previous.committed_at
           FROM turns current JOIN turns previous ON previous.request_id=?
           WHERE current.request_id=?""", (previous, current)
    ).fetchone()
    gap = datetime.fromisoformat(times["received_at"]) - datetime.fromisoformat(times["committed_at"])
    return gap > timedelta(hours=13)


def has_summary(connection, source_turn):
    return connection.execute("SELECT 1 FROM short_summaries WHERE source_turn=?", (source_turn,)).fetchone()


def save_summary(connection, source_turn, summary):
    # Keep the validated summary as written. Its exact notes are stored as
    # linked, versioned records so they can be corrected independently.
    fields = {key: value for key, value in summary.items() if key != "notes"}
    record_id = uuid4().hex
    connection.execute(
        """INSERT INTO memory_versions VALUES (?, 1, 'short_term', ?, 'model_inference', ?, 1)""",
        (record_id, json.dumps(fields, ensure_ascii=False), source_turn),
    )
    connection.execute("INSERT INTO short_summaries(source_turn, record_id, version) VALUES (?, ?, 1)",
                       (source_turn, record_id))
    for note in summary["notes"]:
        origin = "user_statement" if note["source"] == "user" else "model_inference"
        existing = connection.execute(
            """SELECT record_id,version FROM memory_versions WHERE area='notes'
               AND source_turn=? AND origin=? AND content=? AND active=1 ORDER BY rowid LIMIT 1""",
            (source_turn, origin, note["value"]),
        ).fetchone()
        if existing:
            note_id, version = existing
        else:
            note_id, version = uuid4().hex, 1
            connection.execute("INSERT INTO memory_versions VALUES (?, 1, 'notes', ?, ?, ?, 1)",
                               (note_id, note["value"], origin, source_turn))
        connection.execute("INSERT OR IGNORE INTO memory_links VALUES (?, 1, ?, ?, 'note')",
                           (record_id, note_id, version))


def active_summaries(connection, *, exclude=None):
    rows = connection.execute(
        """SELECT s.source_turn, m.record_id, m.version, m.content, n.record_id AS note_id,
                  n.version AS note_version, n.origin
           FROM short_summaries s
           JOIN memory_versions m ON m.record_id=s.record_id AND m.active=1
           LEFT JOIN memory_links l ON (l.from_id,l.from_version)=(m.record_id,m.version) AND l.relation='note'
           LEFT JOIN memory_versions n ON n.record_id=l.to_id AND n.active=1
           WHERE s.handoff_id IS NULL AND s.source_turn IS NOT ?
           ORDER BY s.rowid,n.rowid""", (exclude,)
    )
    summaries = {}
    for row in rows:
        source = row["source_turn"]
        if source not in summaries:
            summaries[source] = {**json.loads(row["content"]), "source_turn": source, "notes": [],
                                 "record_id": row["record_id"], "version": row["version"]}
        if row["note_id"]:
            summaries[source]["notes"].append({
                "record_id": row["note_id"], "version": row["note_version"],
                "source": "user" if row["origin"] == "user_statement" else "assistant",
            })
    return list(summaries.values())


def has_handoff(connection, request_id):
    return connection.execute("SELECT 1 FROM handoffs WHERE request_id=?", (request_id,)).fetchone()


def save_handoff(connection, request_id, summary):
    # The source records remain intact for P2-2. Their membership and this
    # handoff's text commit together, so an interrupted preparation is retryable.
    connection.execute("INSERT INTO handoffs(request_id, summary) VALUES (?, ?)", (request_id, summary))
    connection.execute("UPDATE short_summaries SET handoff_id=? WHERE handoff_id IS NULL", (request_id,))


def source_context(connection, request_id, latest):
    anchor = connection.execute(
        """SELECT h.request_id, h.summary FROM handoffs h JOIN turns t USING(request_id)
           WHERE h.request_id=? OR t.committed_at IS NOT NULL ORDER BY t.rowid DESC LIMIT 1""", (request_id,)
    ).fetchone()
    if anchor and anchor["request_id"] == request_id:
        return None, [], anchor["summary"]
    summaries = active_summaries(connection, exclude=latest["request_id"]) if latest else []
    return latest, summaries, anchor["summary"] if anchor else None


def draft_context(connection, request_id, latest, *, model=None):
    previous, summaries, anchor = source_context(connection, request_id, latest)
    return previous, short_budget.bounded(summaries, model), anchor


def handoffs(connection):
    rows = connection.execute(
        """SELECT h.request_id,h.summary,h.classified,s.source_turn,t.committed_at
           FROM handoffs h JOIN turns t USING(request_id)
           JOIN short_summaries s ON s.handoff_id=h.request_id ORDER BY h.rowid,s.rowid"""
    )
    batches = {}
    for row in rows:
        request_id = row["request_id"]
        if request_id not in batches:
            batches[request_id] = {"request_id": request_id, "summary": row["summary"], "source_turns": [],
                                   "status": "pending_classification" if row["committed_at"] else "prepared"}
            if row["classified"]:
                batches[request_id]["status"] = "classified"
        batches[request_id]["source_turns"].append(row["source_turn"])
    return list(batches.values())
