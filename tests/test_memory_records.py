"""Decision-to-record replays using only local, fictional conversations."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from moss import long_term, maintenance, memory_records, short_term, storage
from moss.models import OfflineModel
from moss.service import Conversation
from moss.storage import Store


@contextmanager
def v5_database(folder):
    folder.mkdir()
    with closing(sqlite3.connect(folder / "moss.sqlite3")) as db:
        for ddl in (*storage._SCHEMA, *storage._MAINTENANCE_SCHEMA, *short_term.SCHEMA, *long_term.SCHEMA):
            db.execute(ddl)
        db.execute(f"PRAGMA application_id = {storage._APP_ID}")
        db.execute("PRAGMA user_version = 5")
        db.executemany("INSERT INTO areas VALUES (?)", [(a,) for a in storage.AREAS])
        yield db
        db.commit()


class RecordingModel(OfflineModel):
    def __init__(self):
        self.calls = []

    def judge(self, message, latest, summaries, handoff, index):
        self.calls.append(("judge", message, index))
        return super().judge(message, latest, summaries, handoff, index)

    def draft_selected(self, message, latest, summaries, handoff, material):
        self.calls.append(("draft", message, material))
        return super().draft_selected(message, latest, summaries, handoff, material)

    def correct_selected(self, message, draft, material):
        self.calls.append(("correct", message, material))
        return super().correct_selected(message, draft, material)


class EvidenceReplay(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.now = datetime(2026, 11, 1, tzinfo=timezone.utc)
        self.model = RecordingModel()
        self.reopen()

    def reopen(self):
        self.store = Store(self.folder)
        self.service = Conversation(self.store, self.model, lambda: self.now)

    def send(self, identifier, message):
        return self.service.send(identifier, message)["reply"]

    def read(self, query):
        with self.store._transaction() as db:
            return query(db)

    def test_disambiguation_reads_only_one_active_field_and_recalls_midterm(self):
        link = "https://example.org/class?id=007&slot=B"
        self.send("sat", "我报了周六的拉坯课。")
        self.send("sun", f"我报名了周日的上釉课，编号 007，链接 {link}。")
        self.now += timedelta(hours=14)
        self.send("hello", "你好")
        self.assertNotIn(link, json.dumps(self.model.calls[-3:], ensure_ascii=False))
        self.assertEqual(self.model.calls[-1][2]["events"], [])
        reply = self.send("ask", "上次那门课的链接呢？")
        material = self.model.calls[-1][2]
        self.assertIn("拉坯", reply)
        self.assertIn("上釉", reply)
        self.assertEqual(material["reference"]["status"], "ambiguous")
        self.assertEqual(material["events"], [])
        self.assertNotIn(link, json.dumps(self.model.calls[-3:], ensure_ascii=False))
        self.assertEqual([e["user_turns"] for e in self.store.events()], [["sat"], ["sun"]])

        self.send("pause", "稍等一下")
        self.reopen()
        reply = self.send("choose", "周日上釉那门")
        self.assertIn(link, reply)
        selected, = self.model.calls[-1][2]["events"]
        note, = selected["notes"]
        self.assertEqual((note["field"], note["value"], note["source_turn"]), ("url", link, "sun"))
        recalls = self.read(memory_records.midterm)
        self.assertEqual([(r["source_turn"], r["event_id"]) for r in recalls if r["action"] == "recalled"],
                         [("choose", selected["record_id"])])
        sunday, = [e for e in self.store.events() if e["record_id"] == selected["record_id"]]
        self.assertEqual((sunday["tier"], sunday["user_turns"]), ("retained", ["sun", "choose"]))
        self.assertIsNone(sunday["evidence"][-1]["batch_id"])
        # Only the other course remains eligible for capacity trimming.
        maintenance.run(self.store, origin=self.now, as_of=self.now,
                        policy={"profile": "calendar-codepoints-v1", "capacity_records": 1})
        self.assertEqual([e["record_id"] for e in self.store.events()], [selected["record_id"]])
        self.now += timedelta(hours=14)
        self.send("late", "你好")
        sunday, = [e for e in self.store.events() if e["record_id"] == selected["record_id"]]
        self.assertEqual((sunday["tier"], sunday["user_turns"]), ("retained", ["sun", "choose"]))
        self.assertEqual(len(sunday["evidence"]), 2)
        self.assertEqual(sunday["evidence"][-1]["batch_id"], "late")

    def test_v5_archive_with_exact_values_in_title_migrates_to_a_lightweight_index(self):
        legacy = self.folder / "v5"
        link = "https://example.org/v5/receipt?tid=007&slot=B"
        title = f"周日上釉课，老师林涛，编号 007，链接 {link}"
        with v5_database(legacy) as db:
            at = self.now.isoformat()
            db.execute("INSERT INTO turns VALUES ('old', ?, ?, 'offline:v1', '离线')", (at, at))
            db.execute("INSERT INTO memory_versions VALUES ('archive',1,'long_term',?,'model_inference','old',1)",
                       (json.dumps({"title": title, "summary": "曾提到这门课"}),))
            db.execute("INSERT INTO long_events VALUES ('archive',1,?,'decay')", (title,))
            for record_id, value in (("link", link), ("code", "007"), ("teacher", "林涛")):
                db.execute("INSERT INTO memory_versions VALUES (?,1,'notes',?,'user_statement','old',1)",
                           (record_id, value))
                db.execute("INSERT INTO memory_links VALUES ('archive',1,?,1,'note')", (record_id,))
        service = Conversation(Store(legacy), self.model, lambda: self.now)
        service.send("greet", "你好")
        index = self.model.calls[-3][2]
        self.assertEqual(len(index["events"]), 1)
        self.assertIn("上釉课", index["events"][0]["title"])
        for value in (link, "007", "林涛"):
            self.assertNotIn(value, json.dumps(index, ensure_ascii=False))
        self.assertIn(link, service.send("ask", "上次那门课的链接呢？")["reply"])

    def test_v5_open_window_and_unsummarized_last_turn_are_searchable_before_handoff(self):
        legacy = self.folder / "old-window"
        link = "https://example.org/old-course?id=007&slot=B"
        first = f"我报名了周六拉坯课，链接 {link}。"
        line = "这是角色台词：因为一封信，我换了城市。"
        uncertain = "上次那门课的链接呢？"
        free = "我第一次主持了法律援助讲座，编号 FAX-319。"
        latest = "我报名了周日上釉课，编号 008。"
        at = self.now.isoformat()
        with v5_database(legacy) as db:
            for key, message in (("first", first), ("role", line), ("unsure", uncertain), ("talk", free), ("last", latest)):
                db.execute("INSERT INTO turns VALUES (?, ?, ?, 'offline:v1', '离线')", (key, at, at))
                if key == "last":
                    db.execute("INSERT INTO latest VALUES (1, ?, ?, '收到')", (key, message))
                    continue
                summary = self.model.summarize({"message": message, "reply": "收到"})
                if key in ("role", "unsure"):
                    # v5 allowed a quoted character or an unresolved reference
                    # to masquerade as a user event even with no trustworthy ID.
                    summary["events"] = [{"title": "迁移时不可认定", "quote": message,
                                          "major": None, "notes": []}]
                if key == "talk":
                    summary["notes"] = [{"source": "user", "value": "FAX-319"}]
                    summary["events"] = [{"title": "法律援助讲座", "quote": free, "notes": ["FAX-319"], "major": None,
                                          "summary": "用户首次主持法律援助讲座"}]
                short_term.save_summary(db, key, summary)
        service = Conversation(Store(legacy), self.model, lambda: self.now)
        reply = service.send("ask1", "周六拉坯课的链接呢？")["reply"]
        self.assertIn(link, reply)
        self.assertEqual(service.store.handoffs(), [])
        self.assertEqual(self.model.calls[-1][2]["events"][0]["notes"][0]["source_turn"], "first")
        self.assertIn("008", service.send("ask2", "周日上釉课的编号呢？")["reply"])
        self.assertEqual(self.model.calls[-1][2]["events"][0]["notes"][0]["source_turn"], "last")
        self.assertIn("FAX-319", service.send("ask3", "法律援助讲座的编号是什么？")["reply"])
        self.now += timedelta(hours=14)
        service.send("cross", "你好")
        self.assertEqual([e["user_turns"] for e in service.store.events()], [["first"], ["talk"], ["last"]])
        self.assertFalse(service.store.records("behavior"))

    def test_correcting_an_archived_note_keeps_historical_and_manual_links_pinned(self):
        self.send("sun", "我报名了周日上釉课，编号 007。")
        self.now += timedelta(hours=14)
        self.send("greet", "你好")
        event, = self.store.events()
        old_note, = self.store.event_notes(event["record_id"])
        short, = self.store.records("short_term")
        manual = self.store.add_record("behavior", "保存当时的报名编号", "owner_setting",
                                       note_ids=[old_note["record_id"]])
        self.send("fix", "周日上釉课的编号 007 更正为 008")
        new_event, = self.store.events()
        new_note, = self.store.event_notes(event["record_id"])
        self.assertEqual((new_note["record_id"], new_note["version"]), (old_note["record_id"], 2))
        self.assertGreater(new_event["version"], event["version"])
        self.assertEqual(self.store.records("behavior"), [manual])
        with self.store._transaction() as db:
            for old in (event, short):
                pins = list(db.execute("""SELECT l.from_version,n.version,n.content FROM memory_links l
                                         JOIN memory_versions n ON (n.record_id,n.version)=(l.to_id,l.to_version)
                                         WHERE l.from_id=? AND l.relation='note' ORDER BY l.from_version""",
                                       (old["record_id"],)))
                self.assertEqual([tuple(pin) for pin in pins], [(old["version"], 1, "007"), (old["version"]+1, 2, "008")])

    def test_correction_before_archive_survives_archive_and_restart(self):
        self.send("sun", "我报名了周日的上釉课，编号 007。")
        self.send("wrong", "周日上釉课的编号 000 更正为 009")
        self.assertIn("correction_error", self.model.calls[-1][2])
        self.send("fix", "周日上釉课的编号 007 更正为 008")
        self.assertEqual(self.model.calls[-1][2]["correction"]["old"], "007")
        self.reopen()
        self.now += timedelta(hours=14)
        reply = self.send("recall", "周日那门上釉课的编号是什么？")
        self.assertIn("008", reply)
        self.assertNotIn("007", reply)
        event, = self.store.events()
        self.assertEqual(event["user_turns"], ["sun"])
        note, = self.store.event_notes(event["record_id"])
        self.assertEqual((note["version"], note["content"], note["source_turn"]), (2, "008", "fix"))
        selected, = self.model.calls[-1][2]["events"]
        self.assertEqual(selected["notes"][0]["record_id"], note["record_id"])
        self.assertEqual(selected["notes"][0]["version"], 2)

    def test_quotation_and_explicit_repeated_user_experience(self):
        self.send("role", "这是角色台词：因为一封信，我换了城市。")
        self.now += timedelta(hours=14)
        self.send("self", "因为一封信，我换了城市。")
        self.assertEqual(self.store.events(), [])
        self.assertEqual(self.store.records("behavior"), [])
        quoted = self.read(lambda db: db.execute("SELECT attribution FROM interaction_turns WHERE source_turn='role'").fetchone()[0])
        self.assertEqual([(r["speaker"], r["experiencer"]) for r in json.loads(quoted)], [("user", "character")])
        self.send("self2", "因为一封信，我换了城市。")
        self.now += timedelta(hours=14)
        self.send("after", "新话题")
        event, = self.store.events()
        self.assertEqual((event["tier"], event["user_turns"]), ("retained", ["self", "self2"]))
        self.assertEqual({r["source_turn"] for r in self.store.records("behavior")}, {"self", "self2"})

    def test_distinct_feedback_supports_both_sides_of_a_proposal(self):
        (self.folder / "PERSONA.md").write_text("# 苔青\n\n我关心一个人，就愿意替他想办法。", encoding="utf-8")
        self.reopen()
        self.send("exam", "我复试落选了。")
        self.send("feedback", "你刚才一给建议，我就说不下去了。我其实还没讲完。")
        self.send("continue", "那天还有一件事我没说")
        rule, = [r for r in self.model.calls[-1][2]["rules"] if r["kind"] == "listen"]
        self.assertEqual((rule["source_turn"], rule["assistant_turn"]), ("feedback", "exam"))
        self.send("continue2", "那天还有一件事我没说")
        self.assertEqual(self.read(memory_records.proposals), [])
        self.send("leave", "那次和室友分别，你刚才等我说完，我才想明白自己舍不得什么。")
        self.send("help", "做决定时，你列的选项帮到了我。")
        proposal, = self.read(memory_records.proposals)
        self.assertEqual(proposal["old_clause"], "我关心一个人，就愿意替他想办法")
        self.assertEqual({r["source_turn"] for r in proposal["support"]}, {"feedback", "leave"})
        self.assertEqual([r["source_turn"] for r in proposal["limits"]], ["help"])
        self.assertEqual(proposal["status"], "proposed")
        self.reopen()
        self.assertEqual(self.read(memory_records.proposals), [proposal])
        self.assertIn(proposal["old_clause"], (self.folder / "PERSONA.md").read_text(encoding="utf-8"))
        (self.folder / "PERSONA.md").write_text("# 苔青\n\n我乐于和对方一起商量。", encoding="utf-8")
        self.send("new-base", "你好")
        self.assertEqual(self.read(memory_records.proposals), [])
