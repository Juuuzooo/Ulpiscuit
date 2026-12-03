"""A4/A5 replays using explicit example policy values and fictional courses."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from moss import maintenance
from moss.models import OfflineModel
from moss.service import Conversation
from moss.storage import Store


class MaintenanceCycleTests(unittest.TestCase):
    start = datetime(2026, 1, 31, tzinfo=timezone.utc)
    profile = {"profile": "calendar-codepoints-v1"}

    def host(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return Conversation(Store(Path(folder.name)), OfflineModel(), lambda: self.now)

    def prepare_decay(self, names):
        self.now = self.start
        host = self.host()
        for i, name in enumerate(names):
            host.send(f"course{i}", f"我报名了{name}陶艺课，编号 {i:03}。")
            self.now += timedelta(minutes=2)
        self.now += timedelta(hours=14)
        host.send("archive", "晚上好")
        events = host.store.events()
        self.assertEqual(len(events), len(names))
        return host, events

    def test_quarter_anniversaries_two_periods_odd_count_and_preserved_notes(self):
        host, rows = self.prepare_decay(["青禾", "白石", "溪谷", "晴山", "海盐"])
        opts = {**self.profile, "quarterly": True}
        before = datetime(2026, 4, 29, 23, 59, tzinfo=timezone.utc)
        self.assertEqual(maintenance.run(host.store, origin=self.start, as_of=before, policy=opts), [])
        end = datetime(2026, 7, 31, tzinfo=timezone.utc)
        one, two = maintenance.run(host.store, origin=self.start, as_of=end, policy=opts)
        self.assertTrue(one["as_of"].startswith("2026-04-30"))
        self.assertTrue(two["as_of"].startswith("2026-07-31"))
        for cycle in (one, two):
            self.assertEqual([r["event_id"] for r in cycle["changes"]], [r["record_id"] for r in rows[:3]])
            for r in cycle["changes"]:
                self.assertEqual(r["after_length"], (r["before_length"] + 1) // 2)
        self.assertEqual([r["after_version"] for r in one["changes"]], [r["before_version"] for r in two["changes"]])
        self.assertEqual(maintenance.run(host.store, origin=self.start, as_of=end, policy=opts), [])
        active = host.store.events()
        self.assertEqual(active[-2:], rows[-2:])
        self.assertEqual(host.store.event_notes(rows[0]["record_id"])[0]["content"], "000")
        self.now = end
        self.assertIn("000", host.send("query", "青禾陶艺课的编号是什么？")["reply"])
        recalled = [x for x in host.store.midterm() if x["action"] == "recalled"]
        self.assertEqual([(x["event_id"], x["summary"]) for x in recalled],
                         [(active[0]["record_id"], active[0]["summary"])])

    def test_capacity_at_exact_limit_hides_oldest_and_keeps_survivor_notes(self):
        names = ["青禾", "白石", "溪谷", "晴山", "海盐", "秋叶", "云松", "藤枝", "谷雨", "海蓝"]
        host, rows = self.prepare_decay(names)
        report, = maintenance.run(host.store, origin=self.start, as_of=self.now,
                                  policy={**self.profile, "capacity_records": 10})
        self.assertEqual([r["event_id"] for r in report["changes"]], [rows[0]["record_id"]])
        self.assertEqual([r["record_id"] for r in host.store.events()], [r["record_id"] for r in rows[1:]])
        with self.assertRaisesRegex(ValueError, "移出衰减区"):
            host.store.event_notes(rows[0]["record_id"])
        self.assertIn("009", host.send("still_present", "海蓝陶艺课的编号是什么？")["reply"])

    def test_failed_compressor_rolls_back_and_the_same_cycle_can_retry(self):
        host, events = self.prepare_decay(["云松", "溪谷", "藤枝"])
        due = datetime(2026, 4, 30, tzinfo=timezone.utc)
        opts = {**self.profile, "quarterly": True}
        calls = []
        def broken(text, target):
            calls.append(text)
            return text[:target] if len(calls) == 1 else ""
        with self.assertRaises(ValueError):
            maintenance.run(host.store, origin=self.start, as_of=due, policy=opts, summarize=broken)
        self.assertEqual(host.store.events(), events)
        maintenance.run(host.store, origin=self.start, as_of=due, policy=opts)
        self.assertEqual([r["status"] for r in host.store.maintenance_operations()], ["failed", "ok"])

    def test_weekly_candidates_promote_only_on_new_user_evidence_or_lapse(self):
        for sustained in (False, True):
            with self.subTest(sustained=sustained):
                self.now = self.start
                host = self.host()
                for i in range(2):
                    host.send(f"mention{i}", "我报名了青禾陶艺课，编号 007。")
                    self.now += timedelta(days=1)
                host.send("archive", "早安")
                event, = host.store.events()
                event_id = event["record_id"]
                self.assertEqual(event["tier"], "retained")
                action = "上课前先问我有没有带围裙。"
                opts = {**self.profile, "weekly": {
                    "window_days": 21, "candidate_turns": 2, "promote_turns": 3, "promote_days": 3,
                    "lapse_days": 10, "rules": {event_id: {"scope": "带围裙", "action": action}}}}
                self.now = self.start + timedelta(days=7)
                initial, = maintenance.run(host.store, origin=self.start, as_of=self.now, policy=opts)
                self.assertEqual(initial["changes"][0]["state"], "candidate")
                self.now += timedelta(days=2)
                if sustained:
                    host.send("mention2", "我报名了青禾陶艺课。")
                else:
                    for i in range(4):
                        host.send(f"read{i}", "青禾陶艺课的编号是什么？")
                self.now = self.start + timedelta(days=14)
                outcome, = maintenance.run(host.store, origin=self.start, as_of=self.now, policy=opts)
                item, = outcome["changes"]
                self.assertEqual(item["state"], "promoted" if sustained else "retained")
                self.assertEqual(len(item["source_turns"]), 3 if sustained else 2)
                response = host.send("followup", "今天出门前要带围裙")["reply"]
                self.assertEqual(action in response, sustained)
                if not sustained:
                    self.now += timedelta(days=7)
                    extra, = maintenance.run(host.store, origin=self.start, as_of=self.now, policy=opts)
                    self.assertEqual(extra["changes"][0]["state"], "retained")


if __name__ == "__main__":
    unittest.main()
