#!/bin/bash
# govern.py serve: the live governance view (governance plan, step A2). A1's pages served on loopback with the cutoff
# at now and kept current, with the process checks of §4.2 and all five run-state rules of §4.1.
#   S  the server: pairing, the session cookie, the Host allow-list, the write gate, security headers on every
#      response, refusals before any route, exit codes
#   L  run states over fixture records in two worktrees, with stand-in processes and injected probe results: both close
#      orders, the abort gap, a dispatcher killed between its closing writes, the legacy aborts of 3.3.0, identity
#      (a reused pid, an unreadable identity, a zombie, none recorded), liveness, a permission error, the identity
#      deciding over a refused signal, another PID namespace, a group whose leader exited, a manual holder, rule 5 and
#      its grace, aborts with the executor running or gone, elapsed time against the estimate
#   D  the real dispatcher in two worktrees with fake executors: executor running, dispatcher active while it grades,
#      closed then its verdict with tokens and cost, a close without usage, a real NOT RUN
#   O  the observation log: first observation, a new stretch after a probe gap and after a restart, a cleared item,
#      no probe gap when the poll is longer than the probe interval, an item resolved by a later PASS (Q2)
#   R  every route, evidence only through the task's records, the decision page, live.js, no write to Concord's
#      records or the Git metadata
# Zero model tokens, offline, fake HOME. The server sections need local port binding; where it is refused (a sandbox)
# they print SKIP. Run: bash concord/tests/govern_live_test.sh [S|L|D|O|R]...   (no letter = every section; letters may
# be one word or separate words). --sections prints the section letters and exits; an unknown letter exits 2.
set -u
SECTIONS="S L D O R"
[ "${1:-}" = --sections ] && { echo "$SECTIONS"; exit 0; }
SEL="${*:-$SECTIONS}"
for s in $(printf '%s' "$SEL" | tr -d ' ' | sed 's/./& /g'); do
  case " $SECTIONS " in *" $s "*) ;; *) echo "govern_live_test.sh: unknown section '$s' (sections: $SECTIONS)" >&2; exit 2;; esac
done
SRC="$(cd "$(dirname "$0")/.." && pwd -P)"
T="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/govern-live-test.XXXXXX")" && pwd -P)"; export T
cleanup(){
  for f in "$T"/k.*.pid; do [ -f "$f" ] && kill -9 "$(< "$f")" 2> /dev/null; done
  for f in "$T"/k.*.pgid; do [ -f "$f" ] && kill -9 -- "-$(< "$f")" 2> /dev/null; done
  for f in "$T"/w.*.pid; do [ -f "$f" ] && kill -9 "$(< "$f")" 2> /dev/null; done
  for p in $(jobs -p); do kill -9 "$p" 2> /dev/null; done
  chmod -R u+rwx "$T" 2> /dev/null; rm -rf "$T"; }
trap cleanup EXIT
mkdir -p "$T/concord" "$T/home" "$T/bin"
cp -p "$SRC"/govern.py "$SRC"/concord.py "$SRC"/wt.py "$SRC"/*.md "$SRC"/*.conf "$T/concord/" && cp -Rp "$SRC/repo-notes" "$T/concord/"
rm -f "$T/concord/runs.jsonl"   # an installed copy holds an index
XDEV="$(xcode-select -p 2>/dev/null)"; [ -n "$XDEV" ] && [ -x "$XDEV/usr/bin/git" ] && [ -x "$XDEV/usr/bin/python3" ] && export PATH="$XDEV/usr/bin:$PATH"
export PATH="$T/bin:$PATH" HOME="$T/home"
unset XDG_STATE_HOME CONCORD_GOVERN_TEST_PROBES
for v in $(env | sed -n 's/^\(CMUX[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$v"; done
PY="$(command -v python3)"
pass=0; fail=0
ok(){ pass=$((pass+1)); echo "  ok   $1"; }
bad(){ fail=$((fail+1)); echo "  FAIL $1"; }
sel(){ case "$SEL" in *$1*) return 0;; esac; return 1; }
starts(){ case "$1" in "$2"*) return 0;; esac; return 1; }
has(){ case "$1" in *"$2"*) return 0;; esac; return 1; }

# ---------- helpers: HTTP requests and page queries (t.py), fixture records (fx.py), stand-in processes (procs.py) ----------
cat > "$T/t.py" <<'PY'
import hashlib, http.client, json, os, re, shlex, sys, time
from html.parser import HTMLParser
T = os.environ["T"]
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
class E:
    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.parent, self.kids = tag, dict(attrs), parent, []
    def cls(self):
        return (self.attrs.get("class") or "").split()
    def text(self):
        return "".join(k if isinstance(k, str) else k.text() for k in self.kids)
    def walk(self):
        yield self
        for k in self.kids:
            if not isinstance(k, str):
                yield from k.walk()
class P(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = E("#root", [], None)
        self.cur = self.root
    def handle_starttag(self, tag, attrs):
        e = E(tag, attrs, self.cur)
        self.cur.kids.append(e)
        if tag not in VOID:
            self.cur = e
    def handle_startendtag(self, tag, attrs):
        self.cur.kids.append(E(tag, attrs, self.cur))
    def handle_endtag(self, tag):
        e = self.cur
        while e is not self.root and e.tag != tag:
            e = e.parent
        if e is not self.root:
            self.cur = e.parent
    def handle_data(self, data):
        self.cur.kids.append(data)
def parse(path):
    p = P()
    p.feed(open(path, encoding="utf-8", errors="replace").read())
    p.close()
    return p.root
def first(scope, pred):
    return next((e for e in scope.walk() if pred(e)), None) if scope is not None else None
def anchor(prefix, ident):
    return prefix + re.sub(r"[^A-Za-z0-9._-]", "_", ident)
def run_el(root, run):
    return first(root, lambda e: e.tag == "article" and "run" in e.cls() and e.attrs.get("data-run") == run)
def item_el(root, ident):
    return first(root, lambda e: e.tag == "article" and "item" in e.cls() and e.attrs.get("id") == anchor("item-", ident))
def phase_el(root, key):
    return first(root, lambda e: e.tag == "li" and "phase" in e.cls() and e.attrs.get("data-phase") == key)
def fact_el(scope, name):
    return first(scope, lambda e: "fact" in e.cls() and e.attrs.get("data-fact") == name)
def part(fact, cls):
    e = first(fact, lambda x: cls in x.cls())
    return e.text() if e is not None else ""
Q = {}
def q(fn):
    Q[fn.__name__] = fn
    return fn
@q
def state(root, run):          # the run article's data-state ("" when the page has no such run)
    e = run_el(root, run)
    return e.attrs.get("data-state", "") if e is not None else ""
@q
def prov(root, run):
    e = run_el(root, run)
    return e.attrs.get("data-provisional", "") if e is not None else ""
@q
def phaserun(root, run):
    e = run_el(root, run)
    return e.attrs.get("data-phase-run", "") if e is not None else ""
@q
def fact(root, run, name):     # the value of a run fact
    return part(fact_el(run_el(root, run), name), "v")
@q
def when(root, run, name):
    return part(fact_el(run_el(root, run), name), "when")
@q
def src(root, run, name):      # the source link of a run fact
    a = first(fact_el(run_el(root, run), name), lambda e: e.tag == "a" and "src" in e.cls())
    return a.attrs.get("href", "") if a is not None else ""
@q
def pfact(root, key, name):    # the value of a phase fact on the task page
    return part(fact_el(phase_el(root, key), name), "v")
@q
def pwhen(root, key, name):
    return part(fact_el(phase_el(root, key), name), "when")
@q
def pstatus(root, key):
    o = first(phase_el(root, key), lambda e: "observed" in e.cls())
    s = first(o, lambda e: e.tag == "span")
    return s.text() if s is not None else ""
@q
def tfact(root, name):         # the value of a task fact (the task page's facts section)
    sec = first(root, lambda e: e.tag == "section" and "facts" in e.cls())
    return part(fact_el(sec, name), "v")
@q
def item(root, ident):         # data-open of an item article on the task page ("" when there is none)
    e = item_el(root, ident)
    return e.attrs.get("data-open", "") if e is not None else ""
@q
def ifact(root, ident, name):
    return part(fact_el(item_el(root, ident), name), "v")
@q
def inbox(root):               # the open items the inbox lists
    return " ".join(e.attrs.get("data-item", "") for e in root.walk() if e.tag == "li" and "item" in e.cls())
@q
def srcs(root):
    return "\n".join(e.attrs.get("href", "") for e in root.walk() if e.tag == "a" and "src" in e.cls())
@q
def hrefs(root):
    return "\n".join(e.attrs.get("href", "") for e in root.walk() if "href" in e.attrs)
@q
def scripts(root):             # each script: its src, or "inline"
    return "\n".join(e.attrs.get("src") or "inline" for e in root.walk() if e.tag == "script")
@q
def body(root, name):
    e = first(root, lambda e: e.tag == "body")
    return e.attrs.get(name, "") if e is not None else ""
@q
def text(root):
    return root.text()
def request(port, method, path, opts):
    host, hdrs = "127.0.0.1:%d" % port, []
    for o in opts:
        k, _, v = o.partition("=")
        if k == "host":
            host = v
        elif k == "cookie":
            hdrs.append(("Cookie", v))
        elif k == "origin":
            hdrs.append(("Origin", v))
        elif k == "hdr":
            n, _, val = v.partition(":")
            hdrs.append((n, val))
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    c.putheader("Host", host)
    for n, v in hdrs:
        c.putheader(n, v)
    if method not in ("GET", "HEAD"):
        c.putheader("Content-Length", "0")
    c.endheaders()
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, [(k.lower(), v) for k, v in r.getheaders()], data
def jlines(path):
    out = []
    try:
        lines = open(path).read().splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out
CSPV = "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
def sec_headers(headers):      # what a response lacks of the headers every response carries ("" when nothing): exactly
    h = {}                     # this content security policy (scripts only from the server itself, no base URI, no form
    for k, v in headers:       # target), nosniff, no-referrer, no-store and DENY (docs/REFERENCE.md)
        h.setdefault(k, []).append(v)
    val = lambda n: " | ".join(h.get(n, []))
    return "; ".join("%s is %r, not %r" % (n, val(n), v) for n, v in (
        ("content-security-policy", CSPV), ("x-content-type-options", "nosniff"), ("referrer-policy", "no-referrer"),
        ("cache-control", "no-store"), ("x-frame-options", "DENY")) if val(n) != v)
def fetch(port, cookie, path):  # a GET with the session cookie: (None, body) for a 200, else ("HTTP <code>" as gq prints it, None)
    try:
        status, headers, data = request(port, "GET", path, ["cookie=" + cookie])
    except OSError as exc:
        return "HTTP error %s" % exc.__class__.__name__, None
    return (None, data) if status == 200 else ("HTTP %d" % status, None)
def getstate(port, cookie):     # /state's JSON ({} when it cannot be read)
    err, data = fetch(port, cookie, "/state")
    try:
        return json.loads(data) if err is None else {}
    except ValueError:
        return {}
def stamp(m, field):
    v = m.get(field)
    return v if isinstance(v, (int, float)) else None
def alive(pid):               # process PID exists (a permission error counts as existing)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass
    return True
def main():
    cmd = sys.argv[1]
    if cmd == "req":       # PORT METHOD PATH [host=H cookie=C origin=O hdr=N:V]...: prints the status; saves $T/r.status,
        status, headers, data = request(int(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5:])   # r.body, r.hdr.<name>
        open(T + "/r.status", "w").write(str(status))         # (each header, lower case; several values joined by " | ")
        open(T + "/r.body", "wb").write(data)                 # and r.hok: "ok", or what sec_headers finds missing
        for f in os.listdir(T):
            if f.startswith("r.hdr."):
                os.remove(os.path.join(T, f))
        names = {}
        for k, v in headers:
            names.setdefault(k, []).append(v)
        for k, vs in names.items():
            if re.fullmatch(r"[a-z0-9-]+", k):
                open(T + "/r.hdr." + k, "w").write(" | ".join(vs))
        open(T + "/r.hok", "w").write(sec_headers(headers) or "ok")
        print(status)
    elif cmd == "m":       # PORT COOKIE [after=observed|after=probed] GROUP...: many reads in one process; prints VAR='value'
        # lines for eval. A GROUP is `VAR= PATH QUERY ARGS...` (each page fetched once, kept as $T/g.html; failures read
        # "HTTP <code>" as with gq), `VAR= /state EXPR` (m is /state's JSON, kept as $T/state.json), or `VAR= js|jl FILE
        # EXPR` (as the js and jl commands). after=F first waits (30 s at most) until /state's F is later than this call's
        # start, so that the reads reflect the records (observed) or the processes (probed) as they were then; when it
        # never is, every VAR says so.
        port, cookie, args, out, pages = int(sys.argv[2]), sys.argv[3], sys.argv[4:], [], {}
        late = ""
        if args and args[0].startswith("after="):
            field, t0, end = args[0][len("after="):], time.time(), time.time() + 30
            while (stamp(getstate(port, cookie), field) or 0) <= t0:
                if time.time() > end:
                    late = "no /state %s after the read began (30 s)" % field
                    break
                time.sleep(0.05)
            args = args[1:]
        groups = []
        for x in args:
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=", x):
                groups.append([x[:-1]])
            elif groups:
                groups[-1].append(x)
            else:
                sys.exit("m: %r comes before the first VAR=" % x)
        for g in groups:
            var, rest = g[0], g[1:]
            try:
                if late:
                    val = late
                elif rest[0] in ("js", "jl"):
                    try:
                        m = jlines(rest[1]) if rest[0] == "jl" else json.load(open(rest[1]))
                    except (OSError, ValueError) as exc:
                        m = None
                        val = "unreadable: %s" % exc.__class__.__name__
                    if m is not None:
                        val = str(eval(rest[2], {"m": m}))
                else:
                    path = rest[0]
                    if path not in pages:
                        err, data = fetch(port, cookie, path)
                        if err is not None:
                            pages[path] = err
                        elif path == "/state":
                            open(T + "/state.json", "wb").write(data)
                            try:
                                pages[path] = json.loads(data)
                            except ValueError as exc:
                                pages[path] = "unreadable: %s" % exc.__class__.__name__
                        else:
                            open(T + "/g.html", "wb").write(data)
                            pages[path] = parse(T + "/g.html")
                    page = pages[path]
                    val = page if isinstance(page, str) else str(eval(rest[1], {"m": page}) if path == "/state"
                                                                 else Q[rest[1]](page, *rest[2:]))
            except Exception as exc:                          # one bad read fails its own check, not the others
                val = "error: %s %s" % (exc.__class__.__name__, exc)
            out.append("%s=%s" % (var, shlex.quote(val)))
        print("\n".join(out))
    elif cmd == "gone":    # PORT COOKIE ITEM SECONDS PID PGID: kills process PID and group PGID (SIGKILL), waits until both are
        # reaped, then reads /state until ITEM is open: "ok"; "missed: ..." when a probe round that began after they were
        # gone left it out; "timeout: ..." when they were not reaped in 5 s or no round came in SECONDS. The kill and the
        # wait run here, so that "gone" is known to the millisecond and no round slips in between unseen.
        port, cookie, item, limit, pid, pgid = (int(sys.argv[2]), sys.argv[3], sys.argv[4], float(sys.argv[5]),
                                                int(sys.argv[6]), int(sys.argv[7]))
        for f, x in ((os.kill, pid), (os.killpg, pgid)):
            try:
                f(x, 9)
            except OSError:
                pass
        end = time.time() + 5
        def lives(f, x):
            try:
                f(x, 0)
            except ProcessLookupError:
                return False
            except OSError:
                pass
            return True
        while lives(os.kill, pid) or lives(os.killpg, pgid):
            if time.time() > end:
                print("timeout: pid %d or group %d not reaped in 5 s" % (pid, pgid))
                sys.exit(0)
            time.sleep(0.001)
        t0 = time.time()
        while True:
            m = getstate(port, cookie)
            p = stamp(m, "probed")
            if item in [i.get("id") for i in m.get("items", [])]:
                print("ok")
                break
            if p is not None and p > t0:
                print("missed: the probe round at %.3f, %.3f s after the processes were gone, left %s out" % (p, p - t0, item))
                break
            if time.time() > t0 + limit:
                print("timeout: no probe round in %g s (last probed %s)" % (limit, p))
                break
            time.sleep(0.05)
    elif cmd == "probes":  # PORT COOKIE N SECONDS: waits (SECONDS at most) until /state has shown N probe rounds after the first
        port, cookie, n, limit = int(sys.argv[2]), sys.argv[3], int(sys.argv[4]), float(sys.argv[5])   # it shows; prints
        end, first, later = time.time() + limit, None, set()                                       # how many it saw
        while len(later) < n and time.time() < end:
            p = stamp(getstate(port, cookie), "probed")
            if first is None:
                first = p
            elif p is not None and p != first:
                later.add(p)
            time.sleep(0.05)
        print(len(later))
    elif cmd == "q":       # QUERY FILE ARGS...
        print(Q[sys.argv[2]](parse(sys.argv[3]), *sys.argv[4:]))
    elif cmd == "get":     # PORT COOKIE PATH QUERY ARGS...: GET a page (kept as $T/g.html), then the query, or "HTTP <code>"
        try:
            status, headers, data = request(int(sys.argv[2]), "GET", sys.argv[4], ["cookie=" + sys.argv[3]])
        except OSError as exc:
            print("HTTP error %s" % exc.__class__.__name__)
            sys.exit(0)
        if status != 200:
            print("HTTP %d" % status)
            sys.exit(0)
        open(T + "/g.html", "wb").write(data)
        print(Q[sys.argv[5]](parse(T + "/g.html"), *sys.argv[6:]))
    elif cmd == "state":   # PORT COOKIE: GET /state into $T/state.json; prints the status
        try:
            status, headers, data = request(int(sys.argv[2]), "GET", "/state", ["cookie=" + sys.argv[3]])
        except OSError:
            print(0)
            sys.exit(0)
        open(T + "/state.json", "wb").write(data)
        print(status)
    elif cmd == "js":      # FILE EXPR: EXPR with m bound to the JSON in FILE
        try:
            m = json.load(open(sys.argv[2]))
        except (OSError, ValueError) as exc:
            print("unreadable: %s" % exc.__class__.__name__)
            sys.exit(0)
        print(eval(sys.argv[3], {"m": m}))
    elif cmd == "jl":      # FILE EXPR: EXPR with m bound to the readable JSON lines of FILE
        print(eval(sys.argv[3], {"m": jlines(sys.argv[2])}))
    elif cmd == "stretch":  # BEFORE AFTER IDS...: each item keeps its first_observed and has a later since in AFTER
        b = {i["id"]: i for i in json.load(open(sys.argv[2]))["items"]}
        a = {i["id"]: i for i in json.load(open(sys.argv[3]))["items"]}
        bad = [i for i in sys.argv[4:] if i not in a or i not in b or a[i]["first_observed"] != b[i]["first_observed"]
               or not a[i]["since"] > b[i]["since"]]
        print("ok" if not bad else "not restarted: %s" % " ".join(bad))
    elif cmd == "treesum":  # OUT TOP...: OUT lists every file (size, mtime, mode, hash) and folder under each TOP
        with open(sys.argv[2], "w") as out:
            for top in sys.argv[3:]:
                for d, dirs, files in os.walk(top):
                    dirs.sort()
                    for f in sorted(files):
                        p = os.path.join(d, f)
                        st = os.lstat(p)
                        h = ""
                        if os.path.isfile(p) and not os.path.islink(p):
                            with open(p, "rb") as fh:
                                h = hashlib.sha256(fh.read()).hexdigest()
                        print(p, st.st_size, st.st_mtime_ns, oct(st.st_mode), h, file=out)
                    for x in dirs:
                        st = os.lstat(os.path.join(d, x))
                        print(os.path.join(d, x) + "/", st.st_mtime_ns, oct(st.st_mode), file=out)
    elif cmd == "waitfor":  # FILE e|s SECONDS [PID]: waits (0.05 s steps, SECONDS at most) until FILE exists (e) or holds
        # something (s), or until process PID is gone; exit 0 when FILE then passes the test
        path, test, end = sys.argv[2], sys.argv[3], time.time() + float(sys.argv[4])
        pid = int(sys.argv[5]) if len(sys.argv) > 5 else None
        there = lambda: os.path.exists(path) and (test == "e" or os.path.getsize(path) > 0)
        while not there() and (pid is None or alive(pid)) and time.time() < end:
            time.sleep(0.05)
        sys.exit(0 if there() else 1)
    elif cmd == "served":   # OUT PID SECONDS: waits (0.05 s steps, SECONDS at most) while process PID lives until OUT holds
        # the pairing URL; prints "PORT CODE" as OUT gives them (each "" when absent)
        path, pid, end = sys.argv[2], int(sys.argv[3]), time.time() + float(sys.argv[4])
        def content():
            try:
                return open(path, errors="replace").read()
            except OSError:
                return ""
        while "pairing URL" not in content() and alive(pid) and time.time() < end:
            time.sleep(0.05)
        lines = content().splitlines()
        found = lambda pat: next((m.group(1) for m in (re.match(pat, x) for x in lines) if m), "")
        print(found(r".* at http://127\.0\.0\.1:([0-9][0-9]*)/$") + " " + found(r".*pairing URL.*/pair/([^ ]*)$"))
    elif cmd == "wst":      # PORT COOKIE PATH RUN STATE SECONDS: GETs PATH (kept as $T/g.html) until RUN shows STATE, for
        # at least SECONDS*10 reads 0.1 s apart and 2.5*SECONDS; prints the last state seen ("HTTP <code>" for a failed GET)
        port, cookie, path, run, want, sec = (int(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6],
                                              float(sys.argv[7]))
        n, end, k = int(sec * 10), time.time() + 2.5 * sec, 0
        while True:
            err, data = fetch(port, cookie, path)
            if err is None:
                open(T + "/g.html", "wb").write(data)
                last = state(parse(T + "/g.html"), run)
            else:
                last = err
            k += 1
            if last == want or (k >= n and time.time() >= end):
                break
            time.sleep(0.1)
        print(last)
def serve():                   # one request per line (its words end in \x1f); each answer ends with \x1e<exit code>
    import io, traceback
    out = sys.stdout
    for line in sys.stdin:
        sys.argv[1:] = line.rstrip("\n").split("\x1f")[:-1]
        sys.stdout = buf = io.StringIO()
        rc = 0
        try:
            main()
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else 0 if e.code is None else 1
            if isinstance(e.code, str):
                print(e.code, file=sys.stderr)
        except Exception:
            traceback.print_exc()
            rc = 1
        finally:
            sys.stdout = out
        text = buf.getvalue()
        out.write(text if not text or text.endswith("\n") else text + "\n")
        out.write("\x1e%d\n" % rc)
        out.flush()
if sys.argv[1] == "serve":
    serve()
else:
    main()
PY
cat > "$T/fx.py" <<'PY'
import hashlib, importlib.util, json, os, platform, sys, tempfile
def kv(args):
    out = {}
    for a in args:
        k, _, v = a.partition("=")
        try:
            out[k] = json.loads(v)
        except ValueError:
            out[k] = v
    return out
def wjson(path, obj):                       # replaced whole, as Concord 3.4 writes its records and locks
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".fx.")
    with os.fdopen(fd, "w") as fh:
        json.dump(obj, fh)
    os.replace(tmp, path)
def holders(lock):
    try:
        return json.load(open(lock))["holders"]
    except (OSError, ValueError, KeyError):
        return []
LOADED = {}
def main():
    cmd, a = sys.argv[1], sys.argv[2:]
    if cmd == "ident":        # PID: the dispatcher's process_identity of PID (concord.py loads once per process)
        if "d" not in LOADED:
            spec = importlib.util.spec_from_file_location("d", os.environ["T"] + "/concord/concord.py")
            LOADED["d"] = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(LOADED["d"])
        print(json.dumps(LOADED["d"].process_identity(int(a[0]))))
    elif cmd == "fake":       # PID [NS]: an identity of this platform's shape for a process this test makes up
        pid = int(a[0])
        if platform.system() == "Darwin":
            i = {"pid": pid, "unique_id": 777000 + pid, "start_us": 1700000000000000 + pid}
        else:
            i = {"pid": pid, "boot_id": "6e0c2f1a-0000-4000-8000-00000000a2a2", "pid_ns": None, "start_ticks": 4000 + pid}
        if len(a) > 1 and a[1]:
            i["pid_ns"] = a[1]
        print(json.dumps(i))
    elif cmd == "alter":      # JSON: the identity of another process that got the same pid
        i = json.loads(a[0])
        for k in ("unique_id", "start_us", "start_ticks"):
            if isinstance(i.get(k), int):
                i[k] += 1
        print(json.dumps(i))
    elif cmd == "null":       # PID: an identity whose every field could not be read
        i = {"pid": int(a[0]), "unique_id": None, "start_us": None} if platform.system() == "Darwin" else \
            {"pid": int(a[0]), "boot_id": None, "pid_ns": None, "start_ticks": None}
        print(json.dumps(i))
    elif cmd == "state":      # RUNDIR K=V...: the start state
        wjson(os.path.join(a[0], "state.json"), {"run_id": os.path.basename(a[0]), **kv(a[1:])})
    elif cmd == "meta":       # RUNDIR K=V...: the closing record
        wjson(os.path.join(a[0], "meta.json"), {"run_id": os.path.basename(a[0]), **kv(a[1:])})
    elif cmd == "partial":    # RUNDIR: a closing record cut off mid-write (3.3.0 writes it in place)
        with open(os.path.join(a[0], "meta.json"), "w") as fh:
            fh.write('{"run_id": "%s", "seconds": 4' % os.path.basename(a[0]))
    elif cmd == "launch":     # RUNDIR K=V...: the launch record
        wjson(os.path.join(a[0], "launch.json"), {"run_id": os.path.basename(a[0]), **kv(a[1:])})
    elif cmd == "hold":       # LOCK RUN K=V...: add the run's holder to a checkout's lock
        h = {"pid": None, "child": None, "run": a[1], "manual": False, "repo": "", "files": [], "shared": []}
        h.update(kv(a[2:]))
        wjson(a[0], {"holders": [x for x in holders(a[0]) if x.get("run") != a[1]] + [h]})
    elif cmd == "release":    # LOCK RUN: remove the run's holder; the file goes with its last holder
        keep = [x for x in holders(a[0]) if x.get("run") != a[1]]
        if keep:
            wjson(a[0], {"holders": keep})
        elif os.path.exists(a[0]):
            os.remove(a[0])
def serve():                   # one request per line (its words end in \x1f); each answer ends with \x1e<exit code>
    import io, traceback
    out = sys.stdout
    for line in sys.stdin:
        sys.argv[1:] = line.rstrip("\n").split("\x1f")[:-1]
        sys.stdout = buf = io.StringIO()
        rc = 0
        try:
            main()
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else 0 if e.code is None else 1
            if isinstance(e.code, str):
                print(e.code, file=sys.stderr)
        except Exception:
            traceback.print_exc()
            rc = 1
        finally:
            sys.stdout = out
        text = buf.getvalue()
        out.write(text if not text or text.endswith("\n") else text + "\n")
        out.write("\x1e%d\n" % rc)
        out.flush()
if sys.argv[1] == "serve":
    serve()
else:
    main()
PY
cat > "$T/procs.py" <<'PY'
import importlib.util, json, os, sys, time
def ident(pid):
    spec = importlib.util.spec_from_file_location("d", os.environ["T"] + "/concord/concord.py")
    d = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(d)
    return d.process_identity(pid)
def write(path, text):
    with open(path + ".tmp", "w") as fh:
        fh.write(text)
    os.replace(path + ".tmp", path)
cmd, a = sys.argv[1], sys.argv[2:]
if cmd == "group":        # PGIDFILE: a process group leader (its pid is its group id) that sleeps
    os.setsid()
    write(a[0], str(os.getpid()))
    time.sleep(3600)
elif cmd == "orphan":     # PGIDFILE MEMBERFILE: a group whose leader exits while a member sleeps on
    if os.fork():
        sys.exit(0)
    os.setsid()
    member = os.fork()
    if member == 0:
        time.sleep(3600)
        os._exit(0)
    write(a[1], str(member))
    write(a[0], str(os.getpid()))
    os._exit(0)
elif cmd == "zombie":     # PARENTFILE ZPIDFILE IDENTFILE: a child that exits after 1 s and is never reaped
    child = os.fork()
    if child == 0:
        time.sleep(1)
        os._exit(0)
    write(a[2], json.dumps(ident(child)))
    write(a[1], str(child))
    write(a[0], str(os.getpid()))
    time.sleep(3600)
PY
# pyserve NAME IN OUT SCRIPT: SCRIPT (t.py, fx.py) runs as one python3 process for the whole suite, reading requests on
# file descriptor IN; ask NAME IN OUT ARGS... sends one and prints its answer, with the output and exit code a run of
# SCRIPT ARGS of its own gives. An answer that has not come after 600 s stops the helper.
# ask reads the whole answer before it prints it, so a reader that stops early leaves nothing in the pipe; two requests
# to one helper must never be in flight at once (not in two parts of one pipeline): they share its pipes.
# The helper is no job of this shell (cleanup kills it through its pid file, as the stand-ins).
pyserve(){ mkfifo "$T/$1.in" "$T/$1.out" || { echo "setup failed: the $1 pipes"; exit 1; }
  ( "$PY" -B "$4" serve < "$T/$1.in" > "$T/$1.out" & echo $! > "$T/k.helper-$1.pid" )
  eval "exec $2> \"\$T/$1.in\" $3< \"\$T/$1.out\""; read -r "HP_$1" < "$T/k.helper-$1.pid"; }
ask(){ local name=$1 fin=$2 fout=$3 line pid out=; shift 3; eval "pid=\${HP_$name:-}"
  [ ! -e "$T/$name.dead" ] && [ -n "$pid" ] && kill -0 "$pid" 2> /dev/null || { echo "$name: the helper process is gone" >&2; return 1; }
  printf '%s\037' "$@" >&$fin; printf '\n' >&$fin
  while IFS= read -r -t 600 line <&$fout; do
    case "$line" in $'\036'*) printf '%s' "$out"; return "${line#?}";; esac
    out="$out$line"$'\n'
  done
  : > "$T/$name.dead"; echo "$name: no answer to: $*" >&2; return 1; }
tp(){ ask t 7 8 "$@"; }
fx(){ ask fx 5 6 "$@"; }
# sin NAME: a stand-in process (sleep) whose parent is init, so that its death is never a zombie; pid in $T/k.NAME.pid
# Stand-ins live an hour, longer than any run of the suite (a loaded CI runner took over five minutes to reach
# the middle of L); cleanup kills them at exit.
sin(){ ( sleep 3600 > /dev/null 2>&1 & echo $! > "$T/k.$1.pid" ); }
# grp NAME: a stand-in process group leader; its pid (= its group id) in $T/k.NAME.pgid
grp(){ ( "$PY" -B "$T/procs.py" group "$T/k.$1.pgid" > /dev/null 2>&1 & ); wfile "$T/k.$1.pgid"; }
pidof_(){ local p; read -r p < "$T/k.$1.pid"; printf '%s\n' "$p"; }
# dead: a pid whose process has exited and been reaped
dead(){ local p; ( sleep 0 & echo $! > "$T/dead.pid"; wait ); read -r p < "$T/dead.pid"; printf '%s\n' "$p"; }
wfile(){ tp waitfor "$1" s 15; }                  # up to 15 s for FILE to hold something
# readyfor PID FILE: up to 45 s for FILE to appear while process PID lives
readyfor(){ tp waitfor "$2" e 45 "$1"; }
# serve NAME ARGS...: start `govern.py serve ARGS` in the background (env from SERVE_ENV); sets SPID, PORT, CODE once it
# prints its pairing URL (90 s at most, while it lives)
serve(){ local name=$1 pc; shift
  env ${SERVE_ENV:-} "$PY" "$T/concord/govern.py" serve "$@" > "$T/srv.$name.out" 2> "$T/srv.$name.err" & SPID=$!
  echo $SPID > "$T/k.srv.$name.pid"
  pc=$(tp served "$T/srv.$name.out" "$SPID" 90); PORT=${pc%% *}; CODE=${pc#* }
  [ -n "$PORT" ] && [ -n "$CODE" ]; }
req(){ tp req "$PORT" "$@"; }
# hdr NAME: that header (lower case) of the last response, "" when absent; hok: the last response carries the
# security headers. Both read what req saved, so they start no process.
hdr(){ local v=""; [ -f "$T/r.hdr.$1" ] && IFS= read -r v < "$T/r.hdr.$1"; printf '%s\n' "$v"; }
hok(){ local v=""; [ -f "$T/r.hok" ] && IFS= read -r v < "$T/r.hok"; [ "$v" = ok ]; }
# pair: exchange CODE for the session cookie; CK holds "name=value"
pair(){ req GET "/pair/$CODE" > /dev/null; CK=$(hdr set-cookie); CK=${CK%%;*}; [ -n "$CK" ]; }
spg(){ echo "/tasks/$1/sessions/unknown/index.html"; }
gq(){ local path=$1; shift; tp get "$PORT" "$CK" "$path" "$@"; }
# gqm [after=observed|after=probed] VAR= PATH QUERY ARGS... ...: many page, /state and file reads in one process (t.py
# m), each into its VAR; a VAR the helper does not set reads "m failed"
gqm(){ local a o
  for a in "$@"; do case "$a" in *[!A-Za-z0-9_=]*|=*) ;; *=) eval "${a%=}='m failed'";; esac; done
  o=$(tp m "$PORT" "$CK" "$@"); eval "$o"; }
st(){ gq "$(spg "$2")" state "$1"; }      # RUN TASK: the run's state on its session page
# waitst RUN TASK STATE [SECONDS]: wait for STATE (default 5 s; t.py wst); LAST holds the last state seen
waitst(){ LAST=$(tp wst "$PORT" "$CK" "$(spg "$2")" "$1" "$3" "${4:-5}"); [ "$LAST" = "$3" ]; }
stj(){ tp state "$PORT" "$CK" > /dev/null; }
ITEMS="' '.join(sorted(i['id'] for i in m.get('items', [])))"
version(){ gqm _V= /state "m.get('version')"; printf '%s\n' "$_V"; }
items(){ gqm _I= /state "$ITEMS"; printf '%s\n' "$_I"; }
tree_sum(){ tp treesum "$@"; }                 # tree_sum OUT TOP...: every file and folder under each TOP into OUT
G=(git -c user.email=t@t -c user.name=t -c init.defaultBranch=main -c commit.gpgsign=false)

CANBIND=yes
"$PY" -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(1)' 2> /dev/null || CANBIND=no
if [ $CANBIND = no ]; then
  for s in S L D O R; do sel $s && echo "  SKIP $s: local port binding is refused here (a sandbox); run with it off"; done
  SEL=$(echo "$SEL" | tr -d 'SLDOR')
fi
if sel S || sel L || sel D || sel O || sel R; then pyserve t 7 8 "$T/t.py"; pyserve fx 5 6 "$T/fx.py"; fi

# ---------- the fixture records for S, L, O and R: one repository, two worktrees, one task (TL) and another (TL2) ----------
if sel S || sel L || sel O || sel R; then
LV="$T/lv"; LVW="$T/lv-wt"; mkdir -p "$LV"
( cd "$LV" && "${G[@]}" init -q && printf 'x\n' > a.txt && "${G[@]}" add a.txt && "${G[@]}" commit -qm init \
  && "${G[@]}" worktree add -q "$LVW" -b lvw ) > /dev/null 2>&1 || { echo "setup failed: fixture repository"; exit 1; }
REC="$LV/.git/concord"; ML="$LV/.git/concord.lock"; WL="$LV/.git/worktrees/lv-wt/concord.lock"
[ -d "$LV/.git/worktrees/lv-wt" ] || { echo "setup failed: no worktree git dir"; exit 1; }
TL=a2a2a2a2a2a2a201; TL2=a2a2a2a2a2a2a202
NOW=$(date +%s)
NS=$(readlink /proc/self/ns/pid 2> /dev/null || true)
cat > "$LV/PLAN_L.md" <<'EOF'
# Plan L

## Phase 1 - live
Executor: qwen
Files: one.txt

## Phase 7 - later
Executor: qwen
Files: seven.txt

## Passes
```text
Phase 1 qwen 20 min ──> Phase 7 qwen 5 min
```
EOF
# mk NAME PHASE K=V...: the start state of run lv-NAME of task TL
mk(){ local n=$1 ph=$2; shift 2
  fx state "$REC/lv-$n" ticket=$TL repo="$LV" plan=PLAN_L.md phase=$ph started=$((NOW - 300 + ph)) name=qwen model=fake/m "$@"; }
for n in c33 c34 gap kil la1w reu unr zomd run rune aer lv3; do sin $n; done
grp lv3g; grp lv3x2
"$PY" -B "$T/procs.py" orphan "$T/k.og.pgid" "$T/k.ogm.pid"; wfile "$T/k.ogm.pid"; wfile "$T/k.og.pgid"
( "$PY" -B "$T/procs.py" zombie "$T/k.zp.pid" "$T/zomb.pid" "$T/zomb.ident" > /dev/null 2>&1 & ); wfile "$T/k.zp.pid"
for n in c33 c34 gap kil la1w reu unr zomd run rune aer lv3; do wfile "$T/k.$n.pid"; done
DEAD1=$(dead); DEAD2=$(dead); DEAD3=$(dead)
id_(){ fx ident "$(pidof_ $1)"; }
# c33: Concord 3.3.0 close order (report.md, then meta.json in place); a live holder without any recorded identity
mk c33 2; fx hold "$ML" lv-c33 pid=$(pidof_ c33) repo="$LV"
# c34: v3.4 close order (meta.json, then report.md), holder in the worktree's own lock
mk c34 3 dispatcher_identity="$(id_ c34)"; fx hold "$WL" lv-c34 pid=$(pidof_ c34) repo="$LVW"
# gap: --abort releases the holder, then writes the marker. Its own repository (task TG), served by a server whose
# probe interval outlasts a slow read, so that the read in the gap falls inside the provisional interval on a loaded host
GV="$T/gv"; mkdir -p "$GV"; RECG="$GV/.git/concord"; MLG="$GV/.git/concord.lock"; TG=a2a2a2a2a2a2a203
( cd "$GV" && "${G[@]}" init -q && printf 'x\n' > a.txt && "${G[@]}" add a.txt && "${G[@]}" commit -qm init ) > /dev/null 2>&1 \
  || { echo "setup failed: abort-gap repository"; exit 1; }
fx state "$RECG/lv-gap" ticket=$TG repo="$GV" plan=PLAN_G.md phase=4 started=$((NOW - 296)) name=qwen model=fake/m \
  dispatcher_identity="$(id_ gap)"
fx hold "$MLG" lv-gap pid=$(pidof_ gap) repo="$GV"
# kil: a dispatcher killed between its two closing writes (meta.json written, report.md not)
mk kil 5 dispatcher_identity="$(id_ kil)"; fx hold "$ML" lv-kil pid=$(pidof_ kil) repo="$LV"
fx meta "$REC/lv-kil" seconds=10 executor_cost=null executor_tokens=null
# la1: 3.3.0 --abort while its worker lives on (the worker's pid is in no record)
mk la1 6; printf '%s\n' "$((NOW - 60)).5" > "$REC/lv-la1/aborted"
# reu: the holder's pid now belongs to another process (a different identity)
mk reu 8 dispatcher_identity="$(fx alter "$(id_ reu)")"; fx hold "$ML" lv-reu pid=$(pidof_ reu) repo="$LV"
# unr: the recorded identity could not be read when it was recorded
mk unr 9 dispatcher_identity="$(fx null "$(pidof_ unr)")"; fx hold "$ML" lv-unr pid=$(pidof_ unr) repo="$LV"
# zom: the executor is a zombie; the dispatcher lives
ZP=$(< "$T/zomb.pid"); mk zom 10 dispatcher_identity="$(id_ zomd)"
fx launch "$REC/lv-zom" executor_pid=$ZP executor_identity="$(< "$T/zomb.ident")" harness_group=$ZP
fx hold "$ML" lv-zom pid=$(pidof_ zomd) child=$ZP repo="$LV"
# lv3: 3.3.0 holder (pid and child, no identity); lv3x and lv3x2 are a descendant in groups of their own
mk lv3 11; fx hold "$ML" lv-lv3 pid=$(pidof_ lv3) child=$(< "$T/k.lv3g.pgid") repo="$LV"
# grp: the dispatcher is gone; only the harness group remains, its leader exited
mk grp 12; fx hold "$ML" lv-grp pid=$DEAD1 child=$(< "$T/k.og.pgid") repo="$LV"
# epm, idd, idx, nsp: pids 4194390-4194395 answer only through the injected probe results. They lie above any real
# pid (macOS stops at 99999, Linux at 4194304), so a stand-in that got one could not take an injected result.
mk epm 13 dispatcher_identity="$(fx fake 4194390 "$NS")"; fx hold "$ML" lv-epm pid=4194390 repo="$LV"
mk idd 14 dispatcher_identity="$(fx fake 4194391 "$NS")"; fx hold "$ML" lv-idd pid=4194391 child=4194392 repo="$LV"
fx launch "$REC/lv-idd" executor_pid=4194392 executor_identity="$(fx fake 4194392 "$NS")" harness_group=4194392
mk idx 15 dispatcher_identity="$(fx fake 4194393 "$NS")"; fx hold "$ML" lv-idx pid=4194393 child=4194394 repo="$LV"
fx launch "$REC/lv-idx" executor_pid=4194394 executor_identity="$(fx fake 4194394 "$NS")" harness_group=4194394
mk nsp 16 dispatcher_identity="$(fx fake 4194395 'pid:[1]')"; fx hold "$ML" lv-nsp pid=4194395 repo="$LV"
cat > "$T/probes.json" <<EOF
{"pids": {"4194390": {"signal": "EPERM", "identity": "EPERM"},
          "4194391": {"signal": "EPERM", "identity": "EPERM"},
          "4194392": {"signal": "EPERM", "identity": $(fx fake 4194392 "$NS")},
          "4194393": {"signal": "EPERM", "identity": "EPERM"},
          "4194394": {"signal": "EPERM", "identity": $(fx alter "$(fx fake 4194394 "$NS")")},
          "4194395": {"signal": "ESRCH", "identity": "ESRCH"}},
 "groups": {"4194392": "EPERM", "4194394": "EPERM"}}
EOF
# man: a manual holder (--begin)
mk man 17 dispatcher_identity="$(fx fake $DEAD2 "$NS")"; fx hold "$ML" lv-man manual=true repo="$LV"
# end: no closing record, no marker, no holder (rule 5)
mk end 18 dispatcher_identity="$(fx fake $DEAD2 "$NS")"
# aer: an abort whose executor still runs; agn: an abort whose dispatcher and harness group are gone
mk aer 19 dispatcher_identity="$(fx fake $DEAD2 "$NS")"; printf '%s\n' "$((NOW - 40)).5" > "$REC/lv-aer/aborted"
fx launch "$REC/lv-aer" executor_pid=$(pidof_ aer) executor_identity="$(id_ aer)" harness_group=$(pidof_ aer)
mk agn 20 dispatcher_identity="$(fx fake $DEAD2 "$NS")"; printf '%s\n' "$((NOW - 30)).5" > "$REC/lv-agn/aborted"
fx launch "$REC/lv-agn" executor_pid=$DEAD3 executor_identity="$(fx fake $DEAD3 "$NS")" harness_group=$DEAD3
# run: phase 1 running for 95 s
fx state "$REC/lv-run" ticket=$TL repo="$LV" plan=PLAN_L.md phase=1 started=$((NOW - 95)) name=qwen model=fake/m \
  dispatcher_identity="$(id_ run)"
fx launch "$REC/lv-run" executor_pid=$(pidof_ rune) executor_identity="$(id_ rune)" harness_group=$(pidof_ rune)
fx hold "$ML" lv-run pid=$(pidof_ run) child=$(pidof_ rune) repo="$LV"
# TL2: another task with one closed run; step B's decisions for TL (one hold with markup in it, one relayed refusal)
fx state "$REC/lv2-done" ticket=$TL2 repo="$LV" plan=PLAN_L2.md phase=1 started=$((NOW - 500)) name=qwen model=fake/m
printf '# Report lv2-done\n' > "$REC/lv2-done/report.md"; fx meta "$REC/lv2-done" seconds=5 verdict=PASS verdict_at=$((NOW - 400))
mkdir -p "$REC/governance"
cat > "$REC/governance/decisions.jsonl" <<EOF
{"id": "d1", "task": "$TL", "seq": 1, "kind": "hold", "assignment": "a1", "text": "<script>alert(1)</script> hold phase 2", "key": "k1", "source": "owner-page", "channel": {"mode": "advisory", "reason": "no enforced approval exists"}, "expected_seq": 0, "at": $((NOW - 200)), "release_condition": "owner", "affected": ["a1"]}
{"id": "d2", "task": "$TL", "seq": null, "kind": "refusal", "request_kind": "user-approved", "assignment": "a1", "phase": "2", "text": "use blue", "key": null, "source": "relayed", "channel": {"mode": "advisory", "reason": "cmux", "cmux_workspace": "ws-7"}, "at": $((NOW - 150)), "refused": "relayed words lift nothing on a governed ticket: no DRIFT BLOCK lift and no hold release"}
EOF
SERVE_ENV="CONCORD_GOVERN_TEST_PROBES=$T/probes.json XDG_STATE_HOME=$T/state"
if ! serve lv --repo "$LV" --poll 0.2 --probe 1; then
  bad "govern.py serve starts and prints its pairing URL"; sed -n '1,5p' "$T/srv.lv.out" "$T/srv.lv.err"
  SEL=$(echo "$SEL" | tr -d 'SLOR')
fi
LOG="$T/state/concord/observations.jsonl"
fi

if sel S; then echo "== S. the server: pairing, session, Host, write gate, headers, exit codes"
grep -qxF "govern.py: serving $REC at http://127.0.0.1:$PORT/" "$T/srv.lv.out" \
  && grep -qxF "govern.py: observation log: $LOG" "$T/srv.lv.out" \
  && ok "serve prints the records it serves, the loopback URL and the observation log" || { bad "serve output"; head -5 "$T/srv.lv.out"; }
S1=$(req GET /pair/AAAAwrongcode); W1=$(hdr set-cookie); B1=$(< "$T/r.body")
S2=$(req GET "/pair/$CODE" "host=evil.example:$PORT"); W2=$(hdr set-cookie)
[ "$S1" = 403 ] && [ -z "$W1" ] && ! has "$B1" "$TL" && [ "$S2" = 403 ] && [ -z "$W2" ] \
  && ok "a wrong pairing code, and the right one under a Host outside the allow-list, are refused without a cookie or task data" \
  || bad "pairing refusals: $S1 '$W1' / $S2 '$W2'"
S3=$(req GET /); S3b=$(req GET /state)
S3c=$(req GET "/evidence/$TL/0123456789abcdef"); S3d=$(req GET "/tasks/$TL/index.html")
[ "$S3" = 403 ] && [ "$S3b" = 403 ] && [ "$S3c" = 403 ] && [ "$S3d" = 403 ] \
  && ok "before pairing, pages, the state route and evidence are refused" || bad "unpaired: $S3 $S3b $S3c $S3d"
HOK=""; hok || HOK="403"
S4=$(req GET "/pair/$CODE"); C4=$(hdr set-cookie); L4=$(hdr location); B4=$(< "$T/r.body"); hok || HOK="$HOK 303"
CK=${C4%%;*}
starts "$CK" "govern_$PORT=" && has "$C4" "HttpOnly" && has "$C4" "SameSite=Strict" && has "$C4" "Path=/" && [ "$S4" = 303 ] \
  && [ "$L4" = / ] && ! has "$B4" "$TL" && ! has "$B4" "Plan L" \
  && ok "the pairing URL answers 303 to / with an HttpOnly, SameSite=Strict session cookie, and serves no task data" \
  || bad "pairing: $S4 '$C4' '$L4'"
S6=$(req GET "/pair/$CODE"); W6=$(hdr set-cookie)
[ "$S6" = 403 ] && [ -z "$W6" ] && ok "the pairing code works once: reusing it is refused" || bad "reuse: $S6 '$W6'"
S7=$(req GET / "cookie=govern_$PORT=forged"); S7b=$(req GET / "cookie=$CK" "host=evil.example:$PORT")
S7c=$(req GET /state "cookie=$CK" "host=evil.example"); S7d=$(req GET / "cookie=$CK" "host=localhost:$PORT"); B7=$(< "$T/r.body")
hok || HOK="$HOK 200"
[ "$S7" = 403 ] && [ "$S7b" = 403 ] && [ "$S7c" = 403 ] && [ "$S7d" = 200 ] && has "$B7" "$TL" && has "$B7" "Open items" \
  && ok "a forged cookie and a Host outside the allow-list are refused; the paired session loads the inbox (its task, open items), also as localhost:PORT" \
  || bad "session/host: $S7 $S7b $S7c $S7d"
[ "$(req GET /nope "cookie=$CK")" = 404 ] && hok || HOK="$HOK 404"
S9=$(req POST / "cookie=$CK" "hdr=X-Concord-Govern:1" "origin=http://127.0.0.1:$PORT"); hok || HOK="$HOK 405"
[ -z "$HOK" ] && ok "every response (200, 303, 403, 404, 405) carries a content security policy that allows scripts only from the server, nosniff, no-referrer, no-store and DENY" \
  || bad "security headers missing on:$HOK ($(< "$T/r.hok"))"
# the other refusals of the write gate (no session, no custom header, a foreign Origin) are govern_steer_test.sh W4's
W2=$(req POST / "cookie=$CK" "hdr=X-Concord-Govern:1")
[ "$W2" = 403 ] && [ "$S9" = 405 ] \
  && ok "a write with the session cookie and the custom header but no Origin is refused (403); one that passes the gate gets 405, as A2 has no write route" \
  || bad "write gate: no Origin $W2, a write through the gate $S9"
mkdir -p "$T/notgit"
"$PY" "$T/concord/govern.py" serve --repo "$T/notgit" > "$T/e1.out" 2>&1; E1=$?
( "$PY" -c 'import socket, sys, time
s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(1)
open(sys.argv[1] + ".tmp", "w").write(str(s.getsockname()[1])); import os; os.replace(sys.argv[1] + ".tmp", sys.argv[1]); time.sleep(60)' "$T/busy.port" & echo $! > "$T/k.busy.pid" )
wfile "$T/busy.port"
"$PY" "$T/concord/govern.py" serve --repo "$LV" --port "$(< "$T/busy.port")" > "$T/e2.out" 2>&1; E2=$?
XDG_STATE_HOME="$LV/.git/x" "$PY" "$T/concord/govern.py" serve --repo "$LV" > "$T/e3.out" 2>&1; E3=$?
"$PY" "$T/concord/govern.py" serve --repo "$LV" --poll 0 > "$T/e4.out" 2>&1; E4=$?
"$PY" "$T/concord/govern.py" serve --repo "$LV" --probe inf --port "$(< "$T/busy.port")" > "$T/e5.out" 2>&1; E5=$?
[ $E1 = 2 ] && grep -qF "not inside a git repository" "$T/e1.out" && [ $E2 = 2 ] && grep -qF "cannot listen" "$T/e2.out" \
  && [ $E3 = 2 ] && grep -qF "observations.jsonl" "$T/e3.out" && [ $E4 = 2 ] && ! grep -q "pairing URL" "$T/e2.out" "$T/e3.out" \
  && [ $E5 = 2 ] && grep -qF "at most 3600" "$T/e5.out" \
  && ok "serve exits 2 for a --repo outside git, a port it cannot listen on, an observation log inside the Git metadata, a poll of 0, a probe of inf" \
  || { bad "exit codes: $E1 $E2 $E3 $E4 $E5"; tail -n 2 "$T"/e[12345].out; }
fi
if [ -z "${CK:-}" ] && { sel L || sel O || sel R; }; then pair || bad "pairing"; fi

if sel L; then echo "== L. run states over fixture records (rules 1 to 5)"
SPG=$(spg $TL); TP="/tasks/$TL/index.html"
# exread NAME...: one read of the session page gives each run lv-NAME's state (ST_NAME) and its state fact (SF_NAME)
exread(){ local q=() n; for n in "$@"; do q+=("ST_$n=" "$SPG" state "lv-$n" "SF_$n=" "$SPG" fact "lv-$n" state); done; gqm "${q[@]}"; }
# ex NAME STATE MESSAGE [SECONDS]: lv-NAME shows STATE, as exread read it, or else within SECONDS (4 by default)
ex(){ local v=""; eval "v=\${ST_$1:-}"; unset "ST_$1"
  [ "$v" = "$2" ] && { ok "$3"; return 0; }
  unset "SF_$1"; waitst "lv-$1" $TL "$2" "${4:-4}" && ok "$3" || bad "$3 (lv-$1 shows '$LAST', not $2)"; }
# sf NAME: lv-NAME's state fact, from the same read as the state ex accepted, or read now
sf(){ if eval "[ -n \"\${SF_$1+set}\" ]"; then eval "printf '%s\n' \"\$SF_$1\""; else gq "$SPG" fact "lv-$1" state; fi; }
exread c33 la1 reu unr zom lv3 grp epm idd idx nsp man aer agn run end
ex c33 holder-unverified "a live 3.3.0 holder without any recorded identity shows holder present, worker unverified, never running"
F=$(sf c33); has "$F" identity && ok "  ... and names the missing identity as the cause" || bad "c33 cause: $F"
ex la1 abort-recorded-end-unverified "legacy abort (3.3.0) that left its worker alive: abort recorded, end unverified, never a confirmed end"
ex reu holder-gone "a pid that now has another identity (reused) is gone: dispatcher and harness group gone, never running"
ex unr holder-unverified "a recorded identity that could not be read leaves the holder unverified, never running"
ex zom dispatcher-active "a zombie executor never shows as running (the live dispatcher shows dispatcher active)"
ex lv3 holder-unverified "a live 3.3.0 holder with a pid and a harness group shows holder present, worker unverified"
ex grp holder-unverified "a harness group whose leader exited, beside a dispatcher that is gone, leaves the holder unverified"
F=$(sf grp); has "$F" group && ok "  ... and names the remaining process group" || bad "grp cause: $F"
ex epm holder-unverified "a pid that answers with a permission error stays holder present, worker unverified"
F=$(sf epm); has "$F" permission && ok "  ... and names the permission error as the cause" || bad "epm cause: $F"
ex idd executor-running "an identity read that succeeds and matches decides over a signal probe refused with EPERM: executor running"
ex idx holder-unverified "an identity read that succeeds but differs, under EPERM, never shows as running"
ex nsp holder-unverified "a dispatcher recorded in another PID namespace stays unverified, even when its pid gives no such process here"
F=$(sf nsp); has "$F" namespace && ok "  ... and names the PID namespace" || bad "nsp cause: $F"
ex man opened-unverified "a manual holder (--begin) shows opened, worker unverified"
ex aer abort-recorded-executor-running "an abort whose recorded executor still matches a live process shows executor still running"
ex agn abort-recorded-gone "an abort whose dispatcher and harness group are confirmed gone says so"
ex run executor-running "a run whose executor identity matches a live process shows executor running"
t0=$(date +%s)
gqm RW= "$SPG" when lv-run state RC= "$SPG" fact lv-run executor_cost RT= "$SPG" fact lv-run executor_tokens \
  EL= "$TP" pfact 1 elapsed EW= "$TP" pwhen 1 elapsed
t1=$(date +%s)
starts "$RW" "observed at" && ok "  ... and its state says when it was observed" || bad "observed: '$RW'"
[ "$RC" = "not yet recorded" ] && [ "$RT" = "not yet recorded" ] \
  && ok "  ... its tokens and cost show not yet recorded until it closes" || bad "open usage: '$RC' '$RT'"
ES=$(printf '%s' "$EL" | sed -n 's/^elapsed \([0-9][0-9]*\) min \([0-5][0-9]\) s of 20 min estimated$/\1 \2/p'); EOK=no
if [ -n "$ES" ]; then E=$(( ${ES% *} * 60 + 10#${ES#* } )); [ $E -ge $((t0 - NOW + 95 - 1)) ] && [ $E -le $((t1 - NOW + 95 + 1)) ] && EOK=yes; fi
[ $EOK = yes ] && starts "$EW" "observed at" \
  && ok "the running phase shows its elapsed time (since the run's start) against the estimate of the plan's Passes block" || bad "elapsed: '$EL' '$EW'"
ex end ended-not-recorded "a run with no close, no marker and no holder shows ended, outcome not recorded" 4
# lv-end has been seen since the monitor's first cycle: provisional only while that is less than one probe interval ago
k=0; while gqm PV= "$SPG" prov lv-end SV= "$SPG" state lv-end; [ "$PV" = yes ] && [ $k -lt 50 ]; do sleep 0.1; k=$((k+1)); done
[ "$PV" != yes ] && [ "$SV" = ended-not-recorded ] \
  && ok "  ... no longer provisional once it outlasts one probe interval" || bad "end provisional: '$PV' '$SV'"
gqm I= /state "$ITEMS" IB= / inbox IT= "$TP" item silent-ended-not-recorded-lv-end
has "$I" silent-holder-gone-lv-reu && has "$I" silent-ended-not-recorded-lv-end && has "$I" silent-abort-executor-running-lv-aer \
  && ! has "$I" lv-c33 && ! has "$I" lv-epm && ! has "$I" lv-la1 && has "$IB" silent-holder-gone-lv-reu && [ "$IT" = yes ] \
  && ok "silent failures are open items on the state route, the inbox and the task page; unverified holders and old aborts are not" \
  || bad "items: $I / inbox: $IB / task page: $IT"
# both close orders pass through closing and end closed, never earlier
printf '# Report lv-c33\n\nPASS\n' > "$REC/lv-c33/report.md"
waitst lv-c33 $TL closing 3 && C1=ok || C1="report only: $LAST"
fx partial "$REC/lv-c33"
gqm after=observed S= "$SPG" state lv-c33; [ "$S" = closing ] || C1="partial meta: $S"   # a cycle that read the partial file
fx meta "$REC/lv-c33" seconds=4 executor_cost=null executor_tokens=null
waitst lv-c33 $TL closed-awaiting-verdict 3 || C1="complete: $LAST"
[ "$C1" = ok ] && ok "3.3.0 order: report.md, then a partly written meta.json, show closing; the complete pair shows closed" || bad "$C1"
fx meta "$REC/lv-c34" seconds=4 executor_cost=null executor_tokens=null
waitst lv-c34 $TL closing 3 && C2=ok || C2="meta only: $LAST"
printf '# Report lv-c34\n' > "$REC/lv-c34/report.md"
waitst lv-c34 $TL closed-awaiting-verdict 3 || C2="complete: $LAST"
gqm after=probed S= "$SPG" state lv-c34; [ "$S" = closed-awaiting-verdict ] || C2="lingering holder: $S"   # its holder probed since
[ "$C2" = ok ] && ok "v3.4 order: meta.json first shows closing; the pair shows closed, and outranks the holder still in the lock" || bad "$C2"
# the abort gap: the holder released before the marker is written. A server of its own, with a probe interval of 5 s:
# the provisional interval is one probe interval, and a read on a loaded host can take longer than the main server's 1 s
P0=$PORT; C0=$CK; S0=$SPID; GP=""; GA=""; I=""
if serve gap --repo "$GV" --poll 0.2 --probe 5 && pair; then
  waitst lv-gap $TG dispatcher-active 5 || GA="held: $LAST"
  fx release "$MLG" lv-gap
  waitst lv-gap $TG ended-not-recorded 4 && GP=$(tp q prov "$T/g.html" lv-gap)
  printf '%s\n' "$(date +%s).5" > "$RECG/lv-gap/aborted"
  [ -z "$GA" ] && { waitst lv-gap $TG abort-recorded-end-unverified 4 && GA=ok || GA=$LAST; }
  I=$(items)
  kill "$SPID" 2> /dev/null
else
  GA="the abort-gap server did not start: $(head -c 300 "$T/srv.gap.err")"
fi
PORT=$P0; CK=$C0; SPID=$S0
[ "${GP:-}" = yes ] && [ "$GA" = ok ] && ! has "$I" lv-gap && ! grep -qF lv-gap "$LOG" 2> /dev/null \
  && ok "a read between --abort releasing the holder and writing the marker shows ended, outcome not recorded (provisional), then abort recorded, and notifies no one" \
  || bad "abort gap: provisional=${GP:-} then=$GA items=$I"
# a dispatcher killed between its two closing writes (meta.json written, report.md not; closing while the holder
# lives is the v3.4 order above)
kill -9 "$(pidof_ kil)"
waitst lv-kil $TL close-incomplete 4 && has "$(items)" silent-close-incomplete-lv-kil \
  && ok "a dispatcher killed between its closing writes shows close incomplete once it is confirmed gone, as a silent failure" \
  || bad "killed between writes: $LAST"
# liveness: dispatcher and harness group die without any file change. Judged by the server's own probe rounds, not by
# wall time: once both are reaped, the first probe round must mark the run gone (tp gone kills them, and fails on a
# later round that leaves the run out), however slowly the rounds come under load.
X=$(< "$T/k.lv3x2.pgid")
GN=$(tp gone "$PORT" "$CK" silent-holder-gone-lv-lv3 30 "$(pidof_ lv3)" "$(< "$T/k.lv3g.pgid")")
gqm S3= "$SPG" state lv-lv3 X3= "$SPG" text
[ "$GN" = ok ] && [ "$S3" = holder-gone ] && ! printf '%s\n' "$X3" | grep -qw "$X" \
  && ok "a 3.3.0 run whose dispatcher and harness group die shows dispatcher and harness group gone from the first probe round after they are gone; a process in a group of its own that outlives both is not claimed" \
  || bad "liveness: $GN; state $S3"
fi

if sel O; then echo "== O. the observation log"
# O alone reads right after the server starts: wait (15 s at most) for lv-end's item, which opens (and is logged in the
# same monitor cycle) once the run has been seen for a probe interval, as L waits for it; after L the first read finds it
k=0; while I=$(items); ! has "$I" silent-ended-not-recorded-lv-end && [ $k -lt 150 ]; do sleep 0.1; k=$((k+1)); done
cp "$T/state.json" "$T/o-before.json"
OPEN=""; for i in silent-holder-gone-lv-reu silent-abort-executor-running-lv-aer silent-ended-not-recorded-lv-end; do has "$I" $i && OPEN="$OPEN $i"; done
gqm FIRST= jl "$LOG" "sorted(set(x['item'] for x in m if x.get('event') == 'first' and x.get('records') == '$REC'))" \
  PRES= jl "$LOG" "[x.get('present_at_start') for x in m if x.get('event') == 'first' and x.get('item') == 'silent-holder-gone-lv-reu']" \
  FO= jl "$LOG" "[x['first_observed'] for x in m if x.get('event') == 'first' and x.get('item') == 'silent-holder-gone-lv-reu']" \
  FS= js "$T/o-before.json" "[i['first_observed'] for i in m['items'] if i['id'] == 'silent-holder-gone-lv-reu']"
[ "$OPEN" = " silent-holder-gone-lv-reu silent-abort-executor-running-lv-aer silent-ended-not-recorded-lv-end" ] \
  && has "$FIRST" silent-holder-gone-lv-reu && has "$FIRST" silent-ended-not-recorded-lv-end && [ "$PRES" = "[True]" ] && [ "$FO" = "$FS" ] \
  && ok "the log records each silent failure once, when first observed (present at monitor start), beside the state route's time" \
  || bad "first: open=$OPEN first=$FIRST present=$PRES $FO/$FS"
kill -STOP $SPID; sleep 2.6; kill -CONT $SPID      # the stall itself: longer than two probe intervals
# the first cycle after the stall finds the gap: wait (10 s at most) for every open item's new stretch on the state route
k=0; while stj; R=$(tp stretch "$T/o-before.json" "$T/state.json" $OPEN); [ "$R" != ok ] && [ $k -lt 100 ]; do sleep 0.1; k=$((k+1)); done
GAPL=$(tp jl "$LOG" "len([x for x in m if x.get('event') == 'stretch' and x.get('reason') == 'probe gap' and x.get('item') == 'silent-holder-gone-lv-reu'])")
[ "$R" = ok ] && [ "$GAPL" -ge 1 ] 2> /dev/null && ok "after a gap between probes longer than two probe intervals, each open item starts a new stretch and keeps its first-observed time" \
  || bad "probe gap: $R, log lines $GAPL"
printf '%s\n' "$(date +%s).5" > "$REC/lv-end/aborted"
k=0; while I=$(items); has "$I" silent-ended-not-recorded-lv-end && [ $k -lt 100 ]; do sleep 0.1; k=$((k+1)); done
CL=$(tp jl "$LOG" "len([x for x in m if x.get('event') == 'cleared' and x.get('item') == 'silent-ended-not-recorded-lv-end'])")
! has "$I" silent-ended-not-recorded-lv-end && [ "$CL" = 1 ] && ok "an item that no longer applies (its marker landed) is cleared, once, in the log" \
  || bad "cleared: items=$I cleared=$CL"
cp "$T/state.json" "$T/o-mid.json"
kill -TERM $SPID; wait $SPID; TRC=$?
ln -s "$LV" "$T/lv-link"         # the restart reaches the same records through another path
if serve lv2 --repo "$T/lv-link" --poll 0.2 --probe 1 && pair; then
  # the first cycle, before the pairing URL, restores the open items from the log; wait (5 s at most) for their stretch
  k=0; while stj; R=$(tp stretch "$T/o-mid.json" "$T/state.json" silent-holder-gone-lv-reu silent-abort-executor-running-lv-aer)
    [ "$R" != ok ] && [ $k -lt 50 ]; do sleep 0.1; k=$((k+1)); done
  gqm RS= jl "$LOG" "len([x for x in m if x.get('event') == 'stretch' and x.get('reason') == 'monitor start' and x.get('item') == 'silent-holder-gone-lv-reu'])" \
    I2= /state "$ITEMS"
  [ $TRC = 0 ] && [ "$R" = ok ] && [ "$RS" = 1 ] && ! has "$I2" silent-ended-not-recorded-lv-end \
    && ok "SIGTERM exits 0; after a restart through a symbolic link to the checkout, each open item starts a new stretch, keeps its first-observed time, and a cleared item stays cleared" \
    || bad "restart: exit $TRC, $R, log $RS"
else bad "restart: serve did not start again"; fi
# a poll far longer than the probe interval: rounds keep the probe schedule (a server of its own, with its own log, so
# that the running server's log is untouched). With a 30 s poll and a 1 s probe interval, two rounds within 15 s come
# from the probe schedule only; a server whose rounds waited for the poll shows none. Judged by the rounds the server
# reports, not by the absence of a probe-gap line, which a machine stalled for two probe intervals rightly writes.
P0=$PORT; C0=$CK; S0=$SPID; D0=$CODE; E0=$SERVE_ENV; LS="$T/state-slow/concord/observations.jsonl"; SF=""; NP=""
SERVE_ENV="CONCORD_GOVERN_TEST_PROBES=$T/probes.json XDG_STATE_HOME=$T/state-slow"
if serve slow --repo "$LV" --poll 30 --probe 1 && pair; then
  NP=$(tp probes "$PORT" "$CK" 2 15)
  gqm SF= jl "$LS" "len([x for x in m if x.get('event') == 'first' and x.get('item') == 'silent-holder-gone-lv-reu'])"
  kill "$SPID" 2> /dev/null
fi
PORT=$P0; CK=$C0; SPID=$S0; CODE=$D0; SERVE_ENV=$E0
[ "$NP" = 2 ] && [ "$SF" = 1 ] \
  && ok "with a poll far longer than the probe interval, probe rounds keep the probe interval (two within 15 s under a 30 s poll), and the log records the first observation once" \
  || bad "slow poll: probe rounds seen ${NP:-none} of 2, first lines ${SF:-none} $(head -c 200 "$T/srv.slow.err" 2> /dev/null)"
# open question Q2: a later PASS of the same task and phase resolves an open item (the run lands whole, by one rename)
mkdir -p "$T/q2/lv-q2"
fx state "$T/q2/lv-q2" ticket=$TL repo="$LV" plan=PLAN_L.md phase=19 started=$((NOW - 100)) name=qwen model=fake/m
printf '# Report lv-q2\n' > "$T/q2/lv-q2/report.md"
fx meta "$T/q2/lv-q2" seconds=5 verdict=PASS verdict_at=$(( $(date +%s) - 1 )) executor_cost=0.01 executor_tokens=10
mv "$T/q2/lv-q2" "$REC/lv-q2"
k=0; while I=$(items); has "$I" silent-abort-executor-running-lv-aer && [ $k -lt 40 ]; do sleep 0.1; k=$((k+1)); done
RB=$(tp jl "$LOG" "[x.get('reason') for x in m if x.get('event') == 'cleared' and x.get('item') == 'silent-abort-executor-running-lv-aer']")
! has "$I" silent-abort-executor-running-lv-aer && [ "$RB" = "['resolved by lv-q2']" ] \
  && ok "a later PASS of the same task and phase resolves an open silent item: it leaves the open items and is cleared once in the log, resolved by that run" \
  || bad "Q2: items=$I cleared=$RB"
fi

if sel R; then echo "== R. routes, evidence, the decision page, live.js, no writes"
# the other routes (/, the task and session pages, a decision, /state, live.js) are fetched and checked where they are used
RT=ok
for p in /index.html /assets/govern.css; do
  c=$(req GET "$p" "cookie=$CK"); [ "$c" = 200 ] || { RT="$p: $c"; break; }
done
for p in "/tasks/$TL|/tasks/$TL/flow.html" "/tasks/$TL/|/tasks/$TL/flow.html" "/tasks/$TL/sessions/unknown|$(spg $TL)"; do
  c=$(req GET "${p%%|*}" "cookie=$CK"); [ "$c" = 302 ] && [ "$(hdr location)" = "${p#*|}" ] || { RT="${p%%|*}: $c $(hdr location)"; break; }
done
[ "$RT" = ok ] && ok "a paired request succeeds on /index.html and the stylesheet, and /tasks/T redirects to its page" || bad "routes: $RT"
gqm EV= "$(spg $TL)" src lv-c34 started EV2= "$(spg $TL2)" src lv2-done started H1= / hrefs H2= "/tasks/$TL/index.html" hrefs \
  H3= "$(spg $TL)" hrefs SC= "$(spg $TL)" scripts DV= "$(spg $TL)" body data-version
c=$(req GET "$EV" "cookie=$CK")
starts "$EV" "/evidence/$TL/" && [ "$c" = 200 ] && cmp -s "$T/r.body" "$REC/lv-c34/state.json" && starts "$(hdr content-type)" text/plain \
  && ok "a fact's source link is an evidence route of its task that serves the record as plain text" || bad "evidence: '$EV' $c"
X2=${EV2/\/evidence\/$TL2\//\/evidence\/$TL\/}
c1=$(req GET "$X2" "cookie=$CK"); c2=$(req GET "/evidence/$TL/../../../../etc/passwd" "cookie=$CK")
c3=$(req GET "/evidence/$TL/0000000000000000" "cookie=$CK"); c4=$(req GET "/evidence/ffffffffffffffff/${EV##*/}" "cookie=$CK")
starts "$EV2" "/evidence/$TL2/" && [ "$c1" = 404 ] && [ "$c2" = 404 ] && [ "$c3" = 404 ] && [ "$c4" = 404 ] \
  && ok "an evidence request outside the task's registered records is refused (another task's record, a path, an unknown key or task)" \
  || bad "evidence refusals: $c1 $c2 $c3 $c4"
! printf '%s\n' "$H1" "$H2" "$H3" | grep -q '^file:' && ! starts "$H1" HTTP && ! starts "$H2" HTTP && [ "$SC" = /assets/live.js ] && [ -n "$DV" ] \
  && ok "live pages link evidence routes, never file://, and hold one script, /assets/live.js, no inline script" || bad "pages: $SC"
req GET /assets/live.js "cookie=$CK" > /dev/null; JS=$(< "$T/r.body")
has "$JS" "/state" && has "$JS" DOMParser && ! has "$JS" innerHTML && ! has "$JS" "eval(" \
  && ok "live.js polls the state route and swaps pages through DOMParser, never innerHTML or eval" || bad "live.js"
c=$(req GET "/tasks/$TL/decisions/d1" "cookie=$CK"); D1=$(< "$T/r.body")
c2=$(req GET "/tasks/$TL/decisions/d2" "cookie=$CK"); D2=$(< "$T/r.body")
c3=$(req GET "/tasks/$TL/decisions/d9" "cookie=$CK"); c4=$(req GET "/tasks/$TL2/decisions/d1" "cookie=$CK")
[ "$c" = 200 ] && has "$D1" "&lt;script&gt;alert(1)" && ! has "$D1" "<script>alert" && [ "$c2" = 200 ] && has "$D2" "relayed by the agent" \
  && [ "$c3" = 404 ] && [ "$c4" = 404 ] \
  && ok "a decision page shows step B's decision as plain text, labels relayed words, and only under its own task" || bad "decisions: $c $c2 $c3 $c4"
dfact(){ printf '%s' "$1" | sed -n 's|.*data-fact="'"$2"'"><span class="k">[^<]*</span> <span class="v">\([^<]*\)</span>.*|\1|p' | head -1; }
[ "$(dfact "$D1" channel)" = "advisory (no enforced approval exists)" ] && [ "$(dfact "$D2" channel)" = "advisory (cmux, workspace ws-7)" ] \
  && [ "$(dfact "$D2" phase)" = 2 ] && [ "$(dfact "$D2" kind)" = "refusal of a user-approved request" ] \
  && ok "a decision page names the approval channel as step B records it (mode and reason) and the phase of a relayed refusal" \
  || bad "decision fields: '$(dfact "$D1" channel)' '$(dfact "$D2" channel)' '$(dfact "$D2" phase)' '$(dfact "$D2" kind)'"
tree_sum "$T/w-before" "$LV/.git" "$LVW"; NP=$(tp probes "$PORT" "$CK" 2 15); tree_sum "$T/w-after" "$LV/.git" "$LVW"
OUTS=$(cd "$T/state" && find . -type f | sort | tr '\n' ' ')
[ "$NP" = 2 ] && cmp -s "$T/w-before" "$T/w-after" && [ "$OUTS" = "./concord/observations.jsonl " ] \
  && ok "while it polls and probes (two probe rounds), the server writes nothing to Concord's records or the Git metadata; its only file is the observation log" \
  || { bad "writes: $OUTS (probe rounds seen: $NP)"; diff "$T/w-before" "$T/w-after" | head -5; }
fi

if sel D; then echo "== D. the real dispatcher in two worktrees"
# the fake executor: with FAKE_FILE it writes that file, says it started, and exits once the test makes $T/go.TAG
# (600 s at most, far past the test's own bounds, so that a broken test cannot hang; cleanup kills it at exit);
# without, it answers a review
WORKER='if [ -n "${FAKE_FILE:-}" ]; then
  tag=${FAKE_TAG:-x}; echo $$ > "$T/w.$tag.pid"
  printf "%s\n" "$tag" > "$FAKE_FILE"
  : > "$T/started.$tag"
  k=0; while [ ! -e "$T/go.$tag" ] && [ $k -lt 6000 ]; do sleep 0.1; k=$((k+1)); done
  exit 0
fi
cat "$T/clean.txt"'
printf '#!/bin/sh\n%s\n' "$WORKER" > "$T/bin/qwen"
cat > "$T/bin/pi" <<'EOF'
#!/bin/sh
d=""; prev=""
for a in "$@"; do [ "$prev" = "--session-dir" ] && d="$a"; prev="$a"; done
if [ -n "$d" ]; then mkdir -p "$d"; [ -z "${FAKE_USAGE:-}" ] || printf '%s\n' "$FAKE_USAGE" > "$d/s.jsonl"; fi
EOF
printf '%s\n' "$WORKER" >> "$T/bin/pi"
chmod +x "$T/bin/qwen" "$T/bin/pi"
mkdir -p "$T/home/.config/concord-keys" "$T/home/.pi/agent"; printf 'test-key\n' > "$T/home/.config/concord-keys/opencode.key"
for f in models.json models-store.json settings.json; do printf '{}\n' > "$T/home/.pi/agent/$f"; done
printf 'REVIEW-JSON\n{"findings": [], "clauses": [], "tests": [], "verdict": "CLEAN"}\nEND-REVIEW-JSON\n' > "$T/clean.txt"
DP="$PY $T/concord/concord.py"; WT="$PY $T/concord/wt.py"
. "$(dirname "$0")/lib.sh"      # its last line adds the fake executors' environment to executors.conf
srid(){ sed -n 's/^delegate: started \([^:]*\):.*/\1/p' "$1" | head -1; }
nrid(){ sed -n 's/^NOT RUN \([^ :]*\).*/\1/p' "$1" | head -1; }
plan_d(){ cat > "$1/PLAN_D.md" <<'EOF'
# Plan D

## Phase 1 - graded slowly
Executor: deepseek-flash
Risk: low
Files: a.txt
Acceptance:
- `k=0; while [ ! -e "$T/d1.go" ] && [ $k -lt 300 ]; do sleep 0.1; k=$((k+1)); done; test -s a.txt`

## Phase 2 - long
Executor: deepseek-flash
Risk: low
Files: b.txt
Acceptance:
- `test -s b.txt`

## Phase 3 - refused before it starts
Executor: deepseek-flash
Risk: low
Files: c.txt
Acceptance:
- `true`

## Passes
```text
Phase 1 deepseek-flash 20 min ──> Phase 2 deepseek-flash 10 min
```
EOF
}
DM="$T/dm"; mkdir -p "$DM"
( cd "$DM" && git init -q -b main && git config user.email t@t && git config user.name t && printf 'readme\n' > README.md \
  && printf '.claude/\n' > .gitignore && git add -A && git commit -qm init ) > /dev/null 2>&1 || { echo "setup failed: dispatcher repository"; exit 1; }
for w in w1 w2; do
  $WT new $w --repo "$DM" --no-fetch --base main > "$T/wt.$w.txt" 2>&1 || { echo "setup failed: wt.py new $w"; cat "$T/wt.$w.txt"; exit 1; }
  plan_d "$DM/.claude/worktrees/$w"; approve PLAN_D.md "$DM/.claude/worktrees/$w" || exit 1
done
W1="$DM/.claude/worktrees/w1"; W2="$DM/.claude/worktrees/w2"; DR="$DM/.git/concord"
SERVE_ENV="XDG_STATE_HOME=$T/state-d"
if serve d --repo "$DM" --poll 0.2 --probe 0.5 && pair; then
USAGE='{"message": {"usage": {"cost": {"total": 0.0123}, "input": 100, "output": 20, "cacheRead": 0, "cacheWrite": 0}}}'
FAKE_FILE=a.txt FAKE_TAG=w1 FAKE_USAGE="$USAGE" $DP 1 --plan PLAN_D.md --via pi --model opencode-go/x#high --no-baseline --repo "$W1" > "$T/d1.txt" 2>&1 & B1=$!
FAKE_FILE=b.txt FAKE_TAG=w2 $DP 2 --plan PLAN_D.md --via qwen --model fake/m --no-baseline --repo "$W2" > "$T/d2.txt" 2>&1 & B2=$!
readyfor $B1 "$T/started.w1"; readyfor $B2 "$T/started.w2"
R1=$(srid "$T/d1.txt"); R2=$(srid "$T/d2.txt")
TW1=$(tp js "$DR/$R1/state.json" "m.get('ticket')"); TW2=$(tp js "$DR/$R2/state.json" "m.get('ticket')")
waitst "$R1" "$TW1" executor-running 8 && A=ok || A="w1 $LAST"
[ "$A" = ok ] && { waitst "$R2" "$TW2" executor-running 8 || A="w2 $LAST"; }
[ "$A" = ok ] && ok "two fixture executor runs in two worktrees are active at once: both show executor running" \
  || { bad "two runs: $A ($R1 / $R2)"; tail -3 "$T/d1.txt" "$T/d2.txt"; }
# read while phase 2's run is executor running (its executor waits for go.w2); its plan is approved, so its plan read
# (the mandate) has no Passes block
gqm V0= /state "m.get('version')" TC2= "/tasks/$TW2/index.html" tfact task_cost EL2= "/tasks/$TW2/index.html" pfact 2 elapsed
: > "$T/go.w1"                    # w1's executor exits now; w2's waits on
WP=$(cat "$T/w.w1.pid" 2> /dev/null); k=0; while kill -0 "$WP" 2> /dev/null && [ $k -lt 200 ]; do sleep 0.1; k=$((k+1)); done
# A probe round after the executor is gone, so that no read below shows it running from an earlier round. Phase 1's
# acceptance waits (30 s at most) for $T/d1.go, made once a read has shown dispatcher active: the run cannot close
# before the test sees its grading, however slowly the reads run under load.
gqm after=probed
SEEN=""; k=0
while [ $k -lt 120 ]; do s=$(st "$R1" "$TW1"); SEEN="$SEEN $s"
  case "$s" in closed*) break;; dispatcher-active) : > "$T/d1.go";; esac; sleep 0.1; k=$((k+1)); done
: > "$T/d1.go"
has "$SEEN" dispatcher-active && ! has "$SEEN" executor-running \
  && ok "the dispatcher grading after its executor exited shows dispatcher active, never executor running" || bad "grading: $SEEN"
waitst "$R1" "$TW1" closed-awaiting-verdict 15 && CL=ok || CL="$LAST"
gqm OTHER= "$(spg $TW2)" state "$R2" V1= /state "m.get('version')"
: > "$T/go.w2"                    # w2's executor exits now
[ "$CL" = ok ] && [ "$OTHER" = executor-running ] && [ "$V1" -gt "$V0" ] 2> /dev/null \
  && ok "the first run shows closed, awaiting a verdict, with no reload (the state version moved) while the other stays executor running" \
  || bad "close: $CL, other $OTHER, version $V0 -> $V1"
[ "$TC2" = "not yet recorded" ] && ok "a task whose only run is open shows its tokens and cost not yet recorded" || bad "open task usage: '$TC2'"
printf '%s\n' "$EL2" | grep -qE '^elapsed [0-9]+ min [0-5][0-9] s of 10 min estimated$' \
  && ok "a running phase under an approved plan revision shows its elapsed time against the estimate in the Passes block of its checkout's plan file" \
  || bad "elapsed under an approved revision: '$EL2'"
$DP --verdict "$R1" PASS --repo "$W1" > "$T/v1.txt" 2>&1 || { echo "  (--verdict: $(tail -1 "$T/v1.txt"))"; }
P1=$(spg "$TW1"); X1="/tasks/$TW1/index.html"
waitst "$R1" "$TW1" closed-pass 6 && VS=ok || VS="$LAST"
gqm EC= "$P1" fact "$R1" executor_cost ET= "$P1" fact "$R1" executor_tokens PC= "$X1" pfact 1 phase_cost \
  TC= "$X1" tfact task_cost TT= "$X1" tfact task_tokens
[ "$VS" = ok ] && [ "$EC" = '$0.0123' ] && [ "$ET" = 120 ] && [ "$PC" = '$0.0123' ] && [ "$TC" = '$0.0123' ] && [ "$TT" = 120 ] \
  && ok "then its verdict, its tokens and cost from the closing record, per run, phase and task" \
  || bad "verdict: $VS, cost and tokens $EC $ET / phase $PC / task $TC $TT"
waitst "$R2" "$TW2" closed-awaiting-verdict 40 && NU=ok || NU="$LAST"
gqm EC2= "$(spg $TW2)" fact "$R2" executor_cost TK2= "/tasks/$TW2/index.html" tfact task_cost
[ "$NU" = ok ] && starts "$EC2" unknown && starts "$TK2" unknown \
  && ok "a closing record without usage shows tokens and cost as unknown" || bad "no usage: $NU $EC2 / $TK2"
$DP 3 --plan PLAN_D.md --via qwen --model fake/m --repo "$W2" > "$T/d3.txt" 2>&1; RC=$?; R3=$(nrid "$T/d3.txt")
[ $RC = 6 ] && [ -n "$R3" ] && waitst "$R3" "$TW2" not-launched 4 && ok "the real NOT RUN pair (report and marker) shows not launched, never closed" \
  || bad "NOT RUN: rc=$RC $R3 $LAST"
else bad "D: the server did not start or pair"; sed -n '1,5p' "$T/srv.d.out" "$T/srv.d.err"; fi
fi

echo "passed $pass, failed $fail"
[ $fail = 0 ]
