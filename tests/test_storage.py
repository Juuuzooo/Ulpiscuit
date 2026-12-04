import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from moss.errors import ConflictError, ModelError
from moss.storage import AREAS, Store


class Stub:
    """Deterministic offline fixture."""

    def __init__(self):
        self.calls = []
        self.fail = None

    def draft(self, message, latest):
        self.calls.append(("draft", latest))
        if self.fail == "draft":
            raise TimeoutError("fixture")
        return "草稿 " + message

    def correct(self, message, draft):
        self.calls.append(("correct", draft))
        if self.fail == "correct":
            raise TimeoutError("fixture")
        return "校正 " + draft


class MemoryStub(Stub):
    def __init__(self):
        super().__init__()
        self.contexts = []
        self.batches = []

    def summarize(self, latest):
        self.calls.append(("summarize", latest["request_id"]))
        if self.fail == "summarize":
            raise TimeoutError("fixture")
        notes = [{"source": "user", "value": "007"}] if "007" in latest["message"] else []
        notes.append({"source": "assistant", "value": "校正"})
        return {"subject": "测试对象", "event": "虚构事件", "outcome": "待定",
                "important": bool("重点" in latest["message"]), "notes": notes}

    def handoff(self, summaries):
        self.batches.append([item["source_turn"] for item in summaries])
        if self.fail == "handoff":
            raise TimeoutError("fixture")
        return "已谈到虚构事件。"

    def draft_with_memory(self, message, latest, summaries, handoff):
        self.contexts.append((latest and latest["request_id"], summaries, handoff))
        return self.draft(message, latest)


class EventStub(MemoryStub):
    def __init__(self):
        super().__init__()
        self.by_turn = {}
        self.matches = []
        self.match_failure = None

    def summarize(self, latest):
        base = super().summarize(latest)
        events = self.by_turn.get(latest["request_id"], [])
        base["events"] = events
        values = dict.fromkeys(value for event in events for value in event["notes"])
        base["notes"] = [{"source": "user", "value": value} for value in values]
        return base

    def match_event(self, event, candidates):
        self.matches.append(event["title"])
        if self.match_failure == event["title"]:
            raise TimeoutError("fixture")
        return next((candidate["record_id"] for candidate in candidates if candidate["title"] == event["title"]), None)


def occurrence(title, quote, *notes, major=None):
    return {"title": title, "quote": quote, "notes": list(notes), "major": major}


def remove_v5_schema(connection):
    # Remove newer tables to rebuild a genuine database for the migration fixtures.
    for row in connection.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
        connection.execute(f'DROP TRIGGER "{row[0]}"')
    for name in ("conversation_history", "maintenance_calendar", "maintenance_changes", "trimmed_events", "habit_reviews",
                 "turn_basis", "memory_plans", "memory_clock", "midterm_records", "interaction_notes",
                 "interaction_rules", "interaction_events", "interaction_catalog", "interaction_turns"):
        connection.execute(f'DROP TABLE IF EXISTS "{name}"')
    connection.execute("DROP TABLE event_evidence")
    connection.execute("DROP TABLE long_events")
    connection.execute("DROP TABLE archive_choices")
    connection.execute("ALTER TABLE pending DROP COLUMN handoff_text")
    connection.execute("ALTER TABLE pending DROP COLUMN classify")
    connection.execute("ALTER TABLE handoffs DROP COLUMN classified")


def remove_v4_schema(connection):
    remove_v5_schema(connection)
    connection.execute("DROP TABLE short_summaries")
    connection.execute("DROP TABLE handoffs")
    connection.execute("ALTER TABLE pending DROP COLUMN memory_pipeline")


class StoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name) / "示例"
        self.store = Store(self.folder)
        self.model = Stub()
        self.time = datetime(2026, 12, 3, 10, 1, 2, tzinfo=timezone(timedelta(hours=11)))

    def send(self, request_id, message):
        return self.store.run_turn(request_id, message, lambda: self.time, self.model)

    def test_restart_in_fresh_process(self):
        result = self.send("turn1", "陶艺课编号 00007")
        code = ("import json,sys; from moss.storage import Store; "
                "print(json.dumps(Store(sys.argv[1]).snapshot()))")
        state = subprocess.check_output([sys.executable, "-B", "-c", code, str(self.folder)])
        self.assertEqual(json.loads(state), [result, None])
        self.assertEqual(self.store.operations()[0]["occurred_at"], "2026-12-02T23:01:02.000000+00:00")

    def test_retry_after_correction_timeout_uses_saved_draft(self):
        first = self.send("one", "上一轮")
        self.model.fail = "correct"
        with self.assertRaisesRegex(ModelError, "超时"):
            self.send("two", "本轮")
        self.store = Store(self.folder)
        self.assertEqual(self.store.snapshot(), (first, {"request_id": "two", "message": "本轮", "model_mode": "测试替身"}))
        with self.assertRaises(ConflictError):
            self.send("three", "第三条")
        with self.assertRaises(ConflictError):
            self.send("two", "换一个问题")

        self.model.fail = None
        reply = self.send("two", "本轮")
        self.assertEqual(self.send("two", "本轮"), reply)
        self.assertIsNone(self.store.pending())
        self.assertEqual(self.model.calls, [("draft", None), ("correct", "草稿 上一轮"),
                                           ("draft", first), ("correct", "草稿 本轮"), ("correct", "草稿 本轮")])
        operations = [op for op in self.store.operations() if op["request_id"] == "two"]
        self.assertEqual([(op["step"], op["status"]) for op in operations],
                         [("receive", "ok"), ("draft", "ok"), ("correct", "failed"), ("correct", "ok")])
        self.assertFalse(any("本轮" in str(op) for op in operations))

    def test_latest_and_old_request_ids_cannot_be_repurposed(self):
        first = self.send("one", "历史原文 unique-old-value")
        with self.assertRaises(ConflictError):
            self.send("one", "另一条消息")
        self.send("two", "新问答")
        with self.assertRaises(ConflictError):
            self.send("one", "历史原文 unique-old-value")
        self.assertNotIn("unique-old-value", str(self.store.snapshot()))
        self.assertEqual(self.store.history()["turns"][-1]["message"], first["message"])

    def test_failed_draft_does_not_publish(self):
        self.model.fail = "draft"
        with self.assertRaises(ModelError):
            self.send("turn", "原值 007")
        self.assertIsNone(self.store.latest())
        self.model.fail = None
        self.assertEqual(self.send("turn", "原值 007")["reply"], "校正 草稿 原值 007")

    def test_blank_correction_does_not_publish(self):
        self.model.correct = lambda message, draft: "   "
        with self.assertRaisesRegex(ModelError, "无效"):
            self.send("turn", "本轮")
        self.assertEqual(self.store.snapshot(), (None, {"request_id": "turn", "message": "本轮", "model_mode": "测试替身"}))

    def test_malformed_unicode_from_model_is_retryable(self):
        self.model.correct = lambda message, draft: chr(0xD800)
        with self.assertRaisesRegex(ModelError, "Unicode"):
            self.send("turn", "本轮")
        self.assertIsNone(self.store.latest())
        self.assertEqual(self.store.operations()[-1]["reason"], "invalid_output")

    def test_model_mode_survives_restart_and_prevents_cross_model_retry(self):
        self.model.identity, self.model.label = "offline-v1", "离线演示"
        self.model.fail = "correct"
        with self.assertRaises(ModelError):
            self.send("turn", "来源测试")
        self.store = Store(self.folder)
        self.model = Stub()
        self.model.identity, self.model.label = "model-service-v1", "模型 API"
        self.assertEqual(self.store.pending()["model_mode"], "离线演示")
        with self.assertRaisesRegex(ConflictError, "离线演示"):
            self.send("turn", "来源测试")
        self.assertEqual(self.model.calls, [])

        self.model.identity, self.model.label = "offline-v1", "恢复时标签"
        result = self.send("turn", "来源测试")
        self.assertEqual(result["model_mode"], "离线演示")
        self.model.identity, self.model.label = "model-service-v1", "模型 API"
        self.assertEqual(self.send("turn", "来源测试"), result)
        self.assertEqual(self.send("next", "新轮次")["model_mode"], "模型 API")

    def test_v1_pending_draft_is_regenerated_and_previous_source_remains_unknown(self):
        self.send("one", "旧问答")
        self.model.fail = "correct"
        with self.assertRaises(ModelError):
            self.send("two", "待校正")
        # Recreate the v1 receipt shape while retaining its committed/pending
        # slots, foreign keys and operation history.
        with closing(sqlite3.connect(self.store.path)) as connection:
            remove_v4_schema(connection)
            connection.execute("CREATE TABLE old_turns(request_id TEXT PRIMARY KEY NOT NULL,"
                               "received_at TEXT NOT NULL, committed_at TEXT)")
            connection.execute("INSERT INTO old_turns SELECT request_id,received_at,committed_at FROM turns")
            connection.execute("DROP TABLE turns")
            connection.execute("ALTER TABLE old_turns RENAME TO turns")
            connection.execute("UPDATE pending SET draft='旧草稿来源未知'")
            connection.execute("DROP TABLE maintenance_operations")
            connection.execute("PRAGMA user_version=1")
            connection.commit()

        self.store = Store(self.folder)
        self.model = Stub()
        self.model.label, self.model.identity = "新服务", "new-provider"
        self.assertEqual(self.store.latest()["model_mode"], "旧版工作区 · 模型来源未知")
        result = self.send("two", "待校正")
        self.assertEqual(result["model_mode"], "新服务")
        self.assertEqual(self.model.calls[1], ("correct", "草稿 待校正"))
        self.assertIn("legacy_model_rebound", [op["reason"] for op in self.store.operations()])

    def test_two_folders_keep_same_turn_id_isolated(self):
        self.send("turn", "陶艺课 00007")
        other = Store(self.folder.parent / "另一关系")
        other.run_turn("turn", "陶艺课 09000", lambda: self.time, self.model)
        self.assertEqual(Store(self.folder).latest()["message"], "陶艺课 00007")
        self.assertEqual(other.latest()["message"], "陶艺课 09000")

    def test_two_concurrent_retries_publish_one_turn(self):
        entered = threading.Event()
        release = threading.Event()
        normal_draft = self.model.draft

        def slow_draft(message, latest):
            entered.set()
            if not release.wait(2):
                raise RuntimeError("fixture stalled")
            return normal_draft(message, latest)

        self.model.draft = slow_draft
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(self.send, "turn", "同一条")
            self.assertTrue(entered.wait(2))
            try:
                other = Store(self.folder)  # opening an existing workspace is a read
                self.assertIsNone(other.latest())
                self.assertEqual(other.pending()["request_id"], "turn")
                second = executor.submit(other.run_turn, "turn", "同一条", lambda: self.time, self.model)
            finally:
                release.set()
            self.assertEqual(first.result(timeout=4), second.result(timeout=4))
        self.assertEqual([step for step, _ in self.model.calls], ["draft", "correct"])
        self.assertEqual(len(other.operations()), 3)

    def test_five_area_versions_and_sources(self):
        self.send("one", "虚构样例的来源")
        with closing(sqlite3.connect(self.store.path)) as connection:
            connection.execute("PRAGMA foreign_keys=ON")
            self.assertEqual(set(AREAS), {area for area, in connection.execute("SELECT area FROM areas")})
            connection.execute("INSERT INTO memory_versions VALUES ('event',1,'short_term',"
                               "'摘要','model_inference','one',1)")
            connection.execute("INSERT INTO memory_versions VALUES ('note',1,'notes',"
                               "'007','user_statement','one',1)")
            connection.execute("INSERT INTO memory_links VALUES ('event',1,'note',1,'note')")
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("INSERT INTO memory_versions VALUES ('note',2,'notes',"
                                   "'008','user_statement','one',1)")
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("INSERT INTO memory_versions VALUES ('bad',1,'notes',"
                                   "'没有来源轮次','user_statement','another_workspace',1)")

    def test_add_and_inspect_five_areas_after_reopen(self):
        self.send("example", "虚构资料中的编号为 0007")
        note = self.store.add_record("notes", " 0007 ", "user_statement", source_turn="example")
        examples = {"notes": note}
        for area in ("short_term", "long_term", "behavior"):
            examples[area] = self.store.add_record(area, "提及了一个编号", "model_inference",
                                                   source_turn="example", note_ids=[note["record_id"]])
        examples["personality"] = self.store.add_record("personality", "示例设定", "owner_setting")
        self.send("another", "换轮后仍需溯源")
        self.store = Store(self.folder)
        for area in AREAS:
            with self.subTest(area=area):
                self.assertEqual(self.store.records(area), [examples[area]])
        self.assertEqual(self.store.records("notes")[0]["content"], " 0007 ")
        self.assertEqual(self.store.records("long_term")[0]["notes"], [{"record_id": note["record_id"], "version": 1}])
        self.assertEqual(self.store.records("short_term")[0]["source_turn"], "example")
        self.assertTrue(self.store.records("behavior")[0]["active"])

    def test_link_rejects_foreign_workspace_or_non_note_and_rolls_back(self):
        other = Store(self.folder.parent / "other")
        self.send("turn", "同名虚构活动")
        other.run_turn("turn", "同名虚构活动", lambda: self.time, self.model)
        local = self.store.add_record("notes", "007", "user_statement", source_turn="turn")
        foreign = other.add_record("notes", "008", "user_statement", source_turn="turn")
        with self.assertRaisesRegex(ValueError, "本工作区"):
            self.store.add_record("long_term", "虚构摘要", "model_inference", source_turn="turn",
                                  note_ids=[local["record_id"], foreign["record_id"]])
        non_note = self.store.add_record("behavior", "虚构行为", "owner_setting")
        with self.assertRaisesRegex(ValueError, "有效笔记"):
            self.store.add_record("long_term", "虚构摘要", "model_inference", source_turn="turn",
                                  note_ids=[non_note["record_id"]])
        self.assertEqual(self.store.records("long_term"), [])
        self.assertEqual(other.records("notes"), [foreign])

    def test_add_record_rejects_missing_source_and_uncommitted_turn(self):
        with self.assertRaises(ValueError):
            self.store.add_record("notes", "007", "user_statement")
        with self.assertRaises(ValueError):
            self.store.add_record("notes", "007", "user_statement", source_turn="missing")
        self.model.fail = "draft"
        with self.assertRaises(ModelError):
            self.send("pending", "尚未提交")
        with self.assertRaisesRegex(ValueError, "已完成"):
            self.store.add_record("notes", "007", "user_statement", source_turn="pending")
        self.assertEqual(self.store.records("notes"), [])

    def test_foreign_database_is_preserved(self):
        folder = self.folder.parent / "other-db"
        folder.mkdir()
        with closing(sqlite3.connect(folder / "moss.sqlite3")) as connection:
            connection.execute("CREATE TABLE unrelated(id INTEGER)")
            connection.execute("INSERT INTO unrelated VALUES (42)")
            connection.commit()
        with self.assertRaisesRegex(ValueError, "版本"):
            Store(folder)
        with closing(sqlite3.connect(folder / "moss.sqlite3")) as connection:
            self.assertEqual(connection.execute("SELECT id FROM unrelated").fetchone(), (42,))

    def test_maintenance_rollback_reopen_retry_and_migration_from_v2(self):
        row = self.store.add_record("short_term", "虚构原文", "owner_setting")
        with closing(sqlite3.connect(self.store.path)) as connection:
            remove_v4_schema(connection)
            connection.execute("DROP TABLE maintenance_operations")
            connection.execute("PRAGMA user_version=2")
            connection.commit()
        self.store = Store(self.folder)

        def change(execute):
            execute("UPDATE memory_versions SET content=content || ? WHERE record_id=?", ("+", row["record_id"]))

        def fail(execute):
            change(execute)
            raise ValueError("虚构错误内容")

        with self.assertRaisesRegex(ValueError, "虚构错误内容"):
            self.store.run_maintenance("sample", "week_0", lambda: self.time, fail, reason="manual_replay")
        self.store = Store(self.folder)
        self.assertEqual(self.store.records("short_term")[0]["content"], "虚构原文")
        self.assertTrue(self.store.run_maintenance("sample", "week_0", lambda: self.time, change, reason="manual_replay"))
        self.assertFalse(self.store.run_maintenance("sample", "week_0", lambda: self.time, fail))
        self.assertTrue(self.store.run_maintenance("sample", "week_1", lambda: self.time, change))
        self.assertEqual(self.store.records("short_term")[0]["content"], "虚构原文++")
        log = self.store.maintenance_operations()
        self.assertEqual([op["status"] for op in log], ["failed", "ok", "ok"])
        self.assertEqual(log[0]["error_code"], "change_failed")
        self.assertEqual(log[0]["reason"], "manual_replay")
        self.assertEqual(log[0]["occurred_at"], "2026-12-02T23:01:02.000000+00:00")
        self.assertNotIn("虚构", str(log))

    def test_maintenance_concurrent_connections_commit_once(self):
        self.store.add_record("notes", "009", "owner_setting")
        other = Store(self.folder)
        barrier = threading.Barrier(2)
        calls = []

        def run(store):
            def change(execute):
                calls.append("effective")
                execute("UPDATE memory_versions SET content=content || '+' WHERE area='notes'")
            barrier.wait(timeout=3)
            return store.run_maintenance("fixture", "cycle_1", lambda: self.time, change)

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sorted(executor.map(run, (self.store, other))), [False, True])
        self.assertEqual(calls, ["effective"])
        self.assertEqual(other.records("notes")[0]["content"], "009+")
        self.assertEqual(len(self.store.maintenance_operations()), 1)

    def test_maintenance_callback_cannot_commit_its_own_transaction(self):
        self.store.add_record("long_term", "初始", "owner_setting")

        def wrong(execute):
            execute("UPDATE memory_versions SET content='中途修改'")
            execute("COMMIT")

        with self.assertRaises(sqlite3.DatabaseError):
            self.store.run_maintenance("fixture", "cycle_2", lambda: self.time, wrong)
        self.assertEqual(self.store.records("long_term")[0]["content"], "初始")
        self.assertEqual(self.store.maintenance_operations()[0]["status"], "failed")

    def test_memory_pipeline_persists_notes_and_deduplicates_context(self):
        self.model = MemoryStub()
        self.send("one", "重点编号 007")
        self.assertEqual(self.model.contexts, [(None, [], None)])
        self.send("two", "继续")
        self.store = Store(self.folder)
        self.assertEqual(self.model.contexts[-1], ("one", [], None))
        summary = self.store.records("short_term")[0]
        self.assertTrue(json.loads(summary["content"])["important"])
        notes = {n["record_id"]: (n["content"], n["origin"]) for n in self.store.records("notes")}
        pinned = [notes[n["record_id"]] for n in summary["notes"]]
        self.assertCountEqual(pinned, [("007", "user_statement"), ("校正", "model_inference")])
        self.send("three", "继续")
        latest, earlier, anchor = self.model.contexts[-1]
        self.assertEqual((latest, anchor), ("two", None))
        self.assertEqual([item["source_turn"] for item in earlier], ["one"])

    def test_strict_boundary_and_anchor_after_segment_change(self):
        self.model = MemoryStub()
        self.send("a", "虚构第一轮")
        self.time += timedelta(hours=12, minutes=59)
        self.send("b", "尚在同一段")
        self.time += timedelta(hours=13)
        self.send("c", "恰好等于阈值")
        self.assertEqual(self.store.handoffs(), [])
        self.time += timedelta(hours=13, seconds=1)
        self.send("d", "跨段首轮")
        anchor = "已谈到虚构事件。"
        self.assertEqual(self.model.contexts[-1], (None, [], anchor))
        self.assertEqual(self.store.handoffs(), [{"request_id": "d", "source_turns": ["a", "b", "c"],
                                                 "summary": anchor, "status": "pending_classification"}])
        self.send("e", "跨段第二轮")
        self.assertEqual(self.model.contexts[-1], ("d", [], anchor))
        self.time += timedelta(hours=15)
        self.send("f", "又一次跨段")
        self.assertEqual(self.model.batches, [["a", "b", "c"], ["d", "e"]])

    def test_handoff_failure_and_correction_restart_reuse_successful_steps(self):
        self.model = MemoryStub()
        first = self.send("a", "重点编号 007")
        self.time += timedelta(hours=13, microseconds=1)
        self.model.fail = "handoff"
        with self.assertRaises(ModelError):
            self.send("b", "跨段")
        self.assertEqual(self.store.latest(), first)
        self.assertEqual(self.store.handoffs(), [])
        self.store = Store(self.folder)
        self.time -= timedelta(hours=2)  # retry uses the saved arrival time
        self.model.fail = "correct"
        with self.assertRaises(ModelError):
            self.send("b", "跨段")
        self.assertEqual(self.store.handoffs()[0]["status"], "prepared")
        self.store = Store(self.folder)
        self.model.fail = None
        self.send("b", "跨段")
        self.assertEqual(len(self.model.contexts), 2)
        self.assertEqual(self.model.batches, [["a"], ["a"]])
        self.assertEqual([item for item in self.model.calls if item[0] == "summarize"], [("summarize", "a")])
        self.assertEqual(len(self.store.records("notes")), 2)
        self.assertEqual(len(self.store.handoffs()), 1)

    def test_v3_pending_draft_upgrade_uses_short_window_protocol(self):
        self.send("a", "重点编号 007")
        self.model.fail = "correct"
        with self.assertRaises(ModelError):
            self.send("b", "需要重试")
        with closing(sqlite3.connect(self.store.path)) as connection:
            remove_v4_schema(connection)
            connection.execute("PRAGMA user_version=3")
            connection.commit()
        self.store = Store(self.folder)
        self.model = MemoryStub()
        self.send("b", "需要重试")
        self.assertEqual(self.model.contexts, [("a", [], None)])
        self.assertEqual(len(self.store.records("short_term")), 1)

    def test_invalid_summary_notes_and_oversized_handoff_never_publish(self):
        self.model = MemoryStub()
        first = self.send("a", "编号 007")
        self.time += timedelta(hours=14)
        original_summarize = self.model.summarize

        def invented_note(latest):
            result = original_summarize(latest)
            result["notes"].append({"source": "user", "value": "不存在的编号"})
            return result

        self.model.summarize = invented_note
        with self.assertRaises(ModelError):
            self.send("b", "跨段")
        self.assertEqual(self.store.records("short_term"), [])
        self.assertEqual(self.store.records("notes"), [])
        self.model.summarize = original_summarize
        self.model.handoff = lambda summaries: "界" * 131
        with self.assertRaisesRegex(ModelError, "130"):
            self.send("b", "跨段")
        self.assertEqual(self.store.latest(), first)
        self.assertEqual(self.store.handoffs(), [])
        self.model.handoff = lambda summaries: "界" * 130
        self.send("b", "跨段")
        self.assertEqual(len(self.store.records("short_term")), 1)
        self.assertEqual(self.store.handoffs()[0]["source_turns"], ["a"])

    def test_event_classification_by_distinct_user_turn_and_note_version(self):
        self.model = EventStub()
        first = occurrence("陶艺体验", "陶艺编号 007", "007")
        second = occurrence("陶艺展", "陶艺展编号 008", "008")
        self.model.by_turn["one"] = [first, first, second]
        self.send("one", "陶艺编号 007，陶艺展编号 008。")
        self.time += timedelta(hours=14)
        self.send("two", "这堂陶艺课我要改期。")
        events = {event["title"]: event for event in self.store.events()}
        self.assertEqual({e["tier"] for e in events.values()}, {"decay"})
        existing_id = events["陶艺体验"]["record_id"]
        self.assertEqual([n["content"] for n in self.store.event_notes(existing_id)], ["007"])
        self.assertEqual(events["陶艺体验"]["user_turns"], ["one"])
        self.model.by_turn["two"] = [occurrence("陶艺体验", "这堂陶艺课我要改期")]
        self.time += timedelta(hours=14)
        self.send("three", "继续")
        repeat = next(e for e in self.store.events() if e["record_id"] == existing_id)
        self.assertEqual(repeat["tier"], "retained")
        self.assertEqual(repeat["user_turns"], ["one", "two"])
        self.assertIn("改期", repeat["summary"])
        self.assertNotIn("008", repeat["summary"])
        self.assertEqual(self.store.event_notes(existing_id)[0]["source_turn"], "one")
        with self.assertRaises(ValueError):
            Store(self.folder.parent / "其他关系").event_notes(existing_id)
        self.assertEqual([h["status"] for h in self.store.handoffs()], ["classified", "classified"])

    def test_classification_failure_resumes_choices_without_partial_long_term_writes(self):
        self.model = EventStub()
        major = {"cause": "得到录取", "result": "搬了家", "impact": "现在能和家人一起住"}
        self.model.by_turn["one"] = [occurrence("录取", "得到录取，搬了家，现在能和家人一起住", major=major),
                                     occurrence("买箱子", "买了箱子"), occurrence("寄快递", "明天寄快递")]
        first = self.send("one", "得到录取，搬了家，现在能和家人一起住。买了箱子，明天寄快递。")
        self.time += timedelta(hours=14)
        self.model.match_failure = "寄快递"
        with self.assertRaises(ModelError):
            self.send("two", "继续")
        self.assertEqual(self.store.latest(), first)
        self.assertEqual(self.store.handoffs(), [])
        self.assertEqual(self.store.events(), [])
        self.assertEqual(self.store.records("behavior"), [])
        self.store = Store(self.folder)
        self.model.match_failure = None
        self.send("two", "继续")
        self.send("two", "继续")
        self.assertEqual(self.model.matches, ["买箱子", "寄快递", "寄快递"])
        self.assertEqual(self.model.batches, [["one"]])
        self.assertEqual(len(self.store.events()), 3)
        behavior = json.loads(self.store.records("behavior")[0]["content"])
        self.assertEqual(behavior["impact"], major["impact"])
        self.assertEqual(behavior["cause"], major["cause"])
        self.assertEqual(behavior["result"], major["result"])
        self.assertEqual(behavior["quote"], "得到录取，搬了家，现在能和家人一起住")
        self.assertEqual(behavior["source_turn"], "one")
        self.assertIn(behavior["event_id"], [e["record_id"] for e in self.store.events()])

    def test_v4_unclassified_batch_recovers_without_inventing_user_evidence(self):
        self.model = MemoryStub()
        self.send("one", "编号 007")
        self.time += timedelta(hours=14)
        self.send("two", "你好")
        with closing(sqlite3.connect(self.store.path)) as connection:
            remove_v5_schema(connection)
            connection.execute("PRAGMA user_version=4")
            connection.commit()
        self.store = Store(self.folder)
        self.model = EventStub()
        self.time += timedelta(hours=14)
        self.send("three", "继续")
        events = self.store.events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["tier"], "decay")
        self.assertEqual(events[0]["user_turns"], [])
        self.assertEqual(events[0]["evidence"][0]["kind"], "legacy_summary")
        self.assertIsNone(events[0]["evidence"][0]["quote"])
        self.assertEqual([h["status"] for h in self.store.handoffs()], ["classified", "classified"])

    def test_mixed_summary_formats_reopen_and_archive_only_recorded_events(self):
        self.model = MemoryStub()
        self.send("old", "编号 007")
        self.send("new", "以后等我说完。")
        self.model.summarize = lambda latest: {"summary": "用户想先把话说完。", "notes": []}
        self.send("recent", "今天先到这里")
        self.store = Store(self.folder)
        self.send("next", "我们上次谈到了什么？")
        previous, earlier, _ = self.model.contexts[-1]
        self.assertEqual(previous, "recent")
        self.assertEqual([item["source_turn"] for item in earlier], ["old", "new"])
        self.assertEqual(earlier[1]["summary"], "用户想先把话说完。")
        self.time += timedelta(hours=14)
        self.model = EventStub()
        self.send("handoff", "我们继续。")
        event, = self.store.events()
        self.assertEqual(event["title"], "虚构事件")
        self.assertEqual(event["user_turns"], [])
        self.assertEqual(event["source_turns"], ["old"])

    def test_archive_database_failure_after_first_event_rolls_back_all_public_writes(self):
        self.model = EventStub()
        self.model.by_turn["one"] = [occurrence("第一场", "周一那场"), occurrence("第二场", "周二那场")]
        latest = self.send("one", "周一那场和周二那场都想去。")
        with closing(sqlite3.connect(self.store.path)) as connection:
            connection.execute("""CREATE TRIGGER fixture_failure BEFORE INSERT ON long_events WHEN NEW.title='第二场'
                                  BEGIN SELECT RAISE(ABORT,'fixture'); END""")
        self.time += timedelta(hours=14)
        with self.assertRaisesRegex(ModelError, "归档写入失败"):
            self.send("two", "继续")
        self.assertEqual(self.store.latest(), latest)
        self.assertEqual(self.store.handoffs(), [])
        self.assertEqual(self.store.records("long_term"), [])
        self.assertEqual(self.store.operations()[-1]["reason"], "archive_write_failed")
        with closing(sqlite3.connect(self.store.path)) as connection:
            connection.execute("DROP TRIGGER fixture_failure")
        self.store = Store(self.folder)
        other = Store(self.folder)
        with ThreadPoolExecutor(max_workers=2) as pool:
            retries = [pool.submit(store.run_turn, "two", "继续", lambda: self.time, self.model)
                       for store in (self.store, other)]
            self.assertEqual(retries[0].result(timeout=4), retries[1].result(timeout=4))
        self.assertEqual(len(self.store.events()), 2)
        self.assertEqual(len(self.store.handoffs()), 1)
        self.assertEqual(self.model.matches, ["第二场"])


if __name__ == "__main__":
    unittest.main()
