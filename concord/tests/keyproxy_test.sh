#!/bin/bash
# The key proxy of a pi run on an OpenCode model (concordlib/keyproxy.py): the OpenCode key stays out of pi's environment
# and files, and a loopback proxy adds it to pi's model calls. A fake key, a fake upstream on 127.0.0.1 and a fake pi;
# no network, no real key file.
# U = units with no socket: the path rules, models.json, the key, build_command's command and environment, the profile.
# P = the proxy itself: what reaches the upstream, what it refuses, streaming, stop. R = runs through the dispatcher:
# pi's environment and files, the key on the upstream, the proxy gone after the run and after --abort. P and R need
# local port binding, which a sandbox can refuse (they SKIP there). F = the profile blocks (sandbox-exec must apply, so
# F SKIPs under a nested Seatbelt such as Claude Code's): the key file unreadable, pi.egress = proxy.
# Run: bash ~/.claude/concord/tests/keyproxy_test.sh [U P R F]   (exit 0 = every selected check passed)
. "$(dirname "$0")/lib.sh"; sections "U P R F" "$@"; fixture '*.sb'
export TMPDIR="$T/tmp"; mkdir -p "$TMPDIR"           # pi's scratch folders and the fake pi's notes stay inside $T
KEY=fake-key-7Q9; ENVKEY=fake-env-5W2
mkdir -p "$HOME/.config/concord-keys" "$HOME/.pi/agent"; printf 'fake-key-\n  7Q9 \n' > "$HOME/.config/concord-keys/opencode.key"   # a wrapped paste
for f in models.json models-store.json settings.json; do printf '{}\n' > "$HOME/.pi/agent/$f"; done
gitrepo "$R" 'printf "x = 1\n" > a.py'
printf '# Plan\n## Phase 1 - change a\nExecutor: deepseek-flash\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n' > "$R/PLAN_K.md"
approve PLAN_K.md "$R"
skip=0; skp(){ skip=$((skip+1)); echo "  SKIP $1"; }
CANBIND=yes; python3 -I -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(1)' 2> /dev/null || CANBIND=no
SBX=no; sandbox-exec -p '(version 1)(allow default)' /usr/bin/true > /dev/null 2>&1 && SBX=yes
portstate(){ python3 -I -c 'import socket, sys
try:
    socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=2).close(); print("open")
except OSError:
    print("closed")' "$1"; }
agentdir(){ echo "$(dirname "$(readlink "$RUNS/$1/pi")")/agent"; }                       # RUN: pi's agent folder
mport(){ mj "$(agentdir "$1")/models.json" "m['providers']['opencode-go']['baseUrl'].split(':')[2].split('/')[0]"; }   # RUN

if sel U; then echo "== U. units: the path rules, models.json, the key, the command and environment, the profile"
unit "U.1 a target maps into its provider's API base (both API forms); another host, provider, dot segment or encoded step is refused" <<'PY'
from concordlib.keyproxy import upstream_path as up
want = {"/opencode-go/chat/completions": "/zen/go/v1/chat/completions", "/opencode-go/v1/messages": "/zen/go/v1/messages",
        "/opencode/responses?x=1": "/zen/v1/responses?x=1", "/opencode/models/g:streamGenerateContent?alt=sse":
        "/zen/v1/models/g:streamGenerateContent?alt=sse"}
refused = ["http://evil.example/opencode-go/chat/completions", "/other/chat/completions", "/opencode-go/../x",
           "/opencode-go/%2e%2e/x", "/opencode-go/a%2Fb", "/opencode-go/a%5cb", "/opencode-go/a\\b", "/opencode-go",
           "/opencode-go/", "/opencode-go/chat//x", "/opencode-go/./x"]
assert all(up(k) == v for k, v in want.items()), {k: up(k) for k in want}
assert all(up(k) is None for k in refused), {k: up(k) for k in refused if up(k) is not None}
PY
unit "U.2 models.json: the OpenCode providers point at the proxy with the token, lose their models' own baseUrl, and the rest stays" "$T" <<'PY'
import json, pathlib, sys, types
from concordlib.keyproxy import point_models
p = pathlib.Path(sys.argv[1]) / "models-unit.json"
p.write_text(json.dumps({"providers": {"opencode-go": {"apiKey": "$OPENCODE_API_KEY", "models": [
    {"id": "m1", "api": "openai-completions", "baseUrl": "https://opencode.ai/zen/go/v1"}]},
    "ollama": {"baseUrl": "http://localhost:11434/v1", "apiKey": "ollama"}}}))
proxy = types.SimpleNamespace(token="concord-proxy-T", base_url=lambda name: f"http://127.0.0.1:9/{name}")
point_models(p, proxy)
d = json.loads(p.read_text())["providers"]
assert d["opencode-go"]["baseUrl"] == "http://127.0.0.1:9/opencode-go" and d["opencode-go"]["apiKey"] == "concord-proxy-T", d
assert d["opencode"] == {"baseUrl": "http://127.0.0.1:9/opencode", "apiKey": "concord-proxy-T"}, d
assert d["opencode-go"]["models"] == [{"id": "m1", "api": "openai-completions"}], d
assert d["ollama"] == {"baseUrl": "http://localhost:11434/v1", "apiKey": "ollama"}, d
p.write_text("[1]")
try:
    point_models(p, proxy)
    raise SystemExit("a models.json that is no object was accepted")
except ValueError:
    pass
PY
unit "U.3 the key: the key file's text without whitespace, else OPENCODE_API_KEY's" "$HOME" <<'PY'
import sys
from concordlib.keyproxy import read_key
kf = sys.argv[1] + "/.config/concord-keys/opencode.key"
assert read_key(kf, {"OPENCODE_API_KEY": "other"}) == "fake-key-7Q9"
assert read_key(sys.argv[1] + "/none", {"OPENCODE_API_KEY": " e1 \n"}) == "e1" and read_key(None, {}) == ""
PY
unit "U.4 build_command: an OpenCode model on pi runs behind the proxy, and no key is in pi's command or environment; another provider gets no key; pi.key_proxy = no puts it in the environment" "$T" "$R" <<'PY'
import json, os, pathlib, sys, types
from concordlib.executors import KEYPROXY, build_command
T, repo = pathlib.Path(sys.argv[1]), sys.argv[2]
def run(model, conf, sub):
    rd = T / "units" / sub
    rd.mkdir(parents=True)
    cmd, env, _ = build_command("pi", "/bin/echo", "task", "contract", model, "full", "30m", rd, conf, repo=repo,
                                args=types.SimpleNamespace(no_sandbox=True))
    return cmd, env
for model in ("opencode-go/x#high", "opencode/x"):
    cmd, env = run(model, {"pi.upstream": "http://127.0.0.1:9"}, model.split("/")[0])
    assert cmd[:4] == [sys.executable, "-I", "-B", str(KEYPROXY)] and cmd[cmd.index("--") + 1] == "/bin/echo", cmd
    assert cmd[cmd.index("--upstream") + 1] == "http://127.0.0.1:9" and cmd[cmd.index("--port") + 1] == "0", cmd
    assert "OPENCODE_API_KEY" not in env and "fake-key-7Q9" not in json.dumps([cmd, env]), model
cmd, env = run("github-copilot/gpt-5", {}, "other")
assert str(KEYPROXY) not in cmd and "OPENCODE_API_KEY" not in env, cmd
cmd, env = run("opencode-go/x", {"pi.key_proxy": "no"}, "off")
assert str(KEYPROXY) not in cmd and env.get("OPENCODE_API_KEY") == "fake-key-7Q9", cmd
kf = pathlib.Path(os.environ["HOME"]) / ".config/concord-keys/opencode.key"
kf.rename(kf.with_suffix(".off"))
try:
    os.environ["OPENCODE_API_KEY"] = "fake-env-5W2"           # no key file: the proxy takes the key from its own env
    cmd, env = run("opencode-go/x", {}, "envkey")
    assert cmd[3] == str(KEYPROXY) and env.get("OPENCODE_API_KEY") == "fake-env-5W2", cmd
    del os.environ["OPENCODE_API_KEY"]                        # no key at all: pi runs as before, with no proxy
    cmd, env = run("opencode-go/x", {}, "nokey")
    assert str(KEYPROXY) not in cmd and "OPENCODE_API_KEY" not in env, cmd
finally:
    kf.with_suffix(".off").rename(kf)
PY
unit "U.5 pi.egress: open by default; proxy without the key proxy, or another value, is refused before launch" <<'PY'
from concordlib.executors import pi_egress_port
assert pi_egress_port({}, True) is None and pi_egress_port({"pi.egress": "open"}, True) is None
for conf, proxied in (({"pi.egress": "proxy"}, False), ({"pi.egress": "closed"}, True)):
    try:
        pi_egress_port(conf, proxied)
        raise AssertionError(f"accepted {conf} (proxied={proxied})")
    except SystemExit:
        pass
PY
unit "U.6 the profile: pi.egress = proxy allows outbound connections only to the proxy's loopback port; the default allows all; a proxied run's key stores are read-denied; Concord's deny entry that holds the checkout is left out, an opencode.sandbox_deny entry is not" "$T" "$R" <<'PY'
import os, pathlib, sys
from concordlib.executors import key_stores, render_profile
rd = pathlib.Path(sys.argv[1]) / "units" / "profile"
rd.mkdir(parents=True)
on = render_profile(sys.argv[2], rd, {}, key_stores(), 43210).read_text()
off = render_profile(sys.argv[2], rd, {}).read_text()
keys = str((pathlib.Path(os.environ["HOME"]) / ".config/concord-keys").resolve())
assert "(deny network-outbound)\n(allow network-outbound (remote ip \"localhost:43210\"))" in on and keys in on, on
assert "(deny network-outbound)" not in off and "(allow network*)" in off and keys not in off and "{{EGRESS}}" not in off, off
above = pathlib.Path(sys.argv[2]).resolve().parent
line = f'(deny file-read* (subpath "{above}"))'
held = render_profile(sys.argv[2], rd, {}, (above,)).read_text()
owner = render_profile(sys.argv[2], rd, {"opencode.sandbox_deny": str(above)}).read_text()
assert line not in held and line in owner, (held, owner)
PY
unit "U.7 pi.egress = proxy with the sandbox off by name is refused before launch, never run with open egress; pi.egress = open runs unsandboxed only where the sandbox is off by name, and where it cannot start (no sandbox-exec, a nested sandbox) pi is not launched either way" "$T" "$R" <<'PY'
import os, pathlib, sys, types
from concordlib import executors
rd = pathlib.Path(sys.argv[1]) / "units" / "egress-off"
rd.mkdir(parents=True)
os.environ.pop("CONCORD_NO_SANDBOX", None)
nested = rd / "sandbox-exec"
nested.write_text("#!/bin/sh\nexit 1\n")             # a sandbox-exec that cannot apply, as inside another Seatbelt
nested.chmod(0o755)

def refused(*args, **kw):
    try:
        executors.sandbox_cmd(["pi"], sys.argv[2], rd, *args, "pi", **kw)
    except SystemExit:
        return True
    return False


off = [("--no-sandbox", types.SimpleNamespace(no_sandbox=True), {}, {}),
       ("CONCORD_NO_SANDBOX", types.SimpleNamespace(), {"CONCORD_NO_SANDBOX": "1"}, {}),
       ("pi.sandbox = no", types.SimpleNamespace(), {}, {"pi.sandbox": "no"})]
for name, args, env, conf in off:
    os.environ.update(env)
    try:
        assert executors.sandbox_cmd(["pi"], sys.argv[2], rd, conf, args, "pi") == ["pi"], f"{name}: pi.egress = open"
        assert refused(conf, args, egress_port=43210), f"{name}: launched with open egress"
    finally:
        for k in env:
            del os.environ[k]
real = executors.SANDBOX_EXEC
for name, binary in (("no sandbox-exec", str(rd / "missing")), ("nested", str(nested))):
    executors.SANDBOX_EXEC = binary
    try:
        assert refused({}, types.SimpleNamespace()) and refused({}, types.SimpleNamespace(), egress_port=43210), name
    finally:
        executors.SANDBOX_EXEC = real
PY
unit "U.8 a key proxy that cannot listen on its loopback port (taken, or binding refused) stops with the configuration hint; COMMAND never runs, so pi never falls back to holding the key" "$T" <<'PY'
import os, pathlib, socket, subprocess, sys
from concordlib import keyproxy
rd = pathlib.Path(sys.argv[1]) / "units" / "nobind"
rd.mkdir(parents=True)
(rd / "models.json").write_text("{}\n")
(rd / "opencode.key").write_text("fake-key-bind-3K8\n")
blocker = socket.socket()
try:
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    port = blocker.getsockname()[1]
except OSError:
    port = 0                                  # binding is refused here (a sandbox): every port fails the same way
ran = rd / "ran"
proc = subprocess.run([sys.executable, "-I", "-B", keyproxy.__file__, "--models", str(rd / "models.json"),
                       "--upstream", "http://127.0.0.1:9", "--key-file", str(rd / "opencode.key"), "--port", str(port),
                       "--", "/bin/sh", "-c", f": > '{ran}'"], capture_output=True, text=True, timeout=30,
                      env={k: v for k, v in os.environ.items() if k != "OPENCODE_API_KEY"})
blocker.close()
assert proc.returncode != 0 and not ran.exists(), (proc.returncode, proc.stderr)
assert "cannot listen on 127.0.0.1" in proc.stderr and "pi.key_proxy = no" in proc.stderr, proc.stderr
assert "fake-key-bind-3K8" not in proc.stderr + proc.stdout
PY
fi

if sel P; then echo "== P. the proxy: what reaches the upstream, what it refuses, streaming, stop"
if [ "$CANBIND" = no ]; then skp "P.* local port binding is refused here (a sandbox); run outside it"
else
unit "P.1 a call reaches the upstream at the provider's API base with the key in place of the token (OpenAI, Anthropic and Zen forms), under the upstream's own Host; an upstream error comes back unchanged" <<'PY'
import http.client, http.server, json, threading
from concordlib.keyproxy import KeyProxy, Server
seen = []
class Up(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def do_POST(self):
        seen.append((self.path, dict(self.headers), self.rfile.read(int(self.headers.get("Content-Length") or 0))))
        status, out = (429, b'{"error": "limit"}') if self.path.endswith("/limit") else (200, b'{"ok": true}')
        self.send_response(status); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
up = Server(("127.0.0.1", 0), Up); threading.Thread(target=up.serve_forever, daemon=True).start()
origin = f"127.0.0.1:{up.server_address[1]}"
with KeyProxy("KEY-1", f"http://{origin}") as proxy:
    def call(path, headers, body=b'{"m": 1}'):
        c = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=10)
        c.request("POST", path, body=body, headers=headers)
        r = c.getresponse()
        return r.status, r.read()
    bearer = {"Authorization": f"Bearer {proxy.token}", "Host": "evil.example"}
    assert call("/opencode-go/chat/completions", bearer) == (200, b'{"ok": true}')
    path, headers, body = seen[-1]
    assert (path, headers["Authorization"], headers["Host"], body) == ("/zen/go/v1/chat/completions", "Bearer KEY-1", origin, b'{"m": 1}'), seen[-1]
    assert call("/opencode-go/v1/messages", {"x-api-key": proxy.token})[0] == 200
    assert seen[-1][0] == "/zen/go/v1/messages" and seen[-1][1]["x-api-key"] == "KEY-1", seen[-1]
    assert call("/opencode/responses", bearer)[0] == 200 and seen[-1][0] == "/zen/v1/responses", seen[-1]
    assert call("/opencode/limit", bearer) == (429, b'{"error": "limit"}'), "an upstream error is passed on"
    assert all(proxy.token not in json.dumps(h) for _, h, _ in seen), "the token never reaches the upstream"
PY
unit "P.2 refused, with nothing sent upstream: another host (absolute URL, CONNECT), another provider, a dot or encoded segment, no token or a wrong one; a credential the proxy did not issue is not passed on" <<'PY'
import http.client, http.server, threading
from concordlib.keyproxy import KeyProxy, Server
seen = []
class Up(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def do_POST(self):
        seen.append((self.path, dict(self.headers))); self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(200); self.send_header("Content-Length", "0"); self.end_headers()
    do_GET = do_POST
up = Server(("127.0.0.1", 0), Up); threading.Thread(target=up.serve_forever, daemon=True).start()
with KeyProxy("KEY-2", f"http://127.0.0.1:{up.server_address[1]}") as proxy:
    def status(method, target, headers):
        c = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=10)
        c.putrequest(method, target, skip_host=True, skip_accept_encoding=True)
        for k, v in headers.items():
            c.putheader(k, v)
        c.endheaders()
        return c.getresponse().status
    tok = {"Host": "x", "Authorization": f"Bearer {proxy.token}"}
    got = {t: status(m, t, h) for m, t, h in (
        ("GET", "http://evil.example/opencode-go/models", tok), ("CONNECT", "evil.example:443", tok),
        ("GET", "/other/models", tok), ("GET", "/opencode-go/../../x", tok), ("GET", "/opencode-go/%2e%2e/x", tok),
        ("GET", "/opencode-go/models", {"Host": "x"}),
        ("GET", "/opencode/models", {"Host": "x", "Authorization": "Bearer concord-proxy-wrong"}))}
    assert list(got.values()) == [403, 405, 403, 403, 403, 401, 401] and not seen, (got, seen)
    assert status("GET", "/opencode-go/models", {**tok, "x-api-key": "foreign"}) == 200
    assert "x-api-key" not in {k.lower() for k in seen[-1][1]} and seen[-1][1]["Authorization"] == "Bearer KEY-2", seen
PY
unit "P.3 a streamed answer passes chunk by chunk: the first event reaches the client before the upstream sends the second" <<'PY'
import http.client, http.server, threading
from concordlib.keyproxy import KeyProxy, Server
gate = threading.Event()
class Up(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(200); self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked"); self.end_headers()
        def chunk(b): self.wfile.write(b"%x\r\n%s\r\n" % (len(b), b)); self.wfile.flush()
        chunk(b"data: one\n\n")
        chunk(b"data: two\n\n" if gate.wait(5) else b"data: late\n\n")    # the client opens the gate once it has "one"
        self.wfile.write(b"0\r\n\r\n")
up = Server(("127.0.0.1", 0), Up); threading.Thread(target=up.serve_forever, daemon=True).start()
with KeyProxy("KEY-3", f"http://127.0.0.1:{up.server_address[1]}") as proxy:
    c = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=10)
    c.request("POST", "/opencode-go/chat/completions", body=b"{}", headers={"Authorization": f"Bearer {proxy.token}"})
    r = c.getresponse()
    first = b""
    while b"one" not in first:
        piece = r.read1(65536)
        assert piece, f"the stream ended before its first event: {first!r}"
        first += piece
    gate.set()
    rest = r.read()
    assert b"two" in first + rest and b"late" not in first + rest, (first, rest)
PY
unit "P.4 after stop() the port takes no connection" <<'PY'
import socket
from concordlib.keyproxy import KeyProxy
proxy = KeyProxy("KEY-4", "http://127.0.0.1:9").start()
socket.create_connection(("127.0.0.1", proxy.port), timeout=2).close()
proxy.stop()
try:
    socket.create_connection(("127.0.0.1", proxy.port), timeout=2).close()
    raise AssertionError("the stopped proxy still accepts connections")
except ConnectionRefusedError:
    pass
PY
fi
fi

# R and F share a fake upstream (a separate process, like the real endpoint) and a fake pi that writes down its environment
# and, with FAKE_CALL, calls the model through the provider entry of its models.json.
up_start(){ cat > "$T/upstream.py" <<'PY'
import http.server, json, os, socketserver, sys
class S(http.server.ThreadingHTTPServer):
    daemon_threads = True
    def server_bind(self):
        socketserver.TCPServer.server_bind(self); self.server_name, self.server_port = self.server_address[:2]
class H(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        with open(sys.argv[2], "a") as f:
            f.write(json.dumps({"path": self.path, "headers": dict(self.headers), "body": body}) + "\n")
        out = b'{"answer": "from-upstream"}'
        self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
s = S(("127.0.0.1", 0), H)
open(sys.argv[1] + ".tmp", "w").write(str(s.server_address[1])); os.rename(sys.argv[1] + ".tmp", sys.argv[1])
s.serve_forever()
PY
  python3 -I "$T/upstream.py" "$T/up.port" "$T/up.log" & UP=$!
  disown "$UP"; trap 'kill "$UP" 2> /dev/null; rm -rf "$T"' EXIT
  for _ in $(seq 300); do [ -s "$T/up.port" ] && break; sleep 0.1; done      # 30 s: a loaded CI runner is slow
  [ -s "$T/up.port" ] || setup_failed "the fake upstream"
  UPPORT=$(cat "$T/up.port"); printf 'pi.upstream = http://127.0.0.1:%s\n' "$UPPORT" >> "$T/concord/executors.conf"
  cat > "$T/call.py" <<'PY'
import http.client, json, os, socket, sys, urllib.parse
cfg = json.load(open(sys.argv[1]))["providers"]["opencode-go"]
u = urllib.parse.urlsplit(cfg["baseUrl"])
c = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
c.request("POST", u.path + "/chat/completions", body=b'{"model": "x"}', headers={"Authorization": "Bearer " + cfg["apiKey"]})
r = c.getresponse(); print(r.status, r.read().decode())
if os.environ.get("FAKE_DIRECT"):                 # a connection that bypasses the proxy
    try:
        socket.create_connection(("127.0.0.1", int(os.environ["FAKE_DIRECT"])), timeout=3).close(); print("direct: connected")
    except OSError as exc:
        print("direct: refused", exc.errno)
PY
  cat > "$T/bin/pi" <<'SH'
#!/bin/sh
d=""; prev=""; for a in "$@"; do [ "$prev" = "--session-dir" ] && d="$a"; prev="$a"; done
[ -z "$d" ] || mkdir -p "$d"
env > "$TMPDIR/pi_env.txt"; echo $$ > "$TMPDIR/pi_pid.txt"
[ -z "${FAKE_CALL:-}" ] || python3 -I "$T/call.py" "$PI_CODING_AGENT_DIR/models.json" > "$TMPDIR/pi_answer.txt" 2>&1
sh -c "${FAKE_ACTIONS:-true}"
SH
  chmod +x "$T/bin/pi"; }
# pirun: one pi run of phase 1; R and F run it more often than the attempt cap allows, so it carries the owner's words
pirun(){ $DP 1 --plan PLAN_K.md --via pi --model "${MODEL:-opencode-go/x#high}" --no-baseline --user-approved "R and F probe the proxy" --repo "$R" > "$T/out.txt" 2>&1; }
uplast(){ tail -1 "$T/up.log" | python3 -I -c 'import json, sys; d = json.loads(sys.stdin.read()); print(d["path"], d["headers"].get("Authorization"))'; }

if sel R || sel F; then
  if [ "$CANBIND" = no ]; then UP=""; else up_start; fi
fi

if sel R; then echo "== R. runs through the dispatcher"
if [ "$CANBIND" = no ]; then skp "R.* local port binding is refused here (a sandbox); run outside it"
else
  FAKE_CALL=1 pirun; RC=$?; RID=$(rid)
  [ $RC -eq 0 ] && [ -n "$RID" ] && grep -q 'from-upstream' "$TMPDIR/pi_answer.txt" 2> /dev/null || setup_failed "the proxied pi run (rc=$RC)" "$T/out.txt" "$TMPDIR/pi_answer.txt"
  ! grep -q '^OPENCODE_API_KEY=' "$TMPDIR/pi_env.txt" && ! grep -qF "$KEY" "$TMPDIR/pi_env.txt" \
    && ok "R.1 pi's environment holds no OPENCODE_API_KEY and no key" || bad "R.1 the key is in pi's environment"
  [ "$(uplast)" = "/zen/go/v1/chat/completions Bearer $KEY" ] \
    && ok "R.2 pi's call reached the upstream at the Go API base with the key the proxy added" || bad "R.2 the upstream saw: $(uplast)"
  M="$(agentdir "$RID")/models.json"
  [ "$(mj "$M" "(m['providers']['opencode-go']['baseUrl'].rsplit('/', 1)[1], m['providers']['opencode-go']['apiKey'].startswith('concord-proxy-'), m['providers']['opencode']['baseUrl'].startswith('http://127.0.0.1:'))")" = "('opencode-go', True, True)" ] \
    && ok "R.3 pi's models.json points both OpenCode providers at the loopback proxy with a per-run token" || bad "R.3 models.json: $(cat "$M")"
  HITS=$(grep -rlF "$KEY" "$T" 2> /dev/null | grep -v -e '/home/.config/concord-keys/' -e '/up.log$')
  [ -z "$HITS" ] && ok "R.4 no file the run wrote holds the key (run folder, pi's scratch folder, the command, the logs)" || bad "R.4 the key is in: $HITS"
  P=$(mport "$RID"); [ -n "$P" ] && [ "$(portstate "$P")" = closed ] \
    && ok "R.5 after the run the proxy's port takes no connection" || bad "R.5 the proxy's port $P is $(portstate "$P") after the run"
  LP=$(mj "$RUNS/$RID/launch.json" "m['executor_pid']")
  [ -n "$LP" ] && [ "$LP" = "$(cat "$TMPDIR/pi_pid.txt" 2> /dev/null)" ] \
    && ok "R.9 the launch record names pi's own pid, not the proxy's: the proxy becomes pi (exec)" \
    || bad "R.9 launch.json executor_pid $LP, pi's pid $(cat "$TMPDIR/pi_pid.txt" 2> /dev/null)"
  rm -f "$TMPDIR/started"                    # $TMPDIR: the fake pi may write there under the profile, not into $T
  ( FAKE_ACTIONS='touch "$TMPDIR/started"; sleep 60' pirun; echo $? > "$T/ab.rc" ) & BG=$!
  for _ in $(seq 600); do [ -f "$TMPDIR/started" ] && break; sleep 0.1; done   # 60 s, as above
  AID=$(sed -n 's/^delegate: started \([^:]*\):.*/\1/p' "$T/out.txt" | head -1)
  [ -f "$TMPDIR/started" ] && [ -n "$AID" ] || setup_failed "the run to abort" "$T/out.txt"
  P=$(mport "$AID"); OPEN=$(portstate "$P")
  $DP --abort "$AID" --repo "$R" > "$T/abort.txt" 2>&1
  for _ in $(seq 150); do kill -0 "$BG" 2> /dev/null || break; sleep 0.1; done
  [ "$OPEN" = open ] && [ "$(portstate "$P")" = closed ] && ! kill -0 "$BG" 2> /dev/null \
    && ok "R.6 --abort ends the proxy with the executor: its port was open during the run and is closed after" \
    || bad "R.6 abort: port $P was $OPEN, now $(portstate "$P"); dispatcher alive: $(kill -0 "$BG" 2> /dev/null && echo yes || echo no)"
  mv "$HOME/.config/concord-keys/opencode.key" "$T/key.off"
  OPENCODE_API_KEY=$ENVKEY FAKE_CALL=1 pirun; RC=$?
  [ $RC -eq 0 ] && ! grep -q '^OPENCODE_API_KEY=' "$TMPDIR/pi_env.txt" && [ "$(uplast)" = "/zen/go/v1/chat/completions Bearer $ENVKEY" ] \
    && ok "R.7 without a key file, OPENCODE_API_KEY of the dispatcher goes to the proxy, not to pi" || bad "R.7 env key: rc=$RC upstream: $(uplast)"
  mv "$T/key.off" "$HOME/.config/concord-keys/opencode.key"
  printf 'pi.key_proxy = no\n' >> "$T/concord/executors.conf"; pirun; RC=$?
  sed -i.bak '/^pi.key_proxy = no$/d' "$T/concord/executors.conf"
  [ $RC -eq 0 ] && grep -qx "OPENCODE_API_KEY=$KEY" "$TMPDIR/pi_env.txt" && ! grep -qF keyproxy.py "$RUNS/$(rid)/cmd.json" \
    && ok "R.8 pi.key_proxy = no: the key is in pi's environment as before, and no proxy runs" || bad "R.8 key_proxy off: rc=$RC"
  : > "$TMPDIR/pi_env.txt"   # the key of R.8 out of the next grep
fi
fi

if sel F; then echo "== F. the profile blocks (functional)"
if [ "$SBX" = no ] || [ "$CANBIND" = no ]; then skp "F.* sandbox-exec cannot apply here (nested Seatbelt) or local port binding is refused; run outside the Claude Code sandbox"
else
unset CONCORD_NO_SANDBOX                      # these sections test the profile itself
unit "F.1 under a proxied pi run's profile the key file is unreadable; with pi.egress = proxy the proxy's port is reachable, and another address and a local socket are not" "$T" "$R" <<'PY'
import os, pathlib, socket, subprocess, sys
from concordlib.executors import key_stores, render_profile
T, repo = pathlib.Path(sys.argv[1]), sys.argv[2]
listener = socket.socket(); listener.bind(("127.0.0.1", 0)); listener.listen(4)
unix = socket.socket(socket.AF_UNIX); unix.bind(str(T / "tmp" / "f.sock")); unix.listen(4)
port = listener.getsockname()[1]
(T / "units" / "egress").mkdir(parents=True); (T / "units" / "open").mkdir()
on = render_profile(repo, T / "units" / "egress", {}, key_stores(), port)
opn = render_profile(repo, T / "units" / "open", {}, key_stores())
def sbx(profile, code):
    return subprocess.run(["sandbox-exec", "-f", str(profile), sys.executable, "-I", "-c", code],
                          capture_output=True, text=True, timeout=30).stdout.strip()
probe = """import socket, sys
def try_(fam, addr):
    s = socket.socket(fam); s.settimeout(3)
    try:
        s.connect(addr); return "ok"
    except OSError as e:
        return f"errno {e.errno}"
print(try_(socket.AF_INET, ("127.0.0.1", %d)), try_(socket.AF_INET, ("192.0.2.1", 9)) if %d else "-", try_(socket.AF_UNIX, %r), sep="|")"""
key = pathlib.Path(os.environ["HOME"]) / ".config/concord-keys/opencode.key"
r = subprocess.run(["sandbox-exec", "-f", str(opn), "/bin/cat", str(key)], capture_output=True, timeout=30)
assert r.returncode != 0 and b"fake" not in r.stdout, "the key file is readable under the profile"
got = sbx(on, probe % (port, 1, str(T / "tmp" / "f.sock")))
assert got == "ok|errno 1|errno 1", f"pi.egress = proxy: {got}"
got = sbx(opn, probe % (port, 0, str(T / "tmp" / "f.sock")))
assert got == "ok|-|ok", f"pi.egress = open: {got}"
PY
  printf 'pi.egress = proxy\n' >> "$T/concord/executors.conf"
  FAKE_CALL=1 FAKE_DIRECT=$UPPORT pirun; RC=$?
  sed -i.bak '/^pi.egress = proxy$/d' "$T/concord/executors.conf"
  [ $RC -eq 0 ] && grep -q 'from-upstream' "$TMPDIR/pi_answer.txt" && grep -q '^direct: refused 1$' "$TMPDIR/pi_answer.txt" \
    && grep -q '^on (egress: only the key proxy, 127.0.0.1:' "$RUNS/$(rid)/sandbox.state" \
    && ok "F.2 a run with pi.egress = proxy: pi's model call goes through the proxy, its direct connection to the upstream is refused, and the run records the limit" \
    || { bad "F.2 egress run rc=$RC"; cat "$TMPDIR/pi_answer.txt" "$RUNS/$(rid)/sandbox.state" 2> /dev/null | head -5; }
fi
fi

echo "passed $pass, failed $fail, skipped $skip"
[ $fail -eq 0 ]
