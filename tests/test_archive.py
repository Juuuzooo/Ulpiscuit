"""A3 acceptance with fictional events and an observable, deterministic matcher."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from moss.errors import ModelError
from moss.models import OfflineModel
from moss.service import Conversation
from moss.storage import Store


COURSE = "青禾周六陶艺课"
OTHER = "白石周日陶艺课"
LINK = "https://example.org/class?id=007&slot=B"
FIRST = f"我在考虑{COURSE}，编号 007，网址 {LINK}。这个网址很重要。"
AGAIN = f"我又看了{COURSE}的时间。"
LIFE = "转行成功后我换了城市。"


class EvidenceModel(OfflineModel):
    # Exercise the v5 adapter contract, including interruption inside the old
    # batch matcher. Judged turns have a stable event ID before archival.
    judge = None

    def __init__(self):
        self.fail_on_match = set()

    def summarize(self, latest):
        text = latest["message"]
        events = []
        notes = []
        if text in (FIRST, AGAIN):
            values = ["007", LINK] if text == FIRST else []
            notes = [{"value": value, "source": "user"} for value in values]
            point = "正在考虑青禾周六陶艺课。" if text == FIRST else "再次查看青禾周六陶艺课的时间。"
            events = [{"title": COURSE, "summary": point, "quote": text, "notes": values, "major": None}]
            if text == FIRST:
                # Two extracted mentions of the same event within one user turn.
                events.append(dict(events[0]))
        elif text in (OTHER, LIFE):
            major = {"impact": "换了城市", "cause": "未知", "result": "换了城市"} if text == LIFE else None
            events = [{"title": text, "quote": text, "notes": [], "major": major}]
        return {"subject": "用户", "event": events[0]["title"] if events else "寒暄",
                "outcome": "未知", "important": text == FIRST, "notes": notes, "events": events}

    def match_event(self, event, candidates):
        if event["title"] in self.fail_on_match:
            self.fail_on_match.remove(event["title"])
            raise ModelError("虚构分类故障")
        return next((c["record_id"] for c in candidates if c["title"] == event["title"]), None)

    def correct(self, message, draft):
        # An assistant repeatedly names the course without any additional user evidence.
        return "助手复述：" + COURSE


class ArchiveTests(unittest.TestCase):
    def test_two_user_turns_promote_across_batches_and_failed_archive_is_atomic(self):
        now = datetime(2026, 12, 3, tzinfo=timezone.utc)
        model = EvidenceModel()
        with tempfile.TemporaryDirectory() as folder:
            def reopen():
                return Conversation(Store(folder), model, lambda: now)

            host = reopen()
            host.send("first", FIRST)
            host.send("greeting", "你好")
            now += timedelta(hours=14)
            host.send("again", AGAIN)
            event, = host.store.events()
            self.assertEqual((event["title"], event["tier"], event["user_turns"]),
                             (COURSE, "decay", ["first"]))
            self.assertEqual(host.store.records("behavior"), [])
            original_id = event["record_id"]

            host.send("life", LIFE)
            host.send("other-course", OTHER)
            now += timedelta(hours=14)
            model.fail_on_match.add(OTHER)
            with self.assertRaises(ModelError):
                host.send("after", "我们聊到哪了？")
            self.assertEqual(host.store.latest()["request_id"], "other-course")
            self.assertEqual(host.store.records("behavior"), [])
            self.assertEqual(host.store.events(), [event])
            self.assertNotIn("after", [batch["request_id"] for batch in host.store.handoffs()
                                       if batch["status"] == "classified"])

            host = reopen()
            result = host.send("after", "我们聊到哪了？")
            self.assertEqual(host.send("after", "我们聊到哪了？"), result)
            events = {e["title"]: e for e in host.store.events()}
            retained = events[COURSE]
            self.assertEqual((retained["record_id"], retained["tier"], retained["user_turns"]),
                             (original_id, "retained", ["first", "again"]))
            self.assertIn("再次查看", retained["summary"])
            self.assertNotIn(LINK, retained["summary"])
            self.assertEqual((events[OTHER]["tier"], events[OTHER]["user_turns"]), ("decay", ["other-course"]))
            self.assertEqual(len(events), 3)
            notes = {(n["record_id"], n["version"]): n["content"] for n in host.store.records("notes")}
            self.assertEqual({notes[(n["record_id"], n["version"])] for n in retained["notes"]},
                             {"007", LINK})
            indexed = host.store.event_notes(original_id)
            self.assertEqual({n["content"] for n in indexed}, {"007", LINK})
            self.assertTrue(all(n["source_turn"] == "first" for n in indexed))
            major, = host.store.records("behavior")
            details = json.loads(major["content"])
            self.assertEqual((major["source_turn"], details["event_id"], details["cause"], details["impact"]),
                             ("life", events[LIFE]["record_id"], "未知", "换了城市"))
            self.assertEqual([b["status"] for b in host.store.handoffs()], ["classified", "classified"])
