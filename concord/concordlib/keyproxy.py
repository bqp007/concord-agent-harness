"""The key proxy of a pi run: pi's OpenCode providers reach the model through a loopback HTTP server that adds the
OpenCode key itself, so the key enters neither the executor's environment nor a file the executor can read.

build_command (executors.py) puts it in front of the sandboxed pi command:
    python3 -I -B keyproxy.py --models PATH --upstream URL --key-file PATH --port N -- COMMAND...
It reads the key (the key file's text without whitespace, else OPENCODE_API_KEY of its own environment), listens on
127.0.0.1:N (0: a free port), points the OpenCode providers of the models.json at PATH at itself with a per-run token
for their key, and becomes COMMAND (exec) with OPENCODE_API_KEY removed from its environment, while a forked child
serves the proxy until COMMAND is gone. COMMAND so keeps the pid that the dispatcher launched and records as the
executor, and the run shows its executor running exactly while COMMAND runs. The proxy runs outside the sandbox and in
the executor's process group, so the cleanup of run_process (the end, the wall limit, the watchdog, an interrupt and
--abort's SIGTERM) ends it with the executor.

It forwards a request only to the upstream origin, only under a provider's API base, and only when the request carries
the token, which it replaces with the key: it relays nothing to another host or path, and a local process without
the token cannot use the key through it. The token sits in the run's scratch models.json, which the executor (and any
process of the same account) can read: the proxy keeps the key itself out of reach, not the model calls it pays for.
Python's standard library only."""
import argparse
import http.client
import http.server
import json
import os
import re
import secrets
import socketserver
import ssl
import sys
import threading
import time
import urllib.parse
from pathlib import Path

UPSTREAM = "https://opencode.ai"
# pi's OpenCode providers and their API base on the upstream. pi gives every model of a provider the provider's
# baseUrl from models.json, so one root serves both API forms: the OpenAI ones, whose catalog base ends in /v1 (pi then
# asks for /chat/completions or /responses), and the Anthropic one, whose base does not (its SDK asks for /v1/messages).
PROVIDERS = {"opencode-go": "/zen/go", "opencode": "/zen"}
KEY_HEADERS = {"authorization", "x-api-key", "x-goog-api-key"}
DROP_HEADERS = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "proxy-connection", "te",
                "trailer", "transfer-encoding", "upgrade", "host", "content-length"}
ENCODED = re.compile(r"%(2e|2f|5c)|\\", re.I)    # an encoded dot, slash or backslash could step out of the API base
TIMEOUT_S = 600              # one read or write on the upstream connection; the run's wall limit bounds the whole call
PARENT_POLL_S = 0.2          # how often the proxy's process looks whether COMMAND is still its parent
CHUNK = 64 * 1024


def upstream_path(target):
    """The upstream path for a request target `/<provider>/<path>[?query]`, or None when the target leaves the
    provider's API base: an absolute URL (another host), an unknown provider, an empty, `.` or `..` segment, or an
    encoded dot, slash or backslash. A path that does not start with v1/ gets it (the OpenAI forms)."""
    route, sep, query = target.partition("?")
    provider, _, rest = route[1:].partition("/") if route.startswith("/") else ("", "", "")
    segments = rest.split("/")
    if provider not in PROVIDERS or any(s in ("", ".", "..") for s in segments) or ENCODED.search(route):
        return None
    if segments[0] != "v1":
        segments.insert(0, "v1")
    return PROVIDERS[provider] + "/" + "/".join(segments) + sep + query


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "concord-key-proxy"

    def log_message(self, format, *args):        # silent: the executor's log is not the proxy's
        pass

    def refuse(self, code, why):
        body = f"concord key proxy: {why}\n".encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def do_CONNECT(self):
        self.refuse(405, "no tunnels: only the OpenCode model API is reachable here")

    def forward(self):
        proxy = self.server.proxy
        path = upstream_path(self.path)
        if path is None:
            return self.refuse(403, "only the OpenCode model API is reachable here")
        headers, keyed = [], False
        for name, value in self.headers.items():
            low = name.lower()
            if low in DROP_HEADERS:
                continue
            if low in KEY_HEADERS:
                if proxy.token not in value:
                    continue                     # a credential the proxy did not issue is not passed on
                value, keyed = value.replace(proxy.token, proxy.key), True
            headers.append((name, value))
        if not keyed:
            return self.refuse(401, "the request carries no key of this run")
        if self.headers.get("Transfer-Encoding"):
            return self.refuse(411, "a request body needs a Content-Length")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0:
            return self.refuse(400, "a bad Content-Length")
        body = self.rfile.read(length) if length else None
        conn = proxy.connect()
        try:
            conn.putrequest(self.command, path, skip_accept_encoding=True)      # Host: the upstream's
            for name, value in headers:
                conn.putheader(name, value)
            if body is not None:
                conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(body)
            resp = conn.getresponse()
        except (OSError, http.client.HTTPException) as exc:
            conn.close()
            return self.refuse(502, f"the model endpoint did not answer ({exc.__class__.__name__})")
        try:
            self.relay(resp)
        finally:
            conn.close()

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = forward

    def relay(self, resp):
        """Pass the upstream's answer on as it arrives: each piece is sent at once (the socket writer does not
        buffer), so a streamed answer reaches the executor chunk by chunk."""
        bodiless = self.command == "HEAD" or resp.status in (204, 304) or resp.status < 200
        length = resp.getheader("Content-Length")
        chunked = not bodiless and (resp.chunked or length is None)
        self.send_response_only(resp.status, resp.reason)
        for name, value in resp.getheaders():
            if name.lower() not in DROP_HEADERS:
                self.send_header(name, value)
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
        elif length is not None:
            self.send_header("Content-Length", length)
        self.end_headers()
        if bodiless:
            return
        try:
            while piece := resp.read1(CHUNK):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece) if chunked else piece)
            if chunked:
                self.wfile.write(b"0\r\n\r\n")
        except (OSError, http.client.HTTPException):
            self.close_connection = True          # a cut answer stays cut: the executor sees the transport error


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):                        # HTTPServer.server_bind looks the address up by name, which can stall
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class KeyProxy:
    """One run's proxy: listening from construction, serving in a daemon thread from start() until stop()."""

    def __init__(self, key, upstream=UPSTREAM, port=0):
        parts = urllib.parse.urlsplit(upstream)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.path.strip("/") or parts.query:
            raise ValueError(f"the upstream must be an origin such as {UPSTREAM}, not {upstream!r}")
        self.key, self.token = key, "concord-proxy-" + secrets.token_urlsafe(24)
        self.scheme, self.host, self.upstream_port = parts.scheme, parts.hostname, parts.port
        self.server = Server(("127.0.0.1", port), Handler)
        self.server.proxy = self
        self.thread = threading.Thread(target=self.server.serve_forever, name="concord-key-proxy", daemon=True)

    @property
    def port(self):
        return self.server.server_address[1]

    def base_url(self, provider):
        return f"http://127.0.0.1:{self.port}/{provider}"

    def connect(self):
        if self.scheme == "https":
            return http.client.HTTPSConnection(self.host, self.upstream_port, timeout=TIMEOUT_S,
                                               context=ssl.create_default_context())
        return http.client.HTTPConnection(self.host, self.upstream_port, timeout=TIMEOUT_S)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        if self.thread.is_alive():                # shutdown() waits for serve_forever, which must have started
            self.server.shutdown()
        self.server.server_close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()


def point_models(path, proxy):
    """Point pi's OpenCode providers in the models.json at `path` at the proxy, each with the token for its key. A
    model's own baseUrl in those providers goes, so that every model of theirs takes the proxy's; the rest of the
    file stays as it was. A file that holds no JSON object raises ValueError."""
    path = Path(path)
    data = json.loads(path.read_text()) if path.exists() else {}
    if not isinstance(data, dict) or not isinstance(data.setdefault("providers", {}), dict):
        raise ValueError(f"{path} holds no JSON object with a providers object")
    for name in PROVIDERS:
        entry = data["providers"].setdefault(name, {})
        if not isinstance(entry, dict):
            raise ValueError(f"{path}: the {name} provider is not a JSON object")
        entry.update(baseUrl=proxy.base_url(name), apiKey=proxy.token)
        for model in entry.get("models") or []:
            if isinstance(model, dict):
                model.pop("baseUrl", None)
    path.write_text(json.dumps(data, indent=2) + "\n")


def read_key(key_file, env):
    """The key: the key file's text without whitespace (a wrapped paste holds some), else OPENCODE_API_KEY's."""
    if key_file and Path(key_file).is_file():
        return "".join(Path(key_file).read_text().split())
    return "".join(env.get("OPENCODE_API_KEY", "").split())


def fail(why):
    print(f"concord key proxy: {why}", file=sys.stderr)
    return 2


def serve_until_gone(proxy, parent):
    """The proxy's side of the fork in main: serve until COMMAND, the parent process that became it, is gone, then
    exit. An orphan's parent pid changes, so polling it notices the end of COMMAND without COMMAND's cooperation."""
    def watch():
        while os.getppid() == parent:
            time.sleep(PARENT_POLL_S)
        os._exit(0)

    threading.Thread(target=watch, name="concord-key-proxy-watch", daemon=True).start()
    try:
        proxy.server.serve_forever()
    finally:
        os._exit(0)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="keyproxy.py", description="Run COMMAND with pi's OpenCode providers "
                                     "behind a loopback proxy that adds the OpenCode key.")
    parser.add_argument("--models", required=True, help="the models.json of pi's agent folder")
    parser.add_argument("--upstream", default=UPSTREAM, help=f"the origin of the model API (default {UPSTREAM})")
    parser.add_argument("--key-file", help="the file that holds the key; without it, OPENCODE_API_KEY")
    parser.add_argument("--port", type=int, default=0, help="the port on 127.0.0.1 (default 0: a free one)")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- COMMAND...")
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("no COMMAND after --")
    env = dict(os.environ)
    key = read_key(args.key_file, env)
    env.pop("OPENCODE_API_KEY", None)
    if not key:
        return fail("no OpenCode key: neither the key file nor OPENCODE_API_KEY holds one")
    try:
        proxy = KeyProxy(key, args.upstream, args.port)
    except ValueError as exc:
        return fail(str(exc))
    except OSError as exc:
        return fail(f"cannot listen on 127.0.0.1:{args.port} ({exc}); a sandbox that refuses local port binding "
                    "stops the key proxy (allow local binding there, or set pi.key_proxy = no in executors.conf)")
    try:
        point_models(args.models, proxy)
    except (OSError, ValueError) as exc:
        proxy.server.server_close()
        return fail(f"cannot point pi's models.json at the proxy: {exc}")
    # The socket listens already, so COMMAND's first call waits in its backlog until the child serves it. No thread runs
    # before the fork.
    parent = os.getpid()
    try:
        child = os.fork()
    except OSError as exc:
        proxy.server.server_close()
        return fail(f"cannot start the proxy's process ({exc})")
    if child == 0:
        serve_until_gone(proxy, parent)
    proxy.server.server_close()               # the child's copy of the socket serves; COMMAND holds none
    try:
        os.execvpe(command[0], command, env)
    except OSError as exc:
        return fail(f"cannot run {Path(command[0]).name}: {exc}")


if __name__ == "__main__":
    sys.exit(main())
