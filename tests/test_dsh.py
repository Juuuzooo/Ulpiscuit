"""Opt-in real DSH integration against an in-process SSE model stub."""

import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from tempfile import TemporaryDirectory
from unittest.mock import patch

from moss.dsh import DshModel
from moss.judgment import empty_judgment
from moss.service import Conversation
from moss.storage import Store
from test_host import running


class StreamingModelStub(BaseHTTPRequestHandler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, data))
        if not self.server.answers:
            self.send_error(400)
            return
        reply = self.server.answers.pop(0)
        events = [
            {"type": "message_start", "message": {"id": "fixture", "type": "message",
             "role": "assistant", "model": data["model"], "content": [],
             "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 5, "output_tokens": 0}}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": reply}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
             "usage": {"output_tokens": 3}},
            {"type": "message_stop"},
        ]
        body = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


@unittest.skipUnless(os.getenv("ULPISCUIT_TEST_DSH") == "1", "requires the optional official DSH runtime")
class HarnessIntegrationTests(unittest.TestCase):
    def test_entire_round_and_handoff_use_dsh_with_no_tools_or_prior_sessions(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), StreamingModelStub)
        server.requests = []
        judgment = json.dumps(empty_judgment(), ensure_ascii=False)
        summary = json.dumps({"subject": "用户", "event": "打招呼", "outcome": "已回应",
                              "important": False, "notes": [], "events": []}, ensure_ascii=False)
        server.answers = [judgment, "你好，草稿。", "你好。", summary, "上一轮互相问候。",
                          judgment, "欢迎回来，草稿。", "欢迎回来。"]
        with running(server) as port, TemporaryDirectory() as folder, patch.dict(os.environ, {
            "DEEPSEEK_API_KEY": "fixture-key",
            "DEEPSEEK_BASE_URL": f"http://127.0.0.1:{port}/v1",
            "MOSS_DSH_MODEL": "deepseek-v4-flash",
        }):
            clock = datetime(2026, 12, 3, tzinfo=timezone.utc)
            service = Conversation(Store(folder), DshModel.from_env(), lambda: clock)
            self.assertEqual(service.send("first", "你好")["reply"], "你好。")
            clock += timedelta(hours=14)
            self.assertEqual(service.send("second", "好久不见")["reply"], "欢迎回来。")
        self.assertFalse(server.answers)
        self.assertEqual(len(server.requests), 8)
        for path, payload in server.requests:
            self.assertTrue(path.endswith("/v1/messages"), path)
            self.assertTrue(payload["stream"])
            self.assertFalse(payload.get("tools"))
            self.assertTrue(payload.get("system"))
            self.assertEqual([entry["role"] for entry in payload["messages"]], ["user"])
