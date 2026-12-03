"""Local HTTP interface for one already-opened Ulpiscuit workspace."""

import ipaddress
import json
import re
import secrets
import socket
from urllib.parse import parse_qs, urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .errors import ConflictError, ModelError


ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
MAX_BODY_BYTES = 256 * 1024


class LocalHandler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, format, *args):
        # Request URLs can contain private text. Turn auditing belongs to the host.
        pass

    def _respond(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-MOSS-Instance", self.server.instance_id)
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._respond(status, body, "application/json; charset=utf-8")

    def _local_request(self):
        hosts = self.headers.get_all("Host", [])
        origins = self.headers.get_all("Origin", [])
        if len(hosts) == 1 and hosts[0].lower() in self.server.authorities:
            if not origins or origins == ["http://" + hosts[0].lower()]:
                return True
        self._json(403, {"error": "请通过本机工作区地址访问。"})
        return False

    def do_GET(self):
        if not self._local_request():
            return
        path = self.path.partition("?")[0]
        if path in ("/api/basis", "/api/proposals") and not self._current_instance():
            return
        if path == "/api/state":
            try:
                state = self.server.service.state()
            except Exception:
                self._json(500, {"error": "工作区读取失败，请重试。"})
                return
            self._json(200, state)
        elif path == "/api/proposals":
            self._json(200, {"proposals": self.server.service.store.proposals()})
        elif path == "/api/history":
            if self._current_instance(required=True):
                self._history()
        elif path == "/api/basis":
            request_ids = parse_qs(urlsplit(self.path).query).get("turn", [])
            if len(request_ids) != 1:
                self._json(400, {"error": "请指定一个已发布的轮次。"})
                return
            basis = self.server.service.store.turn_basis(request_ids[0])
            if basis is None:
                self._json(404, {"error": "这轮没有已保存的记忆依据。"})
            else:
                self._json(200, basis)
        elif path in ASSETS:
            filename, content_type = ASSETS[path]
            body = Path(__file__).with_name("static").joinpath(filename).read_bytes()
            self._respond(200, body, content_type)
        else:
            self._json(404, {"error": "页面不存在。"})

    def _history(self):
        params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        before = None
        if params:
            values = params.get("before", [])
            if (set(params) != {"before"} or len(values) != 1
                    or not re.fullmatch(r"[1-9][0-9]{0,18}", values[0])
                    or int(values[0]) > 2**63 - 1):
                self._json(400, {"error": "历史对话分页位置无效，请重新打开历史。"})
                return
            before = int(values[0])
        try:
            history = self.server.service.store.history(before=before)
        except Exception:
            self._json(500, {"error": "历史对话读取失败，请重试。"})
        else:
            self._json(200, history)

    def do_POST(self):
        if not self._local_request():
            return
        if self.path != "/api/turn":
            self._json(404, {"error": "接口不存在。"})
            return
        if not self._current_instance():
            return
        if self.headers.get_content_type() != "application/json":
            self._json(415, {"error": "请提交 JSON 格式的消息。"})
            return
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
            self._json(400, {"error": "请求长度无效。"})
            return
        if len(lengths[0]) > 8 or int(lengths[0]) > MAX_BODY_BYTES:
            self._json(413, {"error": "消息过长，请缩短后再发送。"})
            return
        try:
            data = json.loads(self.rfile.read(int(lengths[0])).decode("utf-8"))
            if not isinstance(data, dict) or set(data) != {"request_id", "message"}:
                raise ValueError
            if not all(isinstance(value, str) and value.strip() for value in data.values()):
                raise ValueError
            # JSON escape sequences can encode isolated UTF-16 surrogates.
            for value in data.values():
                value.encode("utf-8")
        except (ValueError, RecursionError):
            self._json(400, {"error": "消息或轮次编号无效。"})
            return
        try:
            result = self.server.service.send(data["request_id"], data["message"])
        except ConflictError as exc:
            self._json(409, {"error": str(exc)})
        except ModelError as exc:
            self._json(503, {"error": str(exc)})
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
        except Exception:
            self._json(500, {"error": "处理失败，请检查本地服务后重试。"})
        else:
            self._json(200, result)

    def _current_instance(self, *, required=False):
        instance = self.headers.get("X-MOSS-Instance")
        if instance == self.server.instance_id or (instance is None and not required):
            return True
        self._json(409, {"error": "服务已重新启动。请重新连接并核对当前工作区。"})
        return False


def make_server(host, port, service):
    """Bind to a loopback address and serve the supplied workspace only."""
    ip = ipaddress.ip_address("127.0.0.1" if host == "localhost" else host)
    if not ip.is_loopback:
        raise ValueError("工作区服务需绑定本机回环地址。")

    class LocalServer(ThreadingHTTPServer):
        address_family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET

    server = LocalServer((str(ip), port), LocalHandler)
    server.service = service
    server.instance_id = secrets.token_hex(16)
    port = server.server_address[1]
    names = {"localhost", f"[{ip}]" if ip.version == 6 else str(ip)}
    server.authorities = {f"{name}:{port}" for name in names}
    if port == 80:
        server.authorities.update(names)
    return server
