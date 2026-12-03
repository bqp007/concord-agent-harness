"""The loopback server: pairing, the session cookie, the Host and Origin checks and the security headers."""
import hmac
import json
import re
import secrets
import threading
import traceback
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, Optional

from .html import CSP


WRITE_HEADER = "X-Concord-Govern"
WRITE_LIMIT = 1024 * 1024      # bytes of a write request's body the server reads at most
SECURITY_HEADERS = (("Content-Security-Policy", CSP), ("X-Content-Type-Options", "nosniff"),
                    ("Referrer-Policy", "no-referrer"), ("Cache-Control", "no-store"), ("X-Frame-Options", "DENY"))
PAIR_PATH = re.compile(r"/pair/([A-Za-z0-9_-]{1,128})")


@dataclass
class Response:
    status: int
    content_type: str = "text/plain; charset=utf-8"
    body: bytes = b""
    headers: Dict[str, str] = field(default_factory=dict)


def text_response(status: int, text: str, headers: Optional[Dict[str, str]] = None) -> Response:
    return Response(status, "text/plain; charset=utf-8", (text + "\n").encode("utf-8"), dict(headers or {}))


class GovernServer(ThreadingHTTPServer):
    """The loopback server: it binds 127.0.0.1:port (0: the system picks one), makes one pairing code, and keeps the
    session tokens it issued. Paired GET requests go to app.get(path) -> Response."""
    daemon_threads = True

    def __init__(self, port: int, app):
        self.app = app
        self.code = secrets.token_urlsafe(24)
        self.code_used = False
        self.sessions: List[str] = []
        self.guard = threading.Lock()
        super().__init__(("127.0.0.1", port), Handler)
        self.port = self.server_address[1]
        self.hosts = frozenset(("127.0.0.1:%d" % self.port, "localhost:%d" % self.port))
        self.origins = frozenset("http://" + host for host in self.hosts)
        self.cookie = "govern_%d" % self.port

    def pairing_url(self) -> str:
        return "http://127.0.0.1:%d/pair/%s" % (self.port, self.code)

    def redeem(self, code: str) -> Optional[str]:
        """A new session token for the pairing code, once; None for a wrong or used code."""
        with self.guard:
            if self.code_used or not hmac.compare_digest(code.encode(), self.code.encode()):
                return None
            self.code_used = True
            token = secrets.token_urlsafe(32)
            self.sessions.append(token)
            return token

    def paired(self, cookie_header: str) -> bool:
        token = None
        for part in (cookie_header or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == self.cookie:
                token = value
        if not token:
            return False
        with self.guard:
            return any(hmac.compare_digest(token.encode(), s.encode()) for s in self.sessions)


class Handler(BaseHTTPRequestHandler):
    """Every response carries SECURITY_HEADERS. Order for GET: the Host header must be one of the server's own
    (DNS rebinding), then /pair/<code> (the one route without a session; it serves no task data), then the paired
    session, then app.get(path). Any other method is a write: it needs the Host check, the paired session, the
    X-Concord-Govern: 1 header and the server's own Origin (403 otherwise). Adding routes: a read route goes in the
    app's get(path) -> Response; a write route (step B's POST /tasks/T/decisions) is the app's optional
    write(method, path, body) -> Response, which the handler calls only once every check above has passed, with the
    path without its query and the body (at most WRITE_LIMIT bytes, by Content-Length; 413 beyond, 400 for a
    Content-Length that is not a number). An app without write (A2's) answers 405 to every write."""
    server_version = "govern"
    sys_version = ""

    def log_message(self, format, *args):     # quiet: the owner's terminal shows the pairing URL, not a request log
        pass

    def end_headers(self):
        for name, value in SECURITY_HEADERS:
            self.send_header(name, value)
        super().end_headers()

    def _send(self, resp: Response) -> None:
        self.send_response(resp.status)
        self.send_header("Content-Type", resp.content_type)
        self.send_header("Content-Length", str(len(resp.body)))
        for name, value in resp.headers.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(resp.body)

    def _host_ok(self) -> bool:
        hosts = self.headers.get_all("Host") or []
        return len(hosts) == 1 and hosts[0] in self.server.hosts

    def do_GET(self):
        if not self._host_ok():
            return self._send(text_response(403, "refused: the Host header is not this server's"))
        if not self.path.startswith("/"):
            return self._send(text_response(400, "bad request target"))
        path = self.path.split("?", 1)[0]
        pairing = PAIR_PATH.fullmatch(path)
        if pairing:
            token = self.server.redeem(pairing.group(1))
            if token is None:
                return self._send(text_response(403, "refused: this pairing code is wrong or was used"))
            return self._send(text_response(303, "paired", {
                "Location": "/", "Set-Cookie": "%s=%s; Path=/; HttpOnly; SameSite=Strict" % (self.server.cookie, token)}))
        if not self.server.paired(self.headers.get("Cookie", "")):
            return self._send(text_response(403, "refused: this browser is not paired; open the pairing URL the "
                                                 "server printed in the owner's terminal"))
        try:
            resp = self.server.app.get(path)
        except Exception:
            traceback.print_exc()
            resp = text_response(500, "internal error")
        self._send(resp)

    def _write(self):
        if not self._host_ok():
            return self._send(text_response(403, "refused: the Host header is not this server's"))
        if (not self.server.paired(self.headers.get("Cookie", "")) or self.headers.get(WRITE_HEADER) != "1"
                or self.headers.get("Origin") not in self.server.origins):
            return self._send(text_response(403, "refused: a write needs the paired session, the %s header and this "
                                                 "server's Origin" % WRITE_HEADER))
        write = getattr(self.server.app, "write", None)
        if write is None:
            return self._send(text_response(405, "the live view has no write route", {"Allow": "GET"}))
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return self._send(text_response(400, "bad Content-Length"))
        if length < 0 or length > WRITE_LIMIT:
            return self._send(text_response(413, "the request body is larger than %d bytes" % WRITE_LIMIT))
        body = self.rfile.read(length) if length else b""
        try:
            resp = write(self.command, self.path.split("?", 1)[0], body)
        except Exception:
            traceback.print_exc()
            resp = text_response(500, "internal error")
        self._send(resp)

    do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = _write


def json_response(status: int, obj: dict, headers: Optional[Dict[str, str]] = None) -> Response:
    return Response(status, "application/json; charset=utf-8", json.dumps(obj, sort_keys=True).encode("utf-8"),
                    dict(headers or {}))
