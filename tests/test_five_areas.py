"""Hand-off acceptance replays via the same Conversation.send used by the page."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from moss.errors import ModelError
from moss.models import OfflineModel
from moss.service import Conversation
from moss.storage import Store


URL = "https://example.org/class?id=007&slot=B"
COURSE = "我报名了周日上釉课，编号 007，网址 " + URL + "。"
ASK = "上次那门课的链接呢？"
FEEDBACK = "你刚才一给建议，我就说不下去了。我其实还没讲完。"
CONTINUE = "那天还有一件事我没说"
HELP = "我讲完了，陪我练一道复试题吧"


class Recorder(OfflineModel):
    def __init__(self):
        self.calls = []
        self.fail_once = set()

    def judge(self, message, latest, summaries, handoff, index):
        self.calls.append(("judge", message, latest, summaries, handoff, index))
        return super().judge(message, latest, summaries, handoff, index)

    def draft_selected(self, message, latest, summaries, handoff, material):
        self.calls.append(("draft", message, material))
        if "draft" in self.fail_once:
            self.fail_once.remove("draft")
            raise TimeoutError
        if message == CONTINUE:
            return "我们先梳理一下哪道题出了问题。"
        if message == HELP:
            return "你接着说，我先听。"
        return super().draft_selected(message, latest, summaries, handoff, material)

    def correct_selected(self, message, draft, material):
        self.calls.append(("correct", message, draft, material))
        if "correct" in self.fail_once:
            self.fail_once.remove("correct")
            raise TimeoutError
        return super().correct_selected(message, draft, material)


class FiveAreaReplays(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.now = datetime(2026, 12, 3, tzinfo=timezone.utc)
        self.model = Recorder()

    def open(self, name="示例"):
        return Conversation(Store(self.root / name), self.model, lambda: self.now)

    def test_course_disambiguation_recall_and_provenance(self):
        host = self.open()
        host.send("sat", "我报名了周六拉坯课，网址 https://example.org/sat。")
        host.send("sun", COURSE)
        self.now += timedelta(hours=13, seconds=1)
        host.send("hello", "好久不见")
        judge, draft, correct = self.model.calls[-3:]
        self.assertIsNone(judge[2])
        self.assertEqual(judge[3], [])
        self.assertNotIn(URL, repr((judge, draft, correct)))
        before = host.store.events()
        self.assertEqual(len(before), 2)
        reply = host.send("ask", ASK)["reply"]
        self.assertIn("周六", reply)
        self.assertIn("周日", reply)
        self.assertNotIn(URL, reply)
        basis = host.store.turn_basis("ask")
        self.assertEqual((basis["reference"]["status"], basis["events"]), ("ambiguous", []))
        self.assertEqual(before, host.store.events())
        host = self.open()
        self.assertIn(URL, host.send("pick", "周日上釉那门")["reply"])
        chosen, = host.store.turn_basis("pick")["events"]
        note, = chosen["notes"]
        self.assertEqual((note["field"], note["version"], note["source_turn"]), ("url", 1, "sun"))
        self.assertEqual(self.model.calls[-1][-1]["events"][0]["notes"][0]["value"], URL)
        self.assertTrue(any(r["action"] == "recalled" and r["source_turn"] == "pick" for r in host.store.midterm()))
        empty = self.open("空")
        self.assertNotIn(URL, empty.send("ask", ASK)["reply"])
        self.assertEqual(empty.store.turn_basis("ask")["reference"]["status"], "none")

    def test_feedback_branches_at_the_next_turn_and_proposal_needs_independent_evidence(self):
        for name, next_message in (("倾听", CONTINUE), ("陪练", HELP)):
            host = self.open(name)
            path = host.store.path.parent / "PERSONA.md"
            path.write_text("# 苔青\n\n我关心一个人，就愿意替他想办法。", encoding="utf-8")
            host.send("interview", "我复试落选了。")
            host.send("feedback", FEEDBACK)
            result = self.open(name).send("next", next_message)
            _, _, draft, material = self.model.calls[-1]
            traced = [r for r in material["rules"] if r["source_turn"] == "feedback"]
            self.assertEqual(len(traced), 1)
            self.assertEqual(traced[0]["quote"], FEEDBACK)
            self.assertEqual(traced[0]["assistant_turn"], "interview")
            self.assertNotEqual(draft, result["reply"])
            if next_message == HELP:
                self.assertIn("复试题", result["reply"])
                self.assertEqual(traced[0]["counterevidence"], HELP)
            else:
                self.assertIn("接着说", result["reply"])
            self.assertEqual(host.store.proposals(), [])
            if name == "倾听":
                host.send("farewell", "和室友分别时，你刚才等我说完，我才想明白自己舍不得什么。")
                host.send("decision", "做决定时，你列出的选项帮到了我。")
                proposal, = self.open(name).store.proposals()
                self.assertEqual({r["source_turn"] for r in proposal["support"]}, {"feedback", "farewell"})
                self.assertEqual([r["source_turn"] for r in proposal["limits"]], ["decision"])
                self.assertIn(proposal["old_clause"], path.read_text(encoding="utf-8"))
                self.assertEqual(proposal["status"], "proposed")

    def test_attribution_and_repeat_count(self):
        host = self.open()
        host.send("line", "这是角色台词：因为一封信，我换了城市。")
        self.now += timedelta(days=1)
        host.send("first", "因为一封信，我换了城市。")
        self.assertEqual(host.store.events(), [])
        self.assertEqual(host.store.records("behavior"), [])
        host.send("again", "因为一封信，我换了城市。")
        self.now += timedelta(days=1)
        host.send("greet", "你好")
        event, = host.store.events()
        self.assertEqual((event["tier"], event["user_turns"]), ("retained", ["first", "again"]))

    def test_default_preview_feedback_changes_same_next_message(self):
        replies = []
        for name, comment in (("有反馈", FEEDBACK), ("对照", "那是昨天的复试。")):
            host = Conversation(Store(self.root / name), OfflineModel(), lambda: self.now)
            host.send("interview", "我复试落选了。")
            host.send("comment", comment)
            replies.append(host.send("next", CONTINUE)["reply"])
        self.assertIn("接着说", replies[0])
        self.assertNotIn("分析", replies[0])
        self.assertIn("一起分析", replies[1])

    def test_restart_preserves_judgment_and_commits_one_rule(self):
        host = self.open()
        first = host.send("first", "我复试落选了。")
        self.model.fail_once.update(("draft", "correct"))
        for checkpoint in ("draft", "correct"):
            with self.subTest(checkpoint=checkpoint), self.assertRaises(ModelError):
                self.open().send("feedback", FEEDBACK)
            self.assertEqual(host.store.latest(), first)
            self.assertFalse(host.store.records("behavior"))
        reply = self.open().send("feedback", FEEDBACK)
        self.assertEqual(host.send("feedback", FEEDBACK), reply)
        self.assertEqual([c[0] for c in self.model.calls if c[1] == FEEDBACK],
                         ["judge", "draft", "draft", "correct", "correct"])
        self.assertEqual(len(host.store.records("behavior")), 1)

    def test_correction_erase_and_pending_retry_are_isolated(self):
        host = self.open()
        other = self.open("另一工作区")
        for workspace in (host, other):
            workspace.send("source", COURSE)
            workspace.send("first-read", "周日上釉课的编号是什么？")
        selected, = host.store.turn_basis("first-read")["events"]
        host.send("fix", "周日上釉课的编号从 007 更正为 008。")
        result = self.open().send("check", "周日上釉课的编号是什么？")
        self.assertIn("008", result["reply"])
        self.assertNotIn("007", result["reply"])
        ref, = host.store.turn_basis("check")["events"][0]["notes"]
        self.assertEqual((ref["source_turn"], ref["version"]), ("fix", 2))
        self.now += timedelta(days=1)
        self.model.fail_once.add("correct")
        with self.assertRaises(ModelError):
            host.send("interrupted", ASK)
        event_id = selected["record_id"]
        scope = host.store.forget_event(event_id)
        self.assertIn("source", scope["turns"])
        with self.assertRaises(ValueError):
            host.store.forget_event(event_id, confirmation="错误确认码")
        self.assertEqual(host.store.forget_event(event_id, confirmation=scope["confirmation"])["pending_action"], "rejudge")
        self.assertNotIn(URL, self.open().send("interrupted", ASK)["reply"])
        with closing(sqlite3.connect(host.store.path)) as connection:
            dump = "\n".join(connection.iterdump())
            self.assertNotIn(URL, dump)
            self.assertNotIn("周日上釉课", dump)
            self.assertNotIn("008", json.dumps(host.store.records("notes"), ensure_ascii=False))
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertIn("007", other.send("check", "周日上釉课的编号是什么？")["reply"])

    def test_changed_dependency_discards_saved_draft_and_rejudges(self):
        host = self.open()
        host.send("source", COURSE)
        host.send("greet", "早上好")
        self.model.fail_once.add("correct")
        query = "周日上釉课的编号是什么？"
        with self.assertRaises(ModelError):
            host.send("read", query)
        note, = self.model.calls[-1][-1]["events"][0]["notes"]
        def edit(execute):
            execute("UPDATE memory_versions SET content=? WHERE record_id=? AND version=?", ("008", note["record_id"], 1))
        host.store.run_maintenance("fixture", "change", lambda: self.now, edit)
        reply = self.open().send("read", query)["reply"]
        self.assertIn("008", reply)
        self.assertNotIn("007", reply)
        self.assertEqual([c[0] for c in self.model.calls if c[1] == query],
                         ["judge", "draft", "correct", "judge", "draft", "correct"])

    def test_storage_fault_after_rule_creation_rolls_back_the_whole_publication(self):
        host = self.open()
        previous = host.send("source", "我复试落选了。")
        with closing(sqlite3.connect(host.store.path)) as conn:
            conn.execute("""CREATE TRIGGER fixture_reject_basis BEFORE INSERT ON turn_basis
                            BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
        with self.assertRaisesRegex(ModelError, "提交失败"):
            host.send("feedback", FEEDBACK)
        self.assertEqual(host.store.latest(), previous)
        self.assertEqual(host.store.records("behavior"), [])
        self.assertIsNone(host.store.turn_basis("feedback"))
        self.assertEqual(host.store.operations()[-1]["reason"], "publish_failed")
        with closing(sqlite3.connect(host.store.path)) as conn:
            conn.execute("DROP TRIGGER fixture_reject_basis")
        self.open().send("feedback", FEEDBACK)
        self.assertEqual(len(host.store.records("behavior")), 1)

    def test_unrelated_write_keeps_saved_draft(self):
        host = self.open()
        host.send("source", COURSE)
        self.model.fail_once.add("correct")
        query = "周日上釉课的编号是什么？"
        with self.assertRaises(ModelError):
            host.send("lookup", query)
        host.store.add_record("notes", "另一份未关联的资料", "owner_setting")
        self.assertIn("007", self.open().send("lookup", query)["reply"])
        self.assertEqual([c[0] for c in self.model.calls if c[1] == query],
                         ["judge", "draft", "correct", "correct"])
