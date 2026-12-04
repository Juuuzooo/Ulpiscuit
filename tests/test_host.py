"""Exercise the browser's HTTP contract against a local, fictional model service."""

import json
import tempfile
import threading
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from moss.models import ChatModel, OfflineModel
from moss.judgment import empty_judgment
from moss.service import Conversation
from moss.storage import Store
from moss.web import make_server


@contextmanager
def running(server):
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02},
                              daemon=True)
    with server:
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def api(port, path, body=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        connection.request("POST" if data else "GET", path, body=data,
                           headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


class FixtureModelServer(BaseHTTPRequestHandler):
    def do_POST(self):
        assert self.path == "/v1/chat/completions"
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(payload)
        result = self.server.answers.pop(0)
        if isinstance(result, int):
            self.send_error(result)
            return
        body = json.dumps({"choices": [{"message": {"content": result}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


@contextmanager
def host_with_model_answers(answers):
    provider = ThreadingHTTPServer(("127.0.0.1", 0), FixtureModelServer)
    provider.requests = []
    provider.answers = list(answers)
    with tempfile.TemporaryDirectory() as folder, running(provider) as model_port:
        store = Store(folder)
        model = ChatModel(f"http://127.0.0.1:{model_port}/v1", "fixture")
        with running(make_server("127.0.0.1", 0, Conversation(store, model))) as port:
            yield port, provider, store


class HostTests(unittest.TestCase):
    def test_first_turn_recovers_from_one_bad_judgment_without_resubmission(self):
        turn = {"request_id": "first", "message": "你好"}
        invalid_fields = json.dumps({**empty_judgment(), "fields": "url"})
        for case, first_answer in (("JSON", "{"), ("fields", invalid_fields), ("HTTP", 503)):
            answers = [first_answer, json.dumps(empty_judgment()), "草稿", "你好。"]
            with self.subTest(case=case), host_with_model_answers(answers) as (port, provider, store):
                status, result = api(port, "/api/turn", turn)
                self.assertEqual(status, 200, result)
                self.assertEqual(result["reply"], "你好。")
                self.assertEqual(len(provider.requests), 4)
                self.assertFalse(provider.answers)
                first, retry = (request["messages"] for request in provider.requests[:2])
                self.assertEqual(first[1], retry[1])
                self.assertIsNone(api(port, "/api/state")[1]["pending"])
                row, = store.history()["turns"]
                self.assertEqual((row["request_id"], row["message"], row["reply"]),
                                 (turn["request_id"], turn["message"], result["reply"]))

    def test_failed_judgment_keeps_one_pending_turn_until_manual_retry(self):
        turn = {"request_id": "same-turn", "message": "你好"}
        invalid_source = json.dumps({**empty_judgment(), "short_reads": [{"source_turn": "absent", "reason": "引用"}]})
        for case, failures in (("invalid twice", ["{", "{}"]), ("short read then JSON", [invalid_source, "{"]),
                               ("authentication", [401])):
            answers = [*failures, json.dumps(empty_judgment()), "草稿", "你好。"]
            with self.subTest(case=case), host_with_model_answers(answers) as (port, provider, store):
                self.assertEqual(api(port, "/api/turn", turn)[0], 503)
                self.assertEqual(len(provider.requests), len(failures))
                _, state = api(port, "/api/state")
                self.assertIsNone(state["latest"])
                self.assertEqual({key: state["pending"][key] for key in turn}, turn)
                self.assertEqual(store.history()["turns"], [])

                status, result = api(port, "/api/turn", turn)
                self.assertEqual(status, 200, result)
                self.assertEqual(result["reply"], "你好。")
                self.assertFalse(provider.answers)
                self.assertIsNone(api(port, "/api/state")[1]["pending"])
                row, = store.history()["turns"]
                self.assertEqual((row["request_id"], row["message"], row["reply"]),
                                 (turn["request_id"], turn["message"], result["reply"]))

    def test_invalid_short_read_is_repaired_before_web_reply(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureModelServer)
        server.requests = []
        summary = {"summary": "双方打过招呼。", "notes": [], "events": []}
        bad = {**empty_judgment(), "short_reads": [{"source_turn": "latest", "reason": "引用上一轮"}]}
        repaired = {**empty_judgment(), "short_reads": [{"source_turn": "first", "reason": "引用上一轮"}]}
        server.answers = [json.dumps(empty_judgment()), "草稿", "你好。", json.dumps(summary),
                          json.dumps(bad), json.dumps(repaired), "你刚才说的是你好。", "你刚才说的是你好。"]
        with tempfile.TemporaryDirectory() as folder, running(server) as model_port:
            clock = datetime(2026, 12, 3, tzinfo=timezone.utc)
            model = ChatModel(f"http://127.0.0.1:{model_port}/v1", "fixture")
            service = Conversation(Store(folder), model, lambda: clock)
            with running(make_server("127.0.0.1", 0, service)) as port:
                self.assertEqual(api(port, "/api/turn", {"request_id": "first", "message": "你好"})[0], 200)
                status, result = api(port, "/api/turn", {"request_id": "second", "message": "上一轮我说了什么？"})
                self.assertEqual((status, result["reply"]), (200, "你刚才说的是你好。"))
                status, basis = api(port, "/api/basis?turn=second")
                self.assertEqual((status, basis["short_reads"]), (200, repaired["short_reads"]))
        self.assertEqual(len(server.requests), 8)
        self.assertFalse(server.answers)
        first_attempt, retry = (request["messages"] for request in server.requests[4:6])
        self.assertEqual(first_attempt[1], retry[1])
        self.assertIn('本轮允许的 source_turn 编号为 ["first"]', retry[0]["content"])

    def test_sixth_turn_sends_four_prose_summaries_and_the_fifth_exchange_verbatim(self):
        turns = "ABCDEF"
        summaries = ["用户想给朋友写信。", "助手写了开头。", "用户想保留原话「先等等」。",
                     "两人还在商量落款。", "用户选好了落款。"]
        answers = []
        for index, turn in enumerate(turns):
            if index:
                answers.append(json.dumps({"summary": summaries[index - 1], "notes": [], "events": []}))
            answers.extend([json.dumps(empty_judgment()), "草稿", "回复 " + turn])
        with host_with_model_answers(answers) as (port, provider, store):
            for turn in turns:
                status, result = api(port, "/api/turn", {"request_id": turn, "message": "原文 " + turn})
                self.assertEqual(status, 200, result)
            judge, draft, _ = [request["messages"] for request in provider.requests[-3:]]
            window = json.loads(judge[1]["content"])
            self.assertEqual(window["summaries"], [
                {"summary": text, "source_turns": [turn]} for turn, text in zip("ABCD", summaries)
            ])
            self.assertEqual(window["latest"], {"request_id": "E", "message": "原文 E", "reply": "回复 E"})
            self.assertEqual(json.loads(draft[1]["content"])["短期总结"], summaries[:4])
            self.assertEqual(draft[2:], [{"role": "user", "content": "原文 E"},
                                         {"role": "assistant", "content": "回复 E"},
                                         {"role": "user", "content": "原文 F"}])
            latest_summary = next(r for r in store.records("short_term") if r["source_turn"] == "E")
            self.assertEqual(json.loads(latest_summary["content"])["summary"], summaries[4])
            self.assertFalse(provider.answers)

    def test_web_course_confirmation_and_published_basis(self):
        with tempfile.TemporaryDirectory() as tmp:
            moment = datetime(2026, 12, 3, tzinfo=timezone.utc)
            service = Conversation(Store(tmp), OfflineModel(), lambda: moment)
            link = "https://example.org/class?id=007&slot=B"
            with running(make_server("127.0.0.1", 0, service)) as port:
                def post(turn, message):
                    code, response = api(port, "/api/turn", {"request_id": turn, "message": message})
                    self.assertEqual(code, 200, response)
                    return response["reply"]
                post("sat", "我报名了周六拉坯课。")
                post("sun", "我报名了周日上釉课，编号 007，链接 " + link + "。")
                moment += timedelta(hours=13, seconds=1)
                post("hello", "你好")
                self.assertEqual(api(port, "/api/basis?turn=hello")[1]["events"], [])
                self.assertIn("还是", post("ask", "上次那门课的链接呢？"))
                self.assertIn(link, post("pick", "周日上釉那门"))
                status, basis = api(port, "/api/basis?turn=pick")
                self.assertEqual(status, 200)
                self.assertEqual(basis["events"][0]["notes"][0]["source_turn"], "sun")
                self.assertNotIn("draft", basis)
                self.assertEqual(api(port, "/api/basis?turn=unknown")[0], 404)
                self.assertEqual(api(port, "/api/proposals"), (200, {"proposals": []}))
                (Path(tmp) / "PERSONA.md").write_text("我关心一个人，就愿意替他想办法。", encoding="utf-8")
                post("rejection", "我复试落选了。")
                post("feedback", "你刚才一给建议，我就说不下去了。我其实还没讲完。")
                post("farewell", "和室友分别时，你刚才等我说完，我才想明白自己舍不得什么。")
                post("decision", "做决定时，你列出的选项帮到了我。")
                proposal, = api(port, "/api/proposals")[1]["proposals"]
                self.assertEqual([r["source_turn"] for r in proposal["limits"]], ["decision"])

    def test_http_handoff_compresses_overlong_response_and_uses_only_new_context(self):
        first = {"request_id": "evening", "message": "请记下虚构报名编号 007。"}
        summary = {"summary": "用户给了陶艺课的资料，尚未报名。", "notes": [{"value": "007", "source": "user"}],
                   "events": [{"title": "虚构报名编号", "quote": "虚构报名编号 007", "notes": ["007"], "major": None}]}
        resume = "用户正在考虑陶艺课，尚未报名。"
        model_server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureModelServer)
        model_server.requests = []
        first_plan = empty_judgment()
        first_plan["reference"].update(status="new", reason="收到报名资料")
        first_plan["events"] = [{**summary["events"][0], "summary": "用户给出报名资料",
                                 "speaker": "user", "experiencer": "user"}]
        model_server.answers = [json.dumps(first_plan), "已记录草稿", "已记下 007。", json.dumps(summary),
                                "陶" * 131, resume, json.dumps(empty_judgment()), "新草稿", "你在考虑陶艺课。"]
        with tempfile.TemporaryDirectory() as tmp, running(model_server) as model_port:
            folder = Path(tmp) / "陶艺"
            store = Store(folder)
            clock = datetime(2026, 12, 3, 8, tzinfo=timezone.utc)
            model = ChatModel(f"http://127.0.0.1:{model_port}/v1", "local-fixture")
            service = Conversation(store, model, lambda: clock)
            with running(make_server("127.0.0.1", 0, service)) as port:
                self.assertEqual(api(port, "/api/turn", first)[0], 200)
                clock += timedelta(hours=13, seconds=1)
                current = {"request_id": "morning", "message": "我们昨天聊到哪了？"}
                status, result = api(port, "/api/turn", current)
                self.assertEqual((status, result["reply"]), (200, "你在考虑陶艺课。"))
            self.assertFalse(model_server.answers)
            drafts = model_server.requests[-2]["messages"]
            self.assertEqual(len(drafts), 3)
            draft_data = json.loads(drafts[1]["content"])
            self.assertEqual((draft_data["人格名"], draft_data["接续摘要"]), ("陶艺", resume))
            self.assertNotIn("007", drafts[1]["content"])
            self.assertEqual(drafts[-1], {"role": "user", "content": current["message"]})
            self.assertEqual(store.handoffs(), [{"request_id": "morning", "source_turns": ["evening"],
                                                "summary": resume, "status": "classified"}])
            event, = store.events()
            self.assertEqual((event["tier"], event["user_turns"]), ("decay", ["evening"]))

    def test_model_failure_restart_retry_and_exact_previous_turn_context(self):
        model_server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureModelServer)
        summary = {"summary": "助手记下了用户给的虚构陶艺课编号。", "notes": [{"value": "007", "source": "user"}],
                   "events": [{"title": "虚构陶艺课", "quote": "虚构陶艺课编号 007", "notes": ["007"], "major": None}]}
        decision = json.dumps(empty_judgment())
        model_server.answers = [decision, "未公开草稿", 503, "已记下虚构编号 007。",
                                json.dumps(summary, ensure_ascii=False), decision, "007", "编号是 007。"]
        model_server.requests = []
        with tempfile.TemporaryDirectory() as tmp, running(model_server) as model_port:
            folder = Path(tmp) / "虚构演示"
            def new_host():
                model = ChatModel(f"http://127.0.0.1:{model_port}/v1", "fixture-only")
                return make_server("127.0.0.1", 0, Conversation(Store(folder), model))

            first = {"request_id": "first", "message": "虚构陶艺课编号 007"}
            with running(new_host()) as port:
                self.assertEqual(api(port, "/api/state")[1]["workspace"], folder.name)
                self.assertEqual(api(port, "/api/turn", first)[0], 503)
                _, state = api(port, "/api/state")
                self.assertIsNone(state["latest"])
                self.assertEqual(state["pending"]["request_id"], "first")
                self.assertNotIn("未公开草稿", str(state))
            with running(new_host()) as port:
                status, resumed = api(port, "/api/turn", first)
                self.assertEqual((status, resumed["reply"]), (200, "已记下虚构编号 007。"))
                self.assertEqual(api(port, "/api/turn", first)[1], resumed)
            with running(new_host()) as port:
                self.assertEqual(api(port, "/api/state")[1]["latest"], resumed)
                second = {"request_id": "second", "message": "刚才的编号是什么？"}
                self.assertEqual(api(port, "/api/turn", second)[1]["reply"], "编号是 007。")
            self.assertEqual(len(model_server.requests), 8)
            first_check, retry_check = model_server.requests[2:4]
            self.assertEqual(first_check, retry_check)
            history = model_server.requests[6]["messages"]
            self.assertEqual([item["content"] for item in history[-3:]],
                             [first["message"], resumed["reply"], second["message"]])
            notes = Store(folder).records("notes")
            self.assertEqual([(note["content"], note["source_turn"]) for note in notes],
                             [("007", "first")])
            self.assertFalse(model_server.answers)

    def test_invalid_input_does_not_reserve_a_turn(self):
        with tempfile.TemporaryDirectory() as folder:
            service = Conversation(Store(folder), None)
            for request_id, message in [("x", " "), ("../x", "007"), ("x", "a" * 16001),
                                        ("x", "\udfff"), (None, "007")]:
                with self.subTest(identifier=request_id), self.assertRaises(ValueError):
                    service.send(request_id, message)
            self.assertIsNone(service.store.pending())
            self.assertEqual(service.store.operations(), [])
