"""Memory-model contract using a deterministic model and a simulated API reply."""

import json
import unittest
from unittest.mock import Mock

from moss.errors import ModelError
from moss.judgment import empty_judgment, validate_final_reply, validate_judgment
from moss.models import ChatModel, OfflineModel


URL = "https://example.org/class?id=007&slot=B"


class JudgmentTests(unittest.TestCase):
    def test_note_from_another_course_cannot_be_bound_to_this_course(self):
        text = "我报名了周六拉坯课，编号 011。我报名了周日上釉课，编号 022。"
        plan = self.judge(text)
        self.assertEqual([e["notes"] for e in plan["events"]], [["011"], ["022"]])
        plan["events"][0]["notes"] = ["022"]
        with self.assertRaisesRegex(ModelError, "另一件事"):
            validate_judgment(plan, text, self.index)

    def setUp(self):
        self.model = OfflineModel()
        self.index = {"events": [
            {"record_id": "sat", "version": 1, "title": "周六拉坯课", "fields": []},
            {"record_id": "sun", "version": 2, "title": "周日上釉课", "fields": ["number", "url"]},
        ], "rules": [], "pending": None}

    def judge(self, message, latest=None, summaries=()):
        return self.model.judge(message, latest, summaries, None, self.index)

    def test_narration_and_reference_conflicts_are_distinct(self):
        source = f"我参加周日上釉课，编号 007，网址是 {URL}，联系人叫林夏。"
        plan = self.judge(source)
        self.assertEqual(plan["events"][0]["notes"], ["007", URL, "林夏"])
        self.assertEqual(plan["fields"], [])
        for text in ("上次那门课的链接呢？", "上次那门课我又看了。"):
            with self.subTest(text=text):
                decision = self.judge(text)
                self.assertEqual((decision["reference"]["status"], decision["events"]), ("ambiguous", []))
                self.assertEqual(decision["reference"]["ids"], ["sat", "sun"])
        self.index["pending"] = {"ids": ["sat", "sun"], "fields": ["url"]}
        confirmed = self.judge("周日上釉那门")
        self.assertEqual((confirmed["reference"]["ids"], confirmed["fields"]), (["sun"], ["url"]))
        unrelated = self.judge("我又报名周一的摄影课。")
        self.assertEqual(unrelated["reference"]["status"], "new")

    def test_disputed_actor_and_false_major_are_rejected(self):
        line = "这是角色台词：因为一封信，我换了城市。"
        decision = self.judge(line)
        event, = decision["events"]
        self.assertEqual((event["speaker"], event["experiencer"], event["major"]), ("user", "character", None))
        event.update(quote="我换了城市", experiencer="user",
                     major={"impact": "我换了城市", "cause": "未知", "result": "我换了城市"})
        with self.assertRaisesRegex(ModelError, "台词"):
            validate_judgment(decision, line, self.index)

    def test_interview_loss_and_course_references_in_mixed_index(self):
        decision = self.judge("我复试落选了。")
        event, = decision["events"]
        self.assertEqual((event["title"], event["major"], event["experiencer"]), ("复试落选", None, "user"))
        self.index["events"].extend([{"record_id": "exam", "version": 1, "title": event["title"]},
                                     {"record_id": "move", "version": 1, "title": "我搬家了"}])
        self.assertEqual(self.judge("上次那门课的链接呢？")["reference"]["ids"], ["sat", "sun"])
        feedback = self.judge("你刚才一给建议，我就说不下去了。我其实还没讲完。")
        self.assertEqual(feedback["events"], [])
        self.assertEqual(feedback["feedback"][0]["kind"], "listen")

    def test_foreign_reference_version_invented_quote_and_partial_values_fail(self):
        message = f"我报名了周五上釉课，编号 007，网址 {URL}。"
        for change in ({"quote": "他对我说了"}, {"notes": ["7"]}, {"notes": [URL.partition("?")[0]]},
                       {"record_id": "elsewhere"}):
            decision = self.judge(message)
            decision["events"][0].update(change)
            with self.subTest(change=change), self.assertRaises(ModelError):
                validate_judgment(decision, message, self.index)
        self.index["rules"] = [{"record_id": "feedback", "version": 2, "scope": "谈复试", "kind": "listen"}]
        stale = {**empty_judgment(), "rules": [{"record_id": "feedback", "version": 1, "reason": "还想讲"}]}
        with self.assertRaisesRegex(ModelError, "版本"):
            validate_judgment(stale, "我还想讲", self.index)

    def test_feedback_applies_to_both_branches_and_preserves_unrelated_text(self):
        source = "你刚才一给建议，我就说不下去了。我其实还没讲完。"
        latest = {"request_id": "interview", "message": "我复试落选了。", "reply": "我们先梳理一下复试。"}
        feedback, = self.judge(source, latest)["feedback"]
        self.index["rules"].append({**feedback, "source_turn": "feedback", "record_id": "rule", "version": 1})
        latest = {"request_id": "feedback", "message": source, "reply": "你继续。"}
        draft = "编号是 007。我们先梳理一下哪道题出了问题。"
        for message, expected in (("那天还有一件事我没说。", "接着说"), ("我讲完了，陪我练一道复试题吧", "请用两分钟")):
            choice = self.judge(message, latest)
            rule, = choice["rules"]
            checked = self.model.correct_selected(message, draft, {**choice, "rules": [{**feedback, **rule}]})
            self.assertIn(expected, checked)
            if choice["intent"] == "listen":
                self.assertIn("编号是 007。", checked)
                suitable = "嗯，我在听。"
                self.assertEqual(self.model.correct_selected(message, suitable, {**choice, "rules": [feedback]}), suitable)
            else:
                self.assertEqual(rule["counterevidence"], message)
        switched = {"request_id": "new", "message": "和室友分别那天我掉了眼泪。", "reply": "嗯。"}
        self.assertEqual(self.judge("我还有一件事没说。", switched,
                                    [{"source_turn": "prior", "summary": "用户在准备复试。"}])["rules"], [])

    def test_api_receives_only_index_then_resolved_notes_and_rule_evidence(self):
        adapter = ChatModel("http://127.0.0.1:8000/v1", "fixture")
        empty = empty_judgment()
        adapter._complete = Mock(side_effect=[json.dumps(empty), "草稿", "最终回复"])
        summary = {"source_turn": "a", "summary": "用户登记了一门课。",
                   "events": [{"quote": "秘密原话"}], "notes": [{"value": URL}]}
        self.assertEqual(adapter.judge("早安", None, [summary], None, self.index), empty)
        first = adapter._complete.call_args.args[0][1]["content"]
        self.assertNotIn(URL, first)
        self.assertNotIn("秘密原话", first)
        self.assertIn("周日上釉课", first)
        self.assertEqual(json.loads(first)["summaries"], [{"summary": summary["summary"], "source_turns": ["a"]}])
        material = {"reference": {"status": "existing", "ids": ["sun"], "reason": "确认课程"},
                    "intent": "recall", "choices": [], "fields": ["url"],
                    "events": [{"title": "周日上釉课", "notes": [{"field": "url", "value": URL}]}],
                    "rules": [{"record_id": "r", "version": 2, "scope": "本次", "quote": "我想听"}]}
        adapter.draft_selected("链接呢", None, [summary], None, material)
        adapter.correct_selected("链接呢", "草稿", material)
        draft_input = json.loads(adapter._complete.call_args_list[1].args[0][1]["content"])
        self.assertEqual(draft_input["本轮检索"]["events"][0]["notes"][0]["value"], URL)
        correction_input = json.loads(adapter._complete.call_args_list[2].args[0][1]["content"])
        self.assertEqual(correction_input["本轮依据"], material)

    def test_short_reads_must_come_from_the_selected_window(self):
        latest = {"request_id": "latest", "message": "你好", "reply": "你好"}
        choice = self.judge("上一轮我说了什么？", latest)
        self.assertEqual(choice["short_reads"][0]["source_turn"], "latest")
        choice["short_reads"][0]["source_turn"] = "another-workspace"
        with self.assertRaisesRegex(ModelError, "短期读取"):
            validate_judgment(choice, "上一轮我说了什么？", self.index, latest=latest)

    def test_short_read_repair_attempt_is_bounded(self):
        adapter = ChatModel("http://127.0.0.1:8000/v1", "fixture")
        invalid = {**empty_judgment(), "short_reads": [{"source_turn": "outside", "reason": "引用上一轮"}]}
        adapter._complete = Mock(return_value=json.dumps(invalid))
        with self.assertRaisesRegex(ModelError, "短期读取引用无效"):
            adapter.judge("上一轮我说了什么？", None, (), None, self.index)
        self.assertEqual(adapter._complete.call_count, 2)
        retry_instructions = adapter._complete.call_args.args[0][0]["content"]
        self.assertIn("本轮允许的 source_turn 编号为 []", retry_instructions)

        bad_event = {**empty_judgment(), "reference": {"status": "existing", "ids": ["outside"], "reason": "未知"}}
        adapter._complete.reset_mock()
        adapter._complete.return_value = json.dumps(bad_event)
        with self.assertRaisesRegex(ModelError, "工作区索引之外") as failure:
            adapter.judge("那门课呢？", None, (), None, self.index)
        self.assertEqual(adapter._complete.call_count, 2)
        self.assertEqual(failure.exception.reason, "invalid_judgment")
        self.assertIn("工作区索引之外", adapter._complete.call_args.args[0][0]["content"])

    def test_final_check_verifies_complete_values_and_handles_missing_evidence(self):
        material = {"intent": "recall", "fields": ["number", "url"], "reference": {"status": "existing"},
                    "events": [{"title": "上釉课", "notes": [{"field": "number", "value": "007"},
                                                        {"field": "url", "value": URL}]}], "choices": []}
        good = f"编号是 007，网址是 {URL}。"
        self.assertEqual(validate_final_reply(good, material), good)
        for reply in (good.replace(" 007，", " 7，"), good.replace(" 007，", " 0007，"),
                      "编号是008，详见 https://example.org/?id=007",
                      f"之前是 007，现在的编号是 008。{URL}", good + "或者 008。",
                      good.replace(URL, URL.split("?")[0]), good.replace(URL, URL + "&x=1"),
                      good + "另一个链接是 https://example.org/unrelated。"):
            with self.subTest(reply=reply), self.assertRaisesRegex(ModelError, "笔记原值"):
                validate_final_reply(reply, material)
        missing = {**material, "reference": {"status": "none"}, "events": []}
        self.assertNotIn(URL, validate_final_reply(good, missing))
        self.assertEqual(validate_final_reply("是哪门课呢？", missing), "是哪门课呢？")
        self.assertEqual(validate_final_reply("我们先练一道题。", {**material, "intent": "help"}), "我们先练一道题。")

    def test_hypothetical_quoted_and_negated_changes_leave_notes_alone(self):
        change = "把周日上釉课的编号 007 改为 008"
        base = self.judge(change)
        self.assertEqual(base["correction"]["value"], "008")
        for prefix in ("如果", "请不要", "这是角色台词：", "朋友说："):
            message = prefix + change
            self.assertNotIn("correction", self.judge(message))
            intended = {**base, "correction": {**base["correction"], "quote": message}}
            with self.subTest(prefix=prefix), self.assertRaises(ModelError):
                validate_judgment(intended, message, self.index)
