"""HTTP integration checks with an explicitly simulated conversation service."""

import http.client
import json
import threading
import unittest
from unittest.mock import Mock

from moss.errors import ConflictError, ModelError
from moss.web import MAX_BODY_BYTES, make_server


class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service = Mock()
        cls.server = make_server("127.0.0.1", 0, cls.service)
        cls.host, cls.port = cls.server.server_address
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(2)

    def setUp(self):
        self.service.reset_mock(side_effect=True, return_value=True)
        self.payload = {"request_id": "t-1", "message": " 编号是 007。 "}
        self.body = json.dumps(self.payload, ensure_ascii=False).encode()
        self.headers = {"Content-Type": "application/json",
                        "Origin": f"http://{self.host}:{self.port}"}

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=3)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            return response.status, response.headers, response.read()
        finally:
            conn.close()

    def test_static_routes_and_unknown_path(self):
        for path, mime in [("/", "text/html"), ("/app.css", "text/css"),
                           ("/app.js", "text/javascript")]:
            with self.subTest(path=path):
                status, headers, body = self.request("GET", path)
                self.assertEqual(200, status)
                self.assertTrue(len(body) > 0)
                self.assertEqual(mime, headers.get_content_type())
                self.assertEqual("no-store", headers["Cache-Control"])
        self.assertEqual(404, self.request("GET", "/missing")[0])

    def test_state_and_completed_reply(self):
        turn = {**self.payload, "reply": "已记录 007。"}
        state = {"workspace": "虚构演示", "mode": "离线演示 · 测试替身",
                 "latest": turn, "pending": None}
        self.service.state.return_value = state
        self.service.send.return_value = turn
        status, _, body = self.request("POST", "/api/turn", self.body, self.headers)
        self.assertEqual(200, status)
        self.assertEqual(turn, json.loads(body))
        self.service.send.assert_called_once_with("t-1", " 编号是 007。 ")
        status, _, body = self.request("GET", "/api/state")
        self.assertEqual(200, status)
        self.assertEqual(state, json.loads(body))

    def test_failed_turn_and_retry_with_same_id(self):
        turn = {**self.payload, "reply": "重试成功"}
        self.service.send.side_effect = [ModelError("模型超时"), turn]
        self.service.state.return_value = {"workspace": "演示", "mode": "离线",
                                           "latest": None, "pending": self.payload}
        status, _, body = self.request("POST", "/api/turn", self.body, self.headers)
        self.assertEqual((503, {"error": "模型超时"}), (status, json.loads(body)))
        _, _, body = self.request("GET", "/api/state")
        self.assertEqual(self.payload, json.loads(body)["pending"])
        status, _, body = self.request("POST", "/api/turn", self.body, self.headers)
        self.assertEqual((200, turn), (status, json.loads(body)))
        self.assertEqual(*self.service.send.call_args_list)

    def test_status_and_generic_error(self):
        for error, code in [(ConflictError("冲突"), 409), (ValueError("消息无效"), 400),
                            (RuntimeError("internal details"), 500)]:
            with self.subTest(code=code):
                self.service.send.side_effect = error
                status, _, body = self.request("POST", "/api/turn", self.body, self.headers)
                self.assertEqual(code, status)
                self.assertIn("error", json.loads(body))
                self.assertNotIn(b"internal details", body)

    def test_bad_input_stops_before_host(self):
        for body in [b"{}", b"[]", b"{", b"null", b"\xff",
                     b'{"request_id": 12, "message": "hello"}',
                     b'{"request_id": "a", "message": "  "}',
                     br'{"request_id":"a","message":"\ud800"}']:
            with self.subTest(body=body):
                self.assertEqual(400, self.request("POST", "/api/turn", body, self.headers)[0])
        self.assertEqual(415, self.request("POST", "/api/turn", self.body)[0])
        headers = {**self.headers, "Content-Length": str(MAX_BODY_BYTES + 1)}
        self.assertEqual(413, self.request("POST", "/api/turn", self.body, headers)[0])
        self.service.send.assert_not_called()

    def test_bind_host_and_origin_are_local(self):
        with self.assertRaises(ValueError):
            make_server("0.0.0.0", 0, self.service)
        self.assertEqual(403, self.request("GET", "/api/state", headers={"Host": "other.example"})[0])
        other_origin = {**self.headers, "Origin": "https://other.example"}
        self.assertEqual(403, self.request("POST", "/api/turn", self.body, other_origin)[0])
        self.service.state.assert_not_called()
        self.service.send.assert_not_called()

    def test_history_requires_current_instance_and_valid_cursor(self):
        page = {"turns": [{**self.payload, "reply": "完整回复", "model_mode": "离线",
                           "committed_at": "2026-12-03T00:00:00.000000+00:00"}], "next_before": 5}
        self.service.state.return_value = {"workspace": "演示"}
        self.service.store.history.return_value = page
        _, headers, _ = self.request("GET", "/api/state")
        current = {**self.headers, "X-MOSS-Instance": headers["X-MOSS-Instance"]}
        self.assertEqual(409, self.request("GET", "/api/history")[0])
        stale = {**current, "X-MOSS-Instance": "old-server"}
        self.assertEqual(409, self.request("GET", "/api/history", headers=stale)[0])
        for query in ("before=", "before=0", "before=-1", "before=2&before=1", "limit=0",
                      "before=9223372036854775808"):
            with self.subTest(query=query):
                self.assertEqual(400, self.request("GET", "/api/history?" + query, headers=current)[0])
        self.service.store.history.assert_not_called()
        status, headers, body = self.request("GET", "/api/history", headers=current)
        self.assertEqual((200, "no-store", page), (status, headers["Cache-Control"], json.loads(body)))
        self.service.store.history.assert_called_once_with(before=None)
        self.service.store.history.reset_mock()
        self.assertEqual(200, self.request("GET", "/api/history?before=5", headers=current)[0])
        self.service.store.history.assert_called_once_with(before=5)
        self.service.send.assert_not_called()

    def test_old_tab_cannot_send_to_replacement_server(self):
        self.service.state.return_value = {"workspace": "second"}
        _, headers, _ = self.request("GET", "/api/state")
        current = headers["X-MOSS-Instance"]
        self.assertTrue(current)
        stale_headers = {**self.headers, "X-MOSS-Instance": "previous-server"}
        self.assertEqual(409, self.request("POST", "/api/turn", self.body, stale_headers)[0])
        for resource in ("/api/basis?turn=first", "/api/proposals"):
            self.assertEqual(409, self.request("GET", resource, headers=stale_headers)[0])
        self.service.send.assert_not_called()
        self.service.send.return_value = {**self.payload, "reply": "已接收"}
        current_headers = {**self.headers, "X-MOSS-Instance": current}
        self.assertEqual(200, self.request("POST", "/api/turn", self.body, current_headers)[0])
