"""Explicit replay policy for quarterly decay, capacity and weekly habit review.

calendar-codepoints-v1 uses UTC calendar months anchored to origin, counts
Unicode code points per summary, and rounds fractional selections/lengths up.
Capacity is the number of active decay events. No policy runs implicitly.
"""

import calendar
import json
from datetime import timedelta, timezone
from uuid import uuid4


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS maintenance_calendar
       (kind TEXT PRIMARY KEY, origin TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS trimmed_events
       (event_id TEXT PRIMARY KEY REFERENCES interaction_catalog(event_id) ON DELETE CASCADE)""",
    """CREATE TABLE IF NOT EXISTS habit_reviews
       (event_id TEXT PRIMARY KEY REFERENCES interaction_catalog(event_id) ON DELETE CASCADE,
        state TEXT NOT NULL, since TEXT NOT NULL, rule_id TEXT)""",
    """CREATE TABLE IF NOT EXISTS maintenance_changes
       (kind TEXT NOT NULL, cycle_id TEXT NOT NULL,
        event_id TEXT NOT NULL REFERENCES interaction_catalog(event_id) ON DELETE CASCADE,
        detail TEXT NOT NULL, PRIMARY KEY(kind,cycle_id,event_id))""",
)


def _utc(stamp):
    if stamp.utcoffset() is None:
        raise ValueError("维护时间需要带时区。")
    return stamp.astimezone(timezone.utc)


def _stamp(moment):
    return moment.isoformat(timespec="microseconds")


def _positive(value):
    return type(value) is int and value > 0


def _validate(policy):
    if (not isinstance(policy, dict) or policy.get("profile") != "calendar-codepoints-v1"
            or policy.keys() - {"profile", "quarterly", "capacity_records", "weekly"}
            or type(policy.get("quarterly", False)) is not bool):
        raise ValueError("请显式指定支持的维护 profile 及相应参数。")
    if "capacity_records" in policy and not _positive(policy["capacity_records"]):
        raise ValueError("衰减区容量须为正整数。")
    if "weekly" in policy:
        weekly = policy["weekly"]
        counts = ("window_days", "candidate_turns", "promote_turns", "promote_days", "lapse_days")
        if (not isinstance(weekly, dict) or set(weekly) != {*counts, "rules"}
                or not all(_positive(weekly[k]) for k in counts)
                or weekly["candidate_turns"] > weekly["promote_turns"]
                or weekly["promote_days"] > min(weekly["window_days"] + 1, weekly["promote_turns"])
                or not isinstance(weekly["rules"], dict)):
            raise ValueError("周复评需要明确的时间窗、用户证据门槛、降级期限与习惯映射。")
        for event_id, rule in weekly["rules"].items():
            if (not isinstance(event_id, str) or not event_id or not isinstance(rule, dict)
                    or rule.keys() != {"scope", "action"}
                    or not all(isinstance(s, str) and s.strip() for s in rule.values())):
                raise ValueError("习惯映射需要具体事项编号、适用范围与行为。")
    if not any(policy.get(k) for k in ("quarterly", "capacity_records", "weekly")):
        raise ValueError("请指定至少一个维护项目。")


def _quarter_due(origin, periods):
    month_index = origin.month - 1 + periods * 3
    year, month = origin.year + month_index // 12, month_index % 12 + 1
    return origin.replace(year=year, month=month, day=min(origin.day, calendar.monthrange(year, month)[1]))


def _events(connection, tier, moment):
    # The original event date determines its stable age even after re-summary.
    # Events are eligible only once their first archive was committed.
    return connection.execute("""
        SELECT e.record_id,e.version,e.tier,m.content,m.source_turn,c.source_turn AS first_turn
        FROM long_events e JOIN memory_versions m ON (m.record_id,m.version)=(e.record_id,e.version)
        JOIN interaction_catalog c ON c.event_id=e.record_id
        JOIN turns t ON t.request_id=c.source_turn
        WHERE m.active=1 AND e.tier=? AND NOT EXISTS(
            SELECT 1 FROM trimmed_events x WHERE x.event_id=e.record_id)
        AND EXISTS(SELECT 1 FROM event_evidence v JOIN turns b ON b.request_id=v.batch_id
                   WHERE v.event_id=e.record_id AND b.committed_at<=?)
        ORDER BY t.received_at,t.rowid,e.rowid""", (tier, _stamp(moment))).fetchall()


def _extract(text, maximum):
    if len(text) <= maximum:
        return text
    # The offline preview marks an omitted ending. Live callers can supply a
    # summarizer(text, maximum) while the host enforces the same length bound.
    return text[:maximum-1] + "…" if maximum > 1 else text[:1]


def _compress(connection, row, summarize):
    event_id, version = row["record_id"], row["version"]
    body = json.loads(row["content"])
    original = body.get("summary") or body["title"]
    maximum = (len(original) + 1) // 2
    result = summarize(original, maximum)
    if not isinstance(result, str) or not result.strip() or len(result) > maximum:
        raise ValueError("维护摘要必须有内容且在本周期的半长预算内。")
    if result != original:
        connection.execute("UPDATE memory_versions SET active=0 WHERE record_id=? AND version=?", (event_id, version))
        body["summary"] = result
        connection.execute("INSERT INTO memory_versions VALUES (?,?, 'long_term',?, 'model_inference',?,1)",
                           (event_id, version + 1, json.dumps(body, ensure_ascii=False), row["source_turn"]))
        connection.execute("""INSERT INTO memory_links SELECT from_id,?,to_id,to_version,relation
                              FROM memory_links WHERE from_id=? AND from_version=?""", (version + 1, event_id, version))
        connection.execute("UPDATE long_events SET version=? WHERE record_id=?", (version + 1, event_id))
        connection.execute("UPDATE interaction_catalog SET version=version+1 WHERE event_id=?", (event_id,))
    return {"before_length": len(original), "after_length": len(result),
            "before_version": version, "after_version": version + int(result != original)}


def _evidence(connection, event_id, moment):
    # Live admitted self-reports and archived self-reports share source_turn IDs.
    # System reads, assistants, duplicate archive rows and future turns add zero.
    return connection.execute("""
        SELECT DISTINCT t.request_id,t.received_at FROM turns t JOIN (
          SELECT source_turn FROM interaction_events WHERE event_id=?
          UNION SELECT source_turn FROM event_evidence WHERE event_id=? AND kind='user_statement'
        ) v ON v.source_turn=t.request_id WHERE t.committed_at<=? ORDER BY t.received_at,t.rowid""",
                              (event_id, event_id, _stamp(moment))).fetchall()


def _review(connection, row, moment, weekly, summarize):
    event_id = row["record_id"]
    mentions = _evidence(connection, event_id, moment)
    if len(mentions) < 2:
        return None
    info = _compress(connection, row, summarize)
    rule = weekly["rules"].get(event_id)
    if not rule:
        return info
    prior = connection.execute("SELECT * FROM habit_reviews WHERE event_id=?", (event_id,)).fetchone()
    previous = prior["state"] if prior else "retained"
    state = previous
    recent = [r for r in mentions if r["received_at"] >= _stamp(moment - timedelta(days=weekly["window_days"]))]
    rule_id = prior["rule_id"] if prior else None
    last = mentions[-1]["received_at"]
    cutoff = _stamp(moment - timedelta(days=weekly["lapse_days"]))
    if (previous == "retained" and len(recent) >= weekly["candidate_turns"] and last > cutoff
            and (not prior or last > prior["since"])):
        state = "candidate"
    elif previous == "candidate":
        if last <= cutoff:
            state = "retained"
        elif (len(recent) >= weekly["promote_turns"] and recent[-1]["received_at"] > prior["since"]
              and len({r["received_at"][:10] for r in recent}) >= weekly["promote_days"]):
            state, rule_id = "promoted", uuid4().hex
            source = recent[-1]["request_id"]
            quote = connection.execute("""SELECT quote FROM event_evidence WHERE event_id=? AND source_turn=?
                                          AND kind='user_statement' UNION ALL
                                          SELECT json_extract(payload,'$.quote') FROM interaction_events
                                          WHERE event_id=? AND source_turn=? LIMIT 1""",
                                       (event_id, source, event_id, source)).fetchone()[0]
            body = {**rule, "kind": "habit", "target": "本工作区用户", "event_id": event_id,
                    "source_turns": [r["request_id"] for r in recent], "quote": quote}
            connection.execute("INSERT INTO memory_versions VALUES (?,1,'behavior',?,'model_inference',?,1)",
                               (rule_id, json.dumps(body, ensure_ascii=False), source))
            connection.execute("INSERT INTO interaction_rules VALUES (?,'habit',?,NULL)", (rule_id, rule["scope"]))
            connection.execute("INSERT INTO memory_links VALUES (?,1,?,?,'event')",
                               (rule_id, event_id, info["after_version"]))
    if state != previous:
        connection.execute("""INSERT INTO habit_reviews VALUES (?,?,?,?)
                              ON CONFLICT(event_id) DO UPDATE SET state=excluded.state,
                              since=excluded.since,rule_id=excluded.rule_id""",
                           (event_id, state, _stamp(moment), rule_id))
    return {**info, "previous": previous, "state": state, "rule_id": rule_id,
            "source_turns": [r["request_id"] for r in recent]}


def _apply(connection, kind, moment, policy, summarize):
    tier = "retained" if kind == "weekly" else "decay"
    rows = _events(connection, tier, moment)
    if kind == "quarterly":
        rows = rows[:(len(rows) + 1) // 2]
    elif kind == "capacity":
        trim = 0
        while len(rows) - trim >= policy["capacity_records"]:
            trim += (len(rows) - trim + 9) // 10
        rows = rows[:trim]
    for row in rows:
        event_id = row["record_id"]
        if kind == "capacity":
            connection.execute("INSERT INTO trimmed_events VALUES (?)", (event_id,))
            connection.execute("UPDATE memory_versions SET active=0 WHERE record_id=? AND active=1", (event_id,))
            info = {"state": "trimmed", "version": row["version"], "source_turn": row["first_turn"]}
        elif kind == "weekly":
            info = _review(connection, row, moment, policy["weekly"], summarize)
        else:
            info = _compress(connection, row, summarize)
        if info is not None:
            yield {"event_id": event_id, "source_turn": row["first_turn"], **info}


def history(connection):
    return [{"kind": row["kind"], "cycle": row["cycle_id"], **json.loads(row["detail"])}
            for row in connection.execute("SELECT * FROM maintenance_changes ORDER BY rowid")]


def _cycle(store, kind, origin, moment, policy, summarize):
    identifier = moment.strftime("%Y%m%dT%H%M%S%fZ")
    operation = "memory_" + kind
    with store._transaction(write=True) as connection:
        connection.execute("INSERT OR IGNORE INTO maintenance_calendar VALUES (?,?)", (kind, _stamp(origin)))
        saved = connection.execute("SELECT origin FROM maintenance_calendar WHERE kind=?", (kind,)).fetchone()[0]
        if saved != _stamp(origin):
            raise ValueError("本工作区已有维护起点，请沿用原时间以免重复执行周期。")
        if connection.execute("""SELECT 1 FROM maintenance_operations WHERE operation_id=?
                                 AND cycle_id=? AND status='ok'""", (operation, identifier)).fetchone():
            return None
        connection.execute("SAVEPOINT apply_cycle")
        failure = None
        try:
            changes = list(_apply(connection, kind, moment, policy, summarize))
            for change in changes:
                connection.execute("INSERT INTO maintenance_changes VALUES (?,?,?,?)",
                                   (kind, identifier, change["event_id"], json.dumps(change, ensure_ascii=False)))
        except Exception as exc:
            failure = exc
            connection.execute("ROLLBACK TO apply_cycle")
        connection.execute("RELEASE apply_cycle")
        connection.execute("""INSERT INTO maintenance_operations
            (operation_id,cycle_id,status,reason,error_code,occurred_at) VALUES (?,?,?,?,?,?)""",
                           (operation, identifier, "failed" if failure else "ok", "explicit_policy",
                            "change_failed" if failure else None, _stamp(moment)))
    if failure:
        raise failure
    return {"kind": kind, "as_of": _stamp(moment), "changes": changes}


def run(store, *, origin, as_of, policy, summarize=None):
    """Apply only explicitly enabled due cycles, in chronological order."""
    _validate(policy)
    origin, as_of = _utc(origin), _utc(as_of)
    if as_of < origin:
        raise ValueError("复评时间不能早于维护起点。")
    cycles = []
    if policy.get("quarterly"):
        n = 1
        while (due := _quarter_due(origin, n)) <= as_of:
            cycles.append((due, "quarterly"))
            n += 1
    if "weekly" in policy:
        for n in range(1, (as_of - origin).days // 7 + 1):
            cycles.append((origin + timedelta(weeks=n), "weekly"))
    if "capacity_records" in policy:
        cycles.append((as_of, "capacity"))
    reports = []
    for due, kind in sorted(cycles, key=lambda cycle: cycle[0]):
        result = _cycle(store, kind, origin, due, policy, summarize or _extract)
        if result is not None:
            reports.append(result)
    return reports
