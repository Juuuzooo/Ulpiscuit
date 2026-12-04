"""Exercise short-term preparation through the same service used by the browser."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from moss.errors import ModelError
from moss.models import OfflineModel
from moss.service import Conversation
from moss.storage import Store


class TraceModel(OfflineModel):
    def __init__(self):
        self.contexts = []
        self.summarized = []
        self.batches = []
        self.fail_once = set()
        self.anchor = "你想先查看陶艺体验课的周末安排。"

    def attempt(self, step):
        if step in self.fail_once:
            self.fail_once.remove(step)
            raise ModelError(f"虚构故障 {step}")

    def summarize(self, latest):
        self.summarized.append(latest["request_id"])
        self.attempt("summarize")
        return super().summarize(latest)

    def handoff(self, summaries):
        self.batches.append([item["source_turn"] for item in summaries])
        self.attempt("handoff")
        return self.anchor

    def draft_with_memory(self, message, latest, summaries, handoff):
        self.contexts.append((message, latest, [s["source_turn"] for s in summaries], handoff))
        return "演示草稿"

    def correct(self, message, draft):
        self.attempt("correct")
        return "已校正的回复。"


class HandoffTests(unittest.TestCase):
    start = datetime(2026, 12, 3, 10, tzinfo=timezone.utc)
    first_text = "虚构陶艺课编号 007，链接 https://example.org/class?id=007&slot=B 。先别替我报名。"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now = self.start
        self.model = TraceModel()

    def clock(self):
        return self.now

    def open(self, folder):
        return Conversation(Store(folder), self.model, self.clock)

    def test_before_exactly_and_after_thirteen_hours_from_commit(self):
        cases = [(timedelta(hours=12, minutes=59), False), (timedelta(hours=13), False),
                 (timedelta(hours=13, microseconds=1), True)]
        for index, (gap, crosses) in enumerate(cases):
            with self.subTest(gap=gap):
                self.now = self.start
                host = self.open(self.root / str(index))
                self.model.fail_once.add("correct")
                with self.assertRaises(ModelError):
                    host.send("one", self.first_text)
                self.now += timedelta(minutes=11)
                host.send("one", self.first_text)
                self.now += gap
                # Idle time alone leaves the short window untouched.
                self.assertEqual(host.store.handoffs(), [])
                self.assertEqual(host.store.records("notes"), [])
                host.send("two", "新问题")
                _, previous, older, anchor = self.model.contexts[-1]
                self.assertEqual(older, [])
                self.assertEqual(bool(host.store.handoffs()), crosses)
                if crosses:
                    self.assertIsNone(previous)
                    self.assertEqual(anchor, self.model.anchor)
                else:
                    self.assertEqual(previous["message"], self.first_text)
                    self.assertIsNone(anchor)

    def test_ordinary_retry_after_clock_crosses_boundary_uses_original_arrival(self):
        folder = self.root / "retry"
        host = self.open(folder)
        host.send("one", self.first_text)
        self.now += timedelta(hours=13)
        self.model.fail_once.add("summarize")
        with self.assertRaises(ModelError):
            host.send("two", "先看看周末")
        self.now += timedelta(days=2)
        host = self.open(folder)
        host.send("two", "先看看周末")
        self.assertEqual(host.store.handoffs(), [])
        self.assertEqual(self.model.contexts[-1][1]["request_id"], "one")

    def test_correction_preserves_other_prose_and_the_new_number(self):
        def summarize(latest):
            result = OfflineModel().summarize(latest)
            result["summary"] = latest["message"]
            return result

        self.model.summarize = summarize
        host = self.open(self.root / "更正")
        host.send("old", "我报名了周日的上釉课，编号 7。打算 17 天后再决定。")
        host.send("fix", "周日上釉课的编号 7 更正为 17。我先问问朋友。")
        host.send("next", "知道了。")
        summaries = {record["source_turn"]: json.loads(record["content"])["summary"]
                     for record in host.store.records("short_term")}
        self.assertNotIn("编号 7", summaries["old"])
        self.assertIn("17 天后再决定", summaries["old"])
        self.assertNotIn("编号 7", summaries["fix"])
        self.assertIn("更正为 17。我先问问朋友。", summaries["fix"])

    def test_staged_batch_and_exact_notes_survive_failures_and_exclude_new_input(self):
        folder = self.root / "陶艺人格"
        host = self.open(folder)
        host.send("one", self.first_text)
        self.now += timedelta(minutes=5)
        host.send("two", "先看看周末安排")
        self.now += timedelta(minutes=5)
        host.send("three", "等确定时间再决定")
        self.assertEqual(self.model.contexts[-1][1]["request_id"], "two")
        self.assertEqual(self.model.contexts[-1][2], ["one"])
        notes = [r for r in host.store.records("notes") if r["source_turn"] == "one"]
        exact = {r["content"]: r["record_id"] for r in notes if r["origin"] == "user_statement"}
        expected = {"007", "https://example.org/class?id=007&slot=B"}
        self.assertTrue(expected.issubset(exact), exact)
        first = next(r for r in host.store.records("short_term") if r["source_turn"] == "one")
        linked = {n["record_id"] for n in first["notes"]}
        self.assertTrue({exact[value] for value in expected}.issubset(linked))
        fields = json.loads(first["content"])
        self.assertEqual(set(fields), {"summary", "events"})
        self.assertIn("先别替我报名", fields["summary"])

        self.now += timedelta(hours=13, seconds=1)
        self.model.fail_once.update(("handoff", "correct"))
        new_message = "我们昨天聊到哪了？"
        with self.assertRaises(ModelError):
            host.send("four", new_message)
        self.assertEqual(host.store.handoffs(), [])
        self.assertEqual(host.store.latest()["request_id"], "three")
        host = self.open(folder)
        with self.assertRaises(ModelError):
            host.send("four", new_message)
        self.assertEqual(host.store.latest()["request_id"], "three")
        self.assertEqual(self.model.contexts[-1], (new_message, None, [], self.model.anchor))
        self.now += timedelta(days=1)
        host = self.open(folder)
        published = host.send("four", new_message)
        self.assertEqual(host.send("four", new_message), published)
        self.assertEqual(self.model.summarized, ["one", "two", "three"])
        self.assertEqual(self.model.batches, [["one", "two", "three"]] * 2)
        batches = host.store.handoffs()
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0]["source_turns"], ["one", "two", "three"])
        self.assertEqual(batches[0]["status"], "classified")
        self.assertTrue(host.store.events())
        self.assertEqual([r["record_id"] for r in host.store.records("notes")
                          if r["source_turn"] == "one"], [r["record_id"] for r in notes])

        host.send("five", "现在继续")
        _, latest, summaries, anchor = self.model.contexts[-1]
        self.assertEqual((latest["request_id"], summaries, anchor), ("four", [], self.model.anchor))
        self.now += timedelta(hours=14)
        host.send("six", "新的时段")
        self.assertEqual(host.store.handoffs()[-1]["source_turns"], ["four", "five"])
