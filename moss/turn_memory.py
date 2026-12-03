"""Checkpoints for the independent memory decision, and its published references."""

import hashlib
import json

from . import memory_records, short_budget, short_term
from .errors import ModelError
from .judgment import validate_judgment


SCHEMA = (
    """CREATE TABLE memory_plans (
           request_id TEXT PRIMARY KEY REFERENCES turns,
           generation INTEGER, persona_hash TEXT, payload TEXT
       )""",
    """CREATE TABLE turn_basis (
           request_id TEXT PRIMARY KEY REFERENCES turns, basis TEXT NOT NULL
       )""",
    "CREATE TABLE memory_clock (generation INTEGER NOT NULL)",
    "INSERT INTO memory_clock VALUES (0)",
)

# User-visible records and their links may change between a failed correction
# and its retry. Even an in-place update through run_maintenance invalidates it.
CLOCK_TRIGGERS = {
    f"advance_{table}_{op.lower()}": (table, op)
    for table in ("memory_versions", "memory_links")
    for op in ("INSERT", "UPDATE", "DELETE")
}
SCHEMA += tuple(
    f"""CREATE TRIGGER {name} AFTER {op} ON {table}
        BEGIN UPDATE memory_clock SET generation=generation+1; END"""
    for name, (table, op) in CLOCK_TRIGGERS.items()
)


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def generation(connection):
    return connection.execute("SELECT generation FROM memory_clock").fetchone()[0]


def fingerprint(data):
    return hashlib.sha256(encode(data).encode("utf-8")).hexdigest()


def prepare(connection, request_id, message, latest, model, persona):
    source = short_term.source_context(connection, request_id, latest)
    context = (source[0], short_budget.bounded(source[1], model), source[2])
    index = memory_records.index(connection, persona)
    judgment = model.judge(message, *context, index)
    validate_judgment(judgment, message, index, latest=context[0], summaries=context[1])
    material = memory_records.resolve(connection, request_id, message, context[0], index, judgment)
    if judgment.get("short_reads"):
        material["short_reads"] = judgment["short_reads"]
    return {"context": context, "judgment": judgment, "material": material,
            "input_hash": fingerprint([source, index])}


def inputs_unchanged(connection, request_id, message, latest, persona, plan):
    # An unrelated record may advance the clock without changing any model
    # input. Compare the source window before compression to avoid a model call.
    source = short_term.source_context(connection, request_id, latest)
    index = memory_records.index(connection, persona)
    if fingerprint([source, index]) != plan.get("input_hash"):
        return False
    try:
        resolved = memory_records.resolve(connection, request_id, message, source[0], index, plan["judgment"])
    except ModelError:
        return False
    if plan["judgment"].get("short_reads"):
        resolved["short_reads"] = plan["judgment"]["short_reads"]
    return resolved == plan["material"]


def publish_basis(connection, request_id, plan):
    material = plan["material"]
    previous, summaries, handoff = plan["context"]
    events = []
    for event in material["events"]:
        item = {k: event[k] for k in ("record_id", "version", "title", "source_turn") if k in event}
        item["notes"] = [{k: n[k] for k in ("record_id", "version", "field", "source_turn")}
                         for n in event["notes"]]
        events.append(item)
    rules = [{k: rule[k] for k in ("record_id", "version", "scope", "kind", "reason", "source_turn") if k in rule}
             for rule in material["rules"]]
    basis = {"reference": material["reference"], "intent": material["intent"], "events": events,
             "choices": material["choices"], "rules": rules, "fields": material["fields"],
             "short_reads": material.get("short_reads", []),
             "previous_turn": previous and previous["request_id"],
             "summarized_turns": [turn for row in summaries
                                  for turn in row.get("source_turns", [row.get("source_turn")])]}
    basis["attributions"] = [{k: item[k] for k in ("speaker", "experiencer")}
                             for item in plan["judgment"]["events"]]
    basis["written_events"] = [row[0] for row in connection.execute(
        "SELECT event_id FROM interaction_events WHERE source_turn=? ORDER BY position", (request_id,))]
    basis["written_rules"] = [dict(row) for row in connection.execute(
        """SELECT r.record_id,m.version,r.kind FROM interaction_rules r JOIN memory_versions m USING(record_id)
           WHERE m.source_turn=? AND m.active=1""", (request_id,))]
    if handoff:
        row = connection.execute("SELECT request_id FROM handoffs ORDER BY rowid DESC LIMIT 1").fetchone()
        basis["handoff_id"] = row["request_id"] if row else None
    connection.execute("INSERT INTO turn_basis VALUES (?, ?)", (request_id, encode(basis)))
