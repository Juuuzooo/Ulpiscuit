"""Local conversation history, migration and publication boundaries."""

import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from moss.errors import ModelError
from moss.models import OfflineModel
from moss.storage import Store


class HistoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.store = Store(self.folder)
        self.model = OfflineModel()
        self.now = datetime(2026, 3, 1, tzinfo=timezone.utc)

    def send(self, request_id, message):
        return self.store.run_turn(request_id, message, lambda: self.now, self.model)

    def test_pages_are_stable_across_new_publications_and_workspace_reopen(self):
        self.assertEqual(self.store.history(), {"turns": [], "next_before": None})
        for key in ("a", "b", "c", "d"):
            self.send(key, "问候 " + key)
        page = self.store.history(limit=2)
        self.assertEqual([row["request_id"] for row in page["turns"]], ["d", "c"])
        latest = self.store.latest()
        self.assertEqual(page["turns"][0], {**latest, "committed_at": self.now.isoformat(timespec="microseconds")})
        self.send("e", "问候 e")
        self.store = Store(self.folder)
        rest = self.store.history(before=page["next_before"], limit=2)
        self.assertEqual([row["request_id"] for row in rest["turns"]], ["b", "a"])
        self.assertIsNone(rest["next_before"])
        for bad in (0, -1, 101, True, "2"):
            with self.assertRaises(ValueError):
                self.store.history(limit=bad)
        for bad in (0, -1, 2**63, True, "2"):
            with self.assertRaises(ValueError):
                self.store.history(before=bad)

    def test_history_write_and_publication_roll_back_together_and_retry_once(self):
        self.send("one", "你好")
        with self.store._transaction(write=True) as connection:
            connection.execute("""CREATE TRIGGER fail_history BEFORE INSERT ON conversation_history
                                  BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
        with self.assertRaisesRegex(ModelError, "提交失败"):
            self.send("two", "再见")
        self.assertEqual([row["request_id"] for row in self.store.history()["turns"]], ["one"])
        self.assertEqual(self.store.latest()["request_id"], "one")
        self.assertIsNone(self.store.turn_basis("two"))
        self.assertEqual(self.store.pending()["request_id"], "two")
        with self.store._transaction(write=True) as connection:
            connection.execute("DROP TRIGGER fail_history")
        self.assertEqual(self.send("two", "再见"), self.send("two", "再见"))
        self.assertEqual([row["request_id"] for row in self.store.history()["turns"]], ["two", "one"])

    def test_v6_only_backfills_the_committed_raw_slot_and_can_resume_pending(self):
        self.send("rolled", "已滚出窗口")
        latest = self.send("retained", "只余这一轮")
        with patch.object(self.model, "correct_selected", side_effect=TimeoutError):
            with self.assertRaises(ModelError):
                self.send("pending", "稍后发布")
        with self.store._transaction(write=True) as connection:
            connection.execute("DROP TABLE conversation_history")
            connection.execute("PRAGMA user_version=6")
        self.store = Store(self.folder)
        self.assertEqual(self.store.history()["turns"], [{**latest, "committed_at": self.now.isoformat(timespec="microseconds")}])
        self.send("pending", "稍后发布")
        self.assertEqual([row["request_id"] for row in Store(self.folder).history()["turns"]],
                         ["pending", "retained"])

    def test_older_archive_text_is_absent_from_model_inputs_and_maintenance(self):
        marker = "orchid-snowflake"
        self.send("first", marker)
        compact = {"subject": "用户", "event": "打招呼", "outcome": "已回应",
                   "important": False, "notes": [], "events": []}
        with patch.object(self.model, "summarize", return_value=compact):
            self.send("next", "你好")
            with (patch.object(self.model, "judge", wraps=self.model.judge) as judge,
                  patch.object(self.model, "draft_selected", wraps=self.model.draft_selected) as draft,
                  patch.object(self.model, "correct_selected", wraps=self.model.correct_selected) as correct):
                self.send("third", "又见面了")
        for operation in (judge, draft, correct):
            operation.assert_called_once()
            self.assertNotIn(marker, repr(operation.call_args))
        self.assertEqual(self.store.history()["turns"][-1]["message"], marker)
        with self.assertRaises(sqlite3.DatabaseError):
            self.store.run_maintenance("probe", "once", lambda: self.now,
                                       lambda execute: execute("SELECT message FROM conversation_history"))

    def test_forget_erases_affected_raw_turns_and_preserves_earlier_turn(self):
        before = self.send("unrelated", "你好")
        self.send("source", "我报名了周日上釉课，编号 007。")
        event, = self.store.turn_basis("source")["written_events"]
        self.send("read", "周日上釉课的编号是什么？")
        preview = self.store.forget_event(event)
        self.assertEqual(set(preview["turns"]), {"source", "read"})
        self.store.forget_event(event, confirmation=preview["confirmation"])
        self.assertEqual(self.store.history()["turns"], [{**before, "committed_at": self.now.isoformat(timespec="microseconds")}])
        self.assertIsNone(self.store.latest())

    def test_forget_protects_unrelated_exact_value_only_present_in_older_raw_turn(self):
        self.send("course", "我报名了周日上釉课，编号 007。")
        event, = self.store.turn_basis("course")["written_events"]
        self.send("door", "我家门锁的编号是 889944。")
        compact = {"subject": "用户", "event": "谈到门锁", "outcome": "未知",
                   "important": False, "notes": [], "events": []}
        with patch.object(self.model, "summarize", return_value=compact):
            self.send("greet", "你好")
        self.assertNotIn("889944", repr(self.store.records("notes")))
        before = self.store.history()
        with self.assertRaisesRegex(ValueError, "其他精确值"):
            self.store.forget_event(event)
        self.assertEqual(self.store.history(), before)
