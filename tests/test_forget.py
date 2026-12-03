"""Deletion replays for pending inputs and for maintained copies of a memory."""

import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from moss import maintenance
from moss.errors import ConflictError, ModelError
from moss.models import OfflineModel
from moss.service import Conversation
from moss.storage import Store


URL = "https://example.org/secret-ticket"
COURSE = "我报名了周日上釉课，编号 007，网址 " + URL + "。"


class ForgetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.origin = self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def host(self, name, model=None):
        return Conversation(Store(self.root / name), model or OfflineModel(), lambda: self.now)

    def assert_absent(self, store, *strings):
        with closing(sqlite3.connect(store.path)) as conn:
            dump = "\n".join(conn.iterdump())
            for value in strings:
                self.assertNotIn(value, dump)
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_erase_during_unfinished_previous_summary_cancels_pending_copy_of_unbound_note(self):
        class Interrupted(OfflineModel):
            def summarize(self, latest):
                raise ModelError("模拟上一轮总结超时")
        host = self.host("本区", Interrupted())
        host.send("source", COURSE)
        identifier, = host.store.turn_basis("source")["written_events"]
        message = "刚才那个网址就是 " + URL
        with self.assertRaises(ModelError):
            host.send("unfinished", message)
        self.assertEqual(host.store.records("notes"), [])
        preview = host.store.forget_event(identifier)
        self.assertEqual(preview["pending_action"], "cancel")
        host.store.forget_event(identifier, confirmation=preview["confirmation"])
        reopened = self.host("本区")
        with self.assertRaises(ConflictError):
            reopened.send("unfinished", message)
        reopened.send("after", "你好")
        self.assert_absent(reopened.store, URL, "周日上釉课")

    def test_independent_user_note_blocks_deletion_before_and_after_its_summary(self):
        for summarized in (False, True):
            with self.subTest(summarized=summarized):
                host = self.host(str(summarized))
                host.send("course", COURSE)
                identifier, = host.store.turn_basis("course")["written_events"]
                self.now += timedelta(days=10)
                host.send("door", "我家门锁的编号是 889944，记一下。")
                if summarized:
                    host.send("greet", "早上好")
                before = (host.store.latest(), host.store.records("notes"))
                with self.assertRaisesRegex(ValueError, "其他精确值|用户原始笔记"):
                    host.store.forget_event(identifier)
                self.assertEqual((host.store.latest(), host.store.records("notes")), before)
                self.assertIn("889944", str(before))

    def test_unjudged_related_declaration_is_protected_and_unrelated_course_can_retry(self):
        class Interrupted(OfflineModel):
            def summarize(self, latest):
                raise ModelError("上一轮未总结")
        for related, message in ((True, "我已经报名了上釉课。"), (False, "我报名了青禾摄影课。")):
            with self.subTest(related=related):
                host = self.host(str(related), Interrupted())
                host.send("source", COURSE)
                identifier, = host.store.turn_basis("source")["written_events"]
                with self.assertRaises(ModelError):
                    host.send("pending", message)
                if related:
                    with self.assertRaisesRegex(ValueError, "事项名称相近"):
                        host.store.forget_event(identifier)
                else:
                    scope = host.store.forget_event(identifier)
                    self.assertEqual(scope["pending_action"], "rejudge")
                    host.store.forget_event(identifier, confirmation=scope["confirmation"])
                    reopened = self.host(str(related))
                    reopened.send("pending", message)
                    self.assertTrue(reopened.store.turn_basis("pending")["written_events"])
                    self.assert_absent(reopened.store, URL, "周日上釉课", identifier)

    def test_matching_digits_do_not_make_an_independent_note_course_evidence(self):
        host = self.host("独立来源")
        host.send("course", COURSE)
        identifier, = host.store.turn_basis("course")["written_events"]
        host.send("door", "我的门锁编号也是 007。")
        host.send("greet", "你好")
        with self.assertRaisesRegex(ValueError, "用户原始笔记"):
            host.store.forget_event(identifier)
        self.assertIn("door", [r["source_turn"] for r in host.store.records("notes") if r["content"] == "007"])

    def test_promoted_habit_and_reviews_erased_and_cloned_workspace_requires_own_consent(self):
        host = self.host("本区")
        host.send("source", COURSE)
        identifier, = host.store.turn_basis("source")["written_events"]
        self.now += timedelta(days=1)
        host.send("again", "我报名了周日上釉课。")
        self.now += timedelta(days=1)
        host.send("batch", "吃饭啦")
        self.now = self.origin + timedelta(days=7)
        policy = {"profile": "calendar-codepoints-v1", "weekly": {
            "window_days": 30, "candidate_turns": 2, "promote_turns": 3,
            "promote_days": 3, "lapse_days": 14,
            "rules": {identifier: {"scope": "围裙", "action": "检查虚构专用围裙。"}}}}
        maintenance.run(host.store, origin=self.origin, as_of=self.now, policy=policy)
        self.now += timedelta(days=1)
        host.send("later", "我报名了周日上釉课。")
        self.now = self.origin + timedelta(days=14)
        report, = maintenance.run(host.store, origin=self.origin, as_of=self.now, policy=policy)
        self.assertEqual(report["changes"][0]["state"], "promoted")
        clone_folder = self.root / "同源副本"
        clone_folder.mkdir()
        shutil.copyfile(host.store.path, clone_folder / "moss.sqlite3")
        other = self.host("同源副本")
        preview = host.store.forget_event(identifier)
        with self.assertRaisesRegex(ValueError, "确认码"):
            other.store.forget_event(identifier, confirmation=preview["confirmation"])
        host.store.forget_event(identifier, confirmation=preview["confirmation"])
        self.now += timedelta(days=7)
        self.assertEqual(maintenance.run(host.store, origin=self.origin, as_of=self.now,
                                        policy=policy)[0]["changes"], [])
        self.assert_absent(host.store, URL, "周日上釉课", "检查虚构专用围裙", identifier)
        self.assertIn(URL, other.send("check", "周日上釉课的链接呢？")["reply"])


if __name__ == "__main__":
    unittest.main()
