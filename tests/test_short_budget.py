"""Replay D2 at the exact summary budget with an injected offline tokenizer."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from moss import short_budget
from moss.errors import ModelError
from moss.models import ChatModel, OfflineModel
from moss.service import Conversation
from moss.storage import Store
from moss.summary import summary_text


class CountingModel(OfflineModel):
    def __init__(self):
        self.compressions = []

    def count_summary_tokens(self, text):
        return text.count("格")

    def compress_summaries(self, summaries):
        self.compressions.append(summaries)
        return "用户在考虑两门课，想先看上课时间。"


def record(source, units):
    return {"source_turn": source, "record_id": "summary-" + source, "version": 2,
            "summary": "格" * units,
            "notes": [{"record_id": "note-" + source, "version": 3, "source": "user"}],
            "events": [{"quote": "旧精确原值 007"}]}


class ShortBudgetTests(unittest.TestCase):
    def test_only_over_limit_recompresses_and_preserves_versioned_provenance(self):
        for total in (1299, 1300, 1301):
            with self.subTest(tokens=total):
                model = CountingModel()
                rows = [record("first", 640), record("second", total - 640)]
                result = short_budget.bounded(rows, model)
                self.assertEqual(len(model.compressions), int(total > 1300))
                self.assertLessEqual(short_budget.token_count(result, model), short_budget.LIMIT)
                self.assertNotIn("007", str(result))
                if total <= 1300:
                    self.assertEqual([item["source_turn"] for item in result], ["first", "second"])
                    continue
                combined, = result
                self.assertEqual(combined["sources"], [
                    {"source_turn": source, "record_id": "summary-" + source, "version": 2}
                    for source in ("first", "second")])
                self.assertEqual(combined["summary"], "用户在考虑两门课，想先看上课时间。")
                self.assertNotIn("important", combined)
                self.assertEqual([(note["source_turn"], note["version"]) for note in combined["notes"]],
                                 [("first", 3), ("second", 3)])
                self.assertEqual(model.compressions[0], [row["summary"] for row in rows])

    def test_malformed_or_oversize_recompression_stops_prepare(self):
        model = CountingModel()
        sample = record("source", 1301)
        for invalid in (None, {"summary": "意外对象"}, "", "\ud800", sample["summary"]):
            with self.subTest(invalid=type(invalid)), self.assertRaises(ModelError):
                model.compress_summaries = Mock(return_value=invalid)
                short_budget.bounded([sample], model)

    def test_ordinary_prompt_excludes_last_full_turn_and_indexes_keep_exact_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            class Fixture(CountingModel):
                def __init__(self):
                    super().__init__()
                    self.judged = []
                    self.drafted = []

                def summarize(self, latest):
                    row = super().summarize(latest)
                    row["summary"] = "格" * (1301 if latest["request_id"] == "a" else 500)
                    return row

                def judge(self, message, latest, summaries, handoff, index):
                    self.judged.append((latest, summaries))
                    return super().judge(message, latest, summaries, handoff, index)

                def draft_selected(self, message, latest, summaries, handoff, material):
                    self.drafted.append((latest, summaries))
                    return super().draft_selected(message, latest, summaries, handoff, material)

            store = Store(Path(tmp))
            model = Fixture()
            host = Conversation(store, model)
            host.send("a", "先记下陶艺课的编号 007")
            host.send("b", "等我安排时间")
            host.send("c", "我还要回家看看")
            self.assertEqual(len(model.compressions), 1)
            self.assertEqual(model.judged, model.drafted)
            latest, summaries = model.drafted[-1]
            self.assertEqual(latest["request_id"], "b")
            combined, = summaries
            self.assertEqual(combined["source_turns"], ["a"])
            ref, = [n for n in combined["notes"] if n["source"] == "user"]
            saved, = [n for n in store.records("notes") if n["record_id"] == ref["record_id"]]
            self.assertEqual((saved["source_turn"], saved["version"], saved["content"]),
                             ("a", ref["version"], "007"))

    def test_chat_compression_supplies_summaries_as_data(self):
        model = ChatModel("http://localhost:8000/v1", "fictional")
        rows = ["用户在找教室。", "随后说已经找到了。"]
        answer = "用户已经找到教室了。"
        model._complete = Mock(return_value=answer)
        self.assertEqual(model.compress_summaries(rows), answer)
        request, = model._complete.call_args.args
        self.assertEqual(json.loads(request[-1]["content"]), rows)
        model._complete.return_value = " "
        with self.assertRaises(ModelError):
            model.compress_summaries(rows)

    def test_builtin_offline_counter_and_extractive_compression(self):
        rows = [record(str(i), 40) for i in range(20)]
        legacy = rows[0]
        del legacy["summary"]
        legacy.update(subject="用户", event="考虑陶艺课", outcome="先别报名", important=True)
        self.assertGreater(short_budget.token_count(rows), 1300)
        count_payload = json.dumps([summary_text(row) for row in rows], ensure_ascii=False)
        self.assertEqual(short_budget.token_count(rows), len(count_payload.encode("utf-8")))
        result, = short_budget.bounded(rows)
        self.assertLessEqual(short_budget.token_count([result]), 1300)
        self.assertIn("先别报名", result["summary"])
        self.assertEqual(result["important_turns"], ["0"])


if __name__ == "__main__":
    unittest.main()
