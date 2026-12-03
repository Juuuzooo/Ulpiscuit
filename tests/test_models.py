import json
import unittest
from io import BytesIO
from unittest.mock import Mock
from urllib.error import HTTPError

from moss.errors import ModelError
from moss.models import ChatModel, OfflineModel
from moss.summary import grapheme_count, validate_handoff, validate_summary


def completion(message):
    data = {"choices": [{"message": {"content": message}}]}
    return BytesIO(json.dumps(data).encode("utf-8"))


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.model = ChatModel("http://127.0.0.1:5000/v1", "fixture", "fixture-key")
        self.model.opener = Mock()

    def test_draft_and_check_use_expected_endpoint_context_and_text(self):
        self.model.opener.open.side_effect = [completion("草稿"), completion("链接末尾是 007。")]
        last = {"message": "编号 007", "reply": "收到。", "request_id": "轮次"}
        draft = self.model.draft("请再说一次。", last)
        self.assertEqual(self.model.correct("请再说一次。", draft), "链接末尾是 007。")
        sent = self.model.opener.open.call_args_list
        first = sent[0].args[0]
        self.assertEqual(first.full_url, "http://127.0.0.1:5000/v1/chat/completions")
        self.assertEqual(first.get_header("Authorization"), "Bearer fixture-key")
        history = json.loads(first.data)["messages"]
        self.assertEqual([m["content"] for m in history[1:]], ["编号 007", "收到。", "请再说一次。"])
        review = json.loads(sent[1].args[0].data)["messages"]
        self.assertEqual(json.loads(review[-1]["content"])["草稿"], "草稿")
        self.assertNotIn("fixture-key", self.model.label + self.model.identity)

    def test_blank_or_invalid_model_output_is_retryable(self):
        for content in (b"{}", b"[]", b"not json", completion("").read(),
                        completion("\udf00").read(), b" " * (1024 * 1024 + 1)):
            with self.subTest(bytes=len(content)), self.assertRaises(ModelError):
                self.model.opener.open.return_value = BytesIO(content)
                self.model.correct("007", "007")

    def test_http_failure_redacts_provider_body_and_timeout_is_identified(self):
        self.model.opener.open.side_effect = HTTPError(self.model.url, 401, "private", {},
                                                      BytesIO(b"fixture-secret-body"))
        with self.assertRaisesRegex(ModelError, "401") as failure:
            self.model.draft("private", None)
        self.assertNotIn("private", str(failure.exception))
        self.assertNotIn("fixture", str(failure.exception))
        self.model.opener.open.side_effect = TimeoutError()
        with self.assertRaisesRegex(ModelError, "超时"):
            self.model.draft("private", None)

    def test_unsafe_urls_and_missing_config_fail_before_network(self):
        for base, model in [("", "fixture"), ("http://provider.invalid/v1", "fixture"),
                            ("https://name:secret@provider.invalid/", "fixture"),
                            ("http://127.0.0.1:abc/v1", "fixture"),
                            ("https://provider.invalid:65536/v1", "fixture"),
                            ("http://[::1]:0/v1", "fixture"),
                            ("http://localhost/v1?key=x", "fixture"), ("http://localhost", "")]:
            with self.subTest(base=base), self.assertRaises(ValueError):
                ChatModel(base, model)

    def test_offline_exact_replay_uses_current_workspace(self):
        fixture = OfflineModel()
        value = "虚构陶艺课编号 0007。"
        self.assertIn(value, fixture.draft("上一轮我说了什么？", {"message": value}))
        self.assertIn("离线演示", fixture.draft("新消息", None))

    def test_offline_summary_extracts_verbatim_values_and_traceable_emphasis(self):
        model = OfflineModel()
        link = "https://example.org/class?id=007&slot=B"
        latest = {"message": f"我想参加陶艺体验课，编号 007，网址是 {link}。先别替我报名。",
                  "reply": "收到，另一个编号是 003。"}
        summary = model.summarize(latest)
        self.assertTrue(summary["important"])
        self.assertIn("陶艺", summary["event"])
        self.assertIn("先别替我报名", summary["outcome"])
        self.assertNotIn(link, summary["event"] + summary["outcome"])
        self.assertEqual(summary["notes"], [
            {"source": "user", "value": "007"}, {"source": "user", "value": link},
            {"source": "assistant", "value": "003"}])
        simple = model.summarize({"message": "我想周末去", "reply": "收到。"})
        self.assertFalse(simple["important"])
        handoff = model.handoff([summary, simple])
        self.assertIn("陶艺", handoff)
        self.assertIn("先别替我报名", handoff)
        self.assertIn(handoff, model.draft_with_memory("我们昨天聊到哪了？", None, [], handoff))
        self.assertIn(summary["event"], model.draft_with_memory("我们聊到哪了？", latest, [summary], None))

    def test_summary_enforces_structure_attribution_and_full_exact_values(self):
        link = "https://example.org/class?id=007&slot=B"
        latest = {"message": "课程编号 007，地址 " + link + "。", "reply": "收到。"}
        summary = {"subject": "课程", "event": "查询课程", "outcome": "未知",
                   "important": False, "notes": [{"source": "user", "value": link}], "events": []}
        self.model._complete = Mock(return_value=json.dumps(summary))
        self.assertEqual(self.model.summarize(latest), summary)
        sent = self.model._complete.call_args.args[0]
        self.assertEqual(json.loads(sent[1]["content"]), {"user": latest["message"], "assistant": "收到。"})
        for delta in ({"important": 1}, {"extra": True}, {"subject": "\ud800"}, {"notes": {}},
                      {"notes": [{"source": "assistant", "value": "007"}]},
                      {"notes": [{"source": "user", "value": "7"}]},
                      {"notes": [{"source": "user", "value": link.partition("?")[0]}]},
                      {"notes": [{"source": "user", "value": "未提及的活动"}]},
                      {"notes": [{"source": "user", "value": 7}]}):
            with self.subTest(keys=list(delta)), self.assertRaises(ModelError):
                validate_summary({**summary, **delta}, latest)
        self.model._complete.return_value = "无法总结"
        with self.assertRaises(ModelError):
            self.model.summarize(latest)

    def test_handoff_counts_punctuation_combined_marks_flags_emoji_and_spaces(self):
        self.assertEqual(grapheme_count("é e\u0301🇦🇺👩🏽‍💻。"), 6)
        self.assertEqual(grapheme_count("中文！"), 3)
        full = "👨‍👩‍👧‍👦" * 129 + "！"
        self.assertEqual(validate_handoff(full), full)
        for bad in (full + "。", " ", None, "\ud800"):
            with self.subTest(kind=type(bad)), self.assertRaises(ModelError):
                validate_handoff(bad)

    def test_real_adapter_recompresses_once_and_leaves_failing_turn_retryable(self):
        summary = {"source_turn": 1, "subject": "陶艺", "event": "看课程", "outcome": "未报名",
                   "important": True, "notes": [{"record_id": "private-reference"}]}
        self.model._complete = Mock(side_effect=["甲" * 131, "陶艺课尚未报名。"])
        result = self.model.handoff([summary])
        self.assertEqual(result, "陶艺课尚未报名。")
        self.assertEqual(self.model._complete.call_count, 2)
        self.assertNotIn("private-reference", str(self.model._complete.call_args_list))
        self.model._complete = Mock(side_effect=["甲" * 131, "乙" * 131])
        with self.assertRaises(ModelError):
            self.model.handoff([summary])
        self.assertEqual(self.model._complete.call_count, 2)

    def test_draft_builds_continuity_context_and_scopes_persona_to_one_binding(self):
        latest = {"message": "上一轮的唯一原文", "reply": "已回复"}
        summary = {"source_turn": "one", "subject": "用户", "event": "陶艺", "outcome": "未知",
                   "important": False, "notes": [{"record_id": "secret-note-id"}]}
        name = "橙子；这是一个名字"
        model = self.model.with_persona(name)
        self.assertIsNone(self.model.persona_name)
        model._complete = Mock(return_value="完成。")
        model.draft_with_memory("本轮", latest, [summary], None)
        normal = model._complete.call_args.args[0]
        self.assertNotIn(name, normal[0]["content"])
        data = json.loads(normal[1]["content"])
        self.assertEqual(data["人格名"], name)
        self.assertEqual(data["短期总结"][0]["event"], "陶艺")
        self.assertNotIn("notes", data["短期总结"][0])
        self.assertEqual([m["content"] for m in normal[2:]], [latest["message"], latest["reply"], "本轮"])
        model.draft_with_memory("继续", None, [], "之前讨论了课程。")
        crossed = model._complete.call_args.args[0]
        self.assertEqual(json.loads(crossed[1]["content"]), {"人格名": name, "接续摘要": "之前讨论了课程。"})
        self.assertEqual([m["content"] for m in crossed[2:]], ["继续"])
        fixture = OfflineModel()
        a, b = fixture.with_persona("甲"), fixture.with_persona("乙")
        self.assertEqual(a.draft_with_memory("你叫什么名字？", None, [], None), "我叫甲。")
        self.assertEqual(b.draft_with_memory("你叫什么名字？", None, [], "上次的谈话。"), "我叫乙。")
        self.assertNotIn("我叫", fixture.draft("你叫什么名字？", None))

    def test_events_require_user_evidence_and_verifiable_impact(self):
        text = "转行成功后我换了城市。因为老师推荐，我报名了课程，编号 007。"
        latest = {"message": text, "reply": "你没有说过的诊断。"}
        legacy = {"subject": "用户", "event": "换城市", "outcome": "搬迁",
                  "important": False, "notes": [{"source": "user", "value": "007"}]}
        self.assertEqual(validate_summary(legacy, latest), legacy)
        self.model._complete = Mock(return_value=json.dumps(legacy))
        with self.assertRaises(ModelError):
            self.model.summarize(latest)
        good = {"title": "转行后搬迁", "quote": "转行成功后我换了城市", "notes": [],
                "major": {"impact": "我换了城市", "cause": "未知", "result": "我换了城市"}}
        summary = {**legacy, "events": [good]}
        self.model._complete.return_value = json.dumps(summary)
        self.assertEqual(self.model.summarize(latest)["events"], [good])
        for delta in ({"quote": latest["reply"]}, {"notes": ["7"]}, {"notes": "007"},
                      {"summary": " "}, {"summary": "记录了编号 007", "notes": ["007"]},
                      {"major": {**good["major"], "cause": "老师推荐"}},
                      {"major": {**good["major"], "impact": "未知"}},
                      {"major": {**good["major"], "cause": "你没有说过的诊断"}},
                      {"major": {**good["major"], "result": "失去工作"}}):
            with self.subTest(part=list(delta)), self.assertRaises(ModelError):
                validate_summary({**legacy, "events": [{**good, **delta}]}, latest)

    def test_offline_explicit_user_mentions_concrete_impact_and_unknown_fields(self):
        model = OfflineModel()
        def events(user, assistant="好的"):
            return model.summarize({"message": user, "reply": assistant})["events"]
        self.assertEqual(events("嗯", "我们说过陶艺体验课。转行成功后我换了城市。"), [])
        self.assertEqual(events("陶艺真有趣。"), [])
        self.assertEqual(events("陶艺课一般都很有趣。"), [])
        link = "https://example.org/class?id=007&slot=B"
        course, = events("我在考虑陶艺体验课。网址是 " + link + "，很重要。")
        self.assertEqual(course["notes"], [link])
        self.assertIsNone(course["major"])
        self.assertIn("考虑", course["summary"])
        self.assertNotIn(link, course["summary"])
        pottery, baking = events("我报名了青禾陶艺课，编号 007。先别替我报名。我想去上白石烘焙课。")
        self.assertEqual(pottery["title"], "青禾陶艺课")
        self.assertIn("暂缓", pottery["summary"])
        self.assertNotIn("007", pottery["summary"])
        self.assertNotIn("暂缓", baking["summary"])
        self.assertIn("白石烘焙课", baking["summary"])
        joined = events("我报名了青禾陶艺课，也报名了白石烘焙课。")
        self.assertEqual([e["title"] for e in joined], ["青禾陶艺课", "白石烘焙课"])
        self.assertNotIn("青禾", joined[1]["summary"])
        major, = events("转行成功后我换了城市。")
        self.assertEqual(major["major"], {"impact": "我换了城市", "cause": "未知", "result": "我换了城市"})
        general, = events("因为这次事故，我的生活发生了重大改变。")
        self.assertEqual(general["major"], {"impact": "我的生活发生了重大改变", "cause": "这次事故", "result": "未知"})
        hypothetical, = events("假如我换了城市，我会选哪里？")
        self.assertIsNone(hypothetical["major"])

    def test_offline_match_uses_distinctive_user_evidence_and_abstains_on_ambiguity(self):
        model = OfflineModel()
        def event(quote, *notes):
            return {"title": quote, "quote": quote, "notes": list(notes)}
        link = "https://example.org/class?id=007&slot=B"
        first = {**event("我计划本周参加陶艺体验课", link), "record_id": "one"}
        another = {**event("我报名了木工课"), "record_id": "two"}
        self.assertEqual(model.match_event(event("我想报名这堂课", link), [first, another]), "one")
        self.assertEqual(model.match_event(event("上次那门陶艺课"), [first, another]), "one")
        self.assertIsNone(model.match_event(event("我还在考虑陶艺体验课"), [first]))
        for newer in (event("我喜欢陶艺"), event("我在看另外一门陶艺体验课"), event("我准备下周参加陶艺体验课"),
                      event("我参加陶艺进阶课", link), event("我参加陶艺体验课", link + "2")):
            with self.subTest(user=newer["quote"]):
                self.assertIsNone(model.match_event(newer, [first]))
        self.assertIsNone(model.match_event(event("上次那门课"), [first, another]))
        duplicate = {**first, "record_id": "three"}
        self.assertIsNone(model.match_event(event("上次那门陶艺课"), [first, duplicate]))
        named = {**event("我报名青禾陶艺课"), "record_id": "qinghe"}
        self.assertEqual(model.match_event(event("我报名了青禾陶艺课"), [named]), "qinghe")
        self.assertIsNone(model.match_event(event("我报名白石陶艺课"), [named]))
        generic = {**event("今天我想参加陶艺课"), "record_id": "generic"}
        self.assertIsNone(model.match_event(event("我也打算去陶艺课"), [generic]))
        self.assertIsNone(model.match_event(event("上周我想参加陶艺课"), [generic]))

    def test_real_event_match_allows_only_a_current_candidate_or_abstention(self):
        event = {"title": "陶艺体验课", "quote": "又说起陶艺体验课", "notes": [], "major": None}
        candidate = {"record_id": "id-one", "title": "陶艺体验课", "quote": "我报名了陶艺体验课", "notes": []}
        self.model._complete = Mock(return_value='{"record_id":"id-one"}')
        self.assertIsNone(self.model.match_event(event, []))
        self.model._complete.assert_not_called()
        self.assertEqual(self.model.match_event(event, [candidate]), "id-one")
        payload = json.loads(self.model._complete.call_args.args[0][1]["content"])
        self.assertEqual(payload["candidates"], [candidate])
        self.model._complete.return_value = '{"record_id":null}'
        self.assertIsNone(self.model.match_event(event, [candidate]))
        for invalid in ('{"record_id":"other"}', '{"record_id":[]}', '{"id":"id-one"}', "unknown"):
            with self.subTest(answer=invalid), self.assertRaises(ModelError):
                self.model._complete.return_value = invalid
                self.model.match_event(event, [candidate])
