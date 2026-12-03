#!/bin/bash
# govern.py view: the static, read-only governance view of Concord's records (governance plan, step A1). Pages render
# from the records the dispatcher writes and from older or damaged ones: the command line and its --out guard (A); no
# write to the records or the Git metadata (B); only an ordinary run counts as a phase run, beside dry-, lint-,
# review- and pr<n>- folders and aborted runs, and an aborted run's PASS stays visible (C); run states, rules 1 to 3
# with A1's differences (D); session and parent unknown, no invented tree (E); 3.0.x and 3.3.0 start states and
# closing records without usage (F); split evidence shown, or named as missing (G); the cutoff, provable from a
# snapshot (H) and ambiguous on final records (I); the inbox of open items across tasks (J); record text as plain text
# under a strict content security policy (K); a source link on every fact (L); keyboard and phone width (M); a
# deterministic export and its manifest (N). Zero model tokens, offline, fake HOME.
# Run: bash ~/.claude/concord/tests/govern_view_test.sh [A-N]...   (no letter = every letter; exit 0 = every check passed)
. "$(dirname "$0")/lib.sh"; sections "A B C D E F G H I J K L M N" "$@"; fixture govern.py; . "$SRC/tests/lib_pr.sh"
python3 -m compileall -q "$T/concord"              # the dispatcher caches no bytecode: compiled once, every command starts faster
PY="$(command -v python3)"
t(){ local name=$1; shift; if "$@" > /dev/null 2>&1; then ok "$name"; else bad "$name"; fi; }
eq(){ [ "$1" = "$2" ]; }
starts(){ case "$1" in "$2"*) return 0;; esac; return 1; }
has(){ case "$1" in *"$2"*) return 0;; esac; return 1; }
rc2(){ local word=$1; shift; "$@" > "$T/rc2.out" 2>&1; [ $? = 2 ] && has "$(< "$T/rc2.out")" "$word"; }   # exit 2, naming WORD

# ---------- fixtures: the dispatcher's records of tickets A, B and C, each in its own checkout, and of a split ticket P ----------
INJ='<script>alert(1)</script>'; IMG='<img src=x onerror=alert(1)>'; FX="$T/fx"; WB="$T/wb"; WC="$T/wc"; WP="$T/wp"; IDS="$T/ids"
origin 'printf "x = 1\n" > a.py'; REC="$RUNS"; newpr 7 a.py 'x = 2'
git -C "$R" worktree add -q "$WB" -b wb && git -C "$R" worktree add -q "$WC" -b wc || setup_failed "worktrees"
# Each ticket N has its checkout D. Its commands follow each other in a subshell, beside those of the other tickets, with a
# folder T of its own for their output; the ids of its runs go into $IDS as well, where the checks find them.
plan(){ cat > "$D/PLAN_$1.md" <<EOF
# Plan: Ticket $1 $INJ

Tier: S
Size: ~120 lines
Tests: +40/-0 lines
Done when: the fixture renders

## Phase 1 - First part
Executor: free-deepseek-flash
Risk: medium
Files: $1.1
Acceptance:
- \`test -s $1.1\`

## Phase 2 - Second part $IMG
Executor: planner
Risk: low
After: 1 (needs the first part)
Files: $1.2
Acceptance:
- \`test -s $1.2\`
EOF
}
dp(){ $DP "$@" --plan "PLAN_$N.md" --repo "$D" > "$T/out.txt" 2>&1; }
must(){ dp "$@" || setup_failed "$*" "$T/out.txt"; }
id(){ [ -n "$2" ] || setup_failed "run $1" "$T/out.txt"; echo "$1=$2" >> "$IDS"; eval "$1=$2"; }
run(){ local key=$1 does=$2; shift 2; FAKE_ACTIONS=$does dp 1 --via qwen --model fake/m "$@"; id "$key" "$(rid)"; }    # KEY ACTIONS [ARGS]
begin(){ dp --begin "$2" --label planner; id "$1" "$(bid)"; }                                                         # KEY PHASE
( D=$WB N=B; T="$T/b"; mkdir "$T"; plan B; approve PLAN_B.md "$D"       # B: a FAIL that its retry resolved, a later FAIL; reported
  run B_p1fail 'echo "no change"'; must --verdict "$B_p1fail" FAIL --cause EXECUTOR
  run B_p1pass 'echo x > B.1'; must --verdict "$B_p1pass" PASS
  run B_gap "echo '$IMG'; echo y > B.1" --force; must --verdict "$B_gap" FAIL --cause PLAN_GAP --note "needs $INJ"
  must --report ) & PB=$!
( D=$WC N=C; mkdir "$T/c"; cp -R "$T/concord" "$T/c/low"; T="$T/c"; plan C; approve PLAN_C.md "$D"                # C: run states
  printf 'disk_floor_gib = 99999\n' >> "$T/low/executors.conf"; DP="python3 $T/low/concord.py" run C_lowdisk ':'
  echo x > "$D/C.1"; dp 1 --via qwen --model fake/m; rm "$D/C.1"; NR=$(after "NOT RUN"); id C_notrun "${NR%:}"
  : > "$D/x"; chmod 0 "$D/x"; dp --begin 2 --label planner; rm -f "$D/x"                  # an unreadable file stops its registration
  begin C_awaiting 2; echo x > "$D/C.2"; must --end "$C_awaiting"; begin C_open 1 ) & PC=$!
( D=$WP N=P; T="$T/p"; mkdir "$T"; gitrepo "$D" ':'; plan P; must --estimate; plan P-a; approve PLAN_P-a.md "$D" ) & PP=$!
# A: one ordinary run, its records copied (snap-cut) after the close and before the verdict; an aborted run; a PR review
D=$R N=A; plan A; approve PLAN_A.md "$D"; run A_ord 'sleep 0.2; echo "tokens: 4242"; echo x > A.1'
mkdir -p "$FX/snap-cut/plan-reads" && cp "$REC"/plan-reads/*.md "$FX/snap-cut/plan-reads" \
  && cp -R "$REC/drift.json" "$REC/$A_ord" "$FX/snap-cut" || setup_failed "snap-cut"
begin A_abort 2; must --abort "$A_abort"; flash 7 fake/m; id A_pr "$(prid)"; must --verdict "$A_ord" PASS --tokens 97531
wait $PB && wait $PC && wait $PP || exit 1
. "$IDS"
D=$WC N=C; echo x > "$D/outside.txt"; dp --begin 2 --label planner; [ $? = 10 ] || setup_failed "DRIFT BLOCK" "$T/out.txt"
C_registering=$(basename "$(dirname "$(grep -l '"registering": true' "$REC"/*/state.json)")")

# The records that no command makes on purpose: copies of those runs, each with its reason, and 3.0.x records. It prints
# shell variables: these runs, the tickets and their keys, and cutoffs between the times that the dispatcher recorded.
"$PY" -I -B - "$REC" "$FX" "$WC" "$WP" "$IDS" > "$T/vars" <<'PY' && . "$T/vars" || setup_failed "older and damaged records"
import glob, json, os, re, shlex, shutil, sys, time
rec, fx, wc, wp, ids = sys.argv[1:]
run, out = dict(line.split("=") for line in open(ids).read().split()), {}
def load(*path):
    with open(os.path.join(*path)) as fh:
        return json.load(fh)
def write(value, *path):
    os.makedirs(os.path.dirname(os.path.join(*path)), exist_ok=True)
    with open(os.path.join(*path), "w") as fh:
        fh.write(value if isinstance(value, str) else json.dumps(value, indent=1))
def copy(name, source, drop=None, rid=None, **closing):     # run SOURCE as NAME, without the file DROP, CLOSING in its meta.json
    out[name] = rid = rid or "%s-%d" % (run[source], 11 + len(out))
    d = shutil.copytree(os.path.join(rec, run[source]), os.path.join(rec, rid))
    for f, fields in (("state.json", {}), ("meta.json", closing)):
        if os.path.exists(os.path.join(d, f)):
            write({**load(d, f), "run_id": rid, **fields}, d, f)
    if drop:
        os.remove(os.path.join(d, drop))
    return d
# Before 3.3.0, dry-run, lint and review folders held a start state, and a NOT RUN report had no marker beside it.
for kind in ("dry", "lint", "review"):
    copy("A_" + kind, "A_ord", rid=re.sub(r"^(\d+-\d+)", r"\1-" + kind, run["A_ord"]))
copy("C_oldnotrun", "C_notrun", drop="aborted")
# A marker beside a PASS is a damaged record: --abort takes only an open run.
shutil.copy(os.path.join(rec, run["A_abort"], "aborted"), copy("A_abortpass", "A_ord", frontier_tokens_mode="estimated"))
# A close cut between its two files, in the order of either version.
copy("C_reportonly", "C_awaiting", drop="meta.json")
copy("C_metaonly", "C_awaiting", drop="report.md")
# A meta.json cut short, one of another run, and one edited by hand.
write('{\n "run_id": "%s",\n "repo": ' % run["C_awaiting"], copy("C_badmeta", "C_awaiting"), "meta.json")
copy("C_mismatch", "C_awaiting", run_id=run["C_open"])
copy("C_nan", "C_awaiting", executor_tokens=float("nan"), executor_cost=float("inf"))
# A pi run one of whose usage records was incomplete: the fake model is not pi.
copy("C_partial", "C_awaiting", executor_tokens=None, executor_cost=None, usage={"events": 1, "incomplete": 1, "missing": 0})
# A watchdog stop: the watchdog reads a run's memory with `ps`, which a sandbox can refuse. A cost: the fake model reports none.
write("working\n\nRESOURCE LIMIT: memory 9 GB above the 8 GB cap; the run was stopped (FAIL EXECUTOR)\n",
      copy("C_watchdog", "C_lowdisk", executor_cost=0.0123), "output.log")
# Concord 3.0.x: start states without a ticket, closing records without usage, one drift clock and report time per checkout.
OLD, T30 = "/nonexistent/old-checkout", time.time() - 100000
def run30(name, repo, plan, phase, started, verdict, cause=None):
    out[name] = rid = time.strftime("%Y%m%d-%H%M%S-deepseekflash-p", time.gmtime(started)) + str(phase)
    both = {"run_id": rid, "repo": repo, "plan": plan, "phase": phase, "who": "executor", "executor": "opencode",
            "model": "opencode-go/deepseek-v4.1-flash", "name": "deepseek-flash", "mode": "full", "files": ["a.py"],
            "acceptance": ["true"], "backed_up": [], "head_before": "0" * 40, "branch_before": "main", "started": started}
    write({**both, "plan_hash": "0" * 64, "notes": [], "track_ignored": [], "pre": {}, "pid": 31338}, rec, rid, "state.json")
    write({**both, "rc": 0, "seconds": 100, "plan_modified": False, "changed": ["a.py"], "created": [], "deleted": [],
           "out_of_scope": [], "head_after": "0" * 40, "branch_after": "main", "verdict": verdict, "cause": cause,
           "verdict_note": "", "verdict_at": started + 1000}, rec, rid, "meta.json")
    write(verdict + " report\n", rec, rid, "report.md")
run30("D_p1", OLD, "PLAN_D.md", 1, T30, "PASS")
run30("D_p2", OLD, "PLAN_D.md", 2, T30 + 2000, "FAIL", "TEST_DEFECT")
run30("F_p1", wc, "PLAN_C.md", 1, T30 + 4000, "PASS")              # in a checkout whose concord-id file names its ticket
drift, out["KEY_D"] = load(rec, "drift.json"), OLD + "::PLAN_D.md"
write({**drift, OLD: {"plan": "PLAN_D.md", "base": "0" * 40, "elapsed": 300.0, "last": T30 + 8000, "pre": {}},
       "verdicts": {}, "estimates": {"PLAN_D.md": 30}, "reports": {out["KEY_D"]: T30 + 9000}}, rec, "drift.json")

# The snapshots, captured when their newest file was written: snap-cut, with the 3.0.x run F_p1 added; and ticket P's records
# with and without a copy of its plan, which became a split after its estimate.
def captured(name, **more):
    at = max(os.stat(p).st_mtime for p in glob.glob(os.path.join(fx, name, "**"), recursive=True))
    write({"captured": at, **more}, fx, name, "snapshot.json")
    return at
cut = captured("snap-cut")
shutil.copytree(os.path.join(rec, out["F_p1"]), os.path.join(fx, "snap-cut", out["F_p1"]))
for name in ("snap-split", "snap-nosplit"):
    shutil.copytree(os.path.join(wp, ".git", "concord"), os.path.join(fx, name))
entry = {}
for tid, e in {**drift["tickets"], **load(fx, "snap-split", "drift.json")["tickets"]}.items():
    name = e["plan"][len("PLAN_"):-len(".md")].replace("-", "")
    entry[name], out["T" + name], out["KEY_" + name] = e, tid, e["key"]
write("# Plan: P\n\n## Split\n| Child | Done when | Files | Interface it gives the others | After |\n|---|---|---|---|---|\n"
      "| P-a | its part works | a.py | none | - |\n| P-b | its part works | b.py | none | - |\n", fx, "snap-split", "plans", "PLAN_P.md")
captured("snap-split", plans={out["TP"]: "plans/PLAN_P.md"}); captured("snap-nosplit")

a, fail, retry = (load(rec, run[k], "meta.json") for k in ("A_ord", "B_p1fail", "B_p1pass"))
iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
approved = lambda name: entry[name]["revisions"][0]["at"]
out.update(REV_A=entry["A"]["revisions"][0]["hash"], AT_CUT=cut, AT_END=time.time(), ISO_END=iso(time.time()),
           AT_BEFORE=a["started"] - 0.01, AT_OPEN=a["started"] + a["seconds"] / 2,
           AT_CLOSING=(a["started"] + a["seconds"] + a["verdict_at"]) / 2, AT_FAIL=(fail["verdict_at"] + retry["started"]) / 2,
           AT_NO_B=approved("B") - 0.01, AT_CHILD=approved("Pa"), LAST_C=iso(entry["C"]["last"]), LAST_FAIL=iso(fail["verdict_at"]))
print("\n".join("%s=%s" % (k, shlex.quote(str(v))) for k, v in out.items()))
PY
view(){ "$PY" -B "$T/concord/govern.py" view "$@"; }
qview(){ q view "$@" > /dev/null; }                 # the same command in the query process below, which loads the package once

# HTML queries over the rendered pages (the render contract):
#   run articles  <article class="run" id="run-RUN" data-run data-kind data-phase-run data-state>
#   facts         <div class="fact" data-fact="NAME"> ... <span class="v">VALUE</span> ... <a class="src" href="file://...">
#   inbox         <li class="task" data-task data-key data-state>, inside it <li class="item" data-item data-kind>,
#                 <li class="gap" data-gap>, <li class="pr-review" data-run>; the cutoff in <p class="cutoff" ...>
#   task page     <article class="item" id="item-ITEM" data-open>, <section class="split" data-split>,
#                 <li class="split-child" data-child>, <li class="phase" data-phase data-after> with .planned and .observed
cat > "$T/q.py" <<'PY'
import hashlib, os, re, sys
from html.parser import HTMLParser
from urllib.parse import unquote, urlparse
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
        n = self.cur
        while n is not None and n.tag != tag:
            n = n.parent
        if n is not None and n.parent is not None:
            self.cur = n.parent
    def handle_data(self, data):
        self.cur.kids.append(data)
PARSED = {}
def stamp(path):
    st = os.stat(path)
    return (path, st.st_ino, st.st_size, st.st_mtime_ns)
def load(path):                            # parsed once while the file stays the same
    key = stamp(path)
    if key not in PARSED:
        p = P()
        with open(path, encoding="utf-8") as fh:
            p.feed(fh.read())
        PARSED[key] = p.root
    return PARSED[key]
def sel(root, tag, cls=None, **attrs):
    return [e for e in root.walk() if e.tag == tag and (cls is None or cls in e.cls())
            and all(e.attrs.get(k.replace("_", "-")) == v for k, v in attrs.items())]
def run_el(page, run):
    found = [e for e in sel(load(page), "article", "run") if e.attrs.get("data-run") == run]
    return found[0] if found else None
def fact_v(scope, name):
    for f in sel(scope, "div", "fact"):
        if f.attrs.get("data-fact") == name:
            v = [e for e in f.walk() if e.tag == "span" and "v" in e.cls()]
            return " ".join(v[0].text().split()) if v else None
    return None
def pages(out):
    for d, _, fs in os.walk(out):
        for f in sorted(fs):
            if f.endswith(".html"):
                yield os.path.join(d, f)
def main(cmd, args):
    if cmd == "runattr":                       # PAGE RUN ATTR -> the attribute, or "-" when the article is missing
        e = run_el(args[0], args[1]) if os.path.exists(args[0]) else None
        print(e.attrs.get(args[2], "") if e is not None else "-")
    elif cmd == "runtext":                     # PAGE RUN -> the article's text
        e = run_el(args[0], args[1]) if os.path.exists(args[0]) else None
        print(" ".join(e.text().split()) if e is not None else "-")
    elif cmd == "fact":                        # PAGE RUN|- NAME -> the fact's value
        if not os.path.exists(args[0]):
            print("-"); sys.exit(0)
        scope = load(args[0]) if args[1] == "-" else run_el(args[0], args[1])
        v = fact_v(scope, args[2]) if scope is not None else None
        print("-" if v is None else v)
    elif cmd == "attrs":                       # PAGE TAG CLASS ATTR -> the values in document order
        print(" ".join(e.attrs.get(args[3], "") for e in sel(load(args[0]), args[1], args[2])) if os.path.exists(args[0]) else "-")
    elif cmd == "prattr":                      # PAGE RUN ATTR|text -> the attribute (or text) of that PR review entry
        found = [e for e in sel(load(args[0]), "li", "pr-review") if e.attrs.get("data-run") == args[1]] if os.path.exists(args[0]) else []
        print(("-" if not found else " ".join(found[0].text().split()) if args[2] == "text" else found[0].attrs.get(args[2], "")))
    elif cmd == "tasklast":                    # PAGE TASK -> data-last of that inbox entry's last observation
        found = [e for e in sel(load(args[0]), "li", "task") if e.attrs.get("data-task") == args[1]] if os.path.exists(args[0]) else []
        last = sel(found[0], "span", "last") if found else []
        print(last[0].attrs.get("data-last", "") if last else "-")
    elif cmd == "taskattr":                    # PAGE KEY ATTR -> the attribute of the inbox entry whose data-key is KEY
        found = [e for e in sel(load(args[0]), "li", "task") if e.attrs.get("data-key") == args[1]] if os.path.exists(args[0]) else []
        print(found[0].attrs.get(args[2], "") if found else "-")
    elif cmd == "taskitems":                   # PAGE TASK -> data-item of every item inside that task's inbox entry
        found = [e for e in sel(load(args[0]), "li", "task") if e.attrs.get("data-task") == args[1]] if os.path.exists(args[0]) else []
        print(" ".join(i.attrs.get("data-item", "") for i in sel(found[0], "li", "item")) if found else "-")
    elif cmd == "itemlinks":                   # OUT -> every inbox item link resolves to a page holding its fragment
        out, bad = args[0], 0
        for e in sel(load(os.path.join(out, "index.html")), "li", "item"):
            links = [a.attrs.get("href", "") for a in sel(e, "a")]
            good = False
            for h in links:
                path, _, frag = h.partition("#")
                target = os.path.normpath(os.path.join(out, path))
                if frag and os.path.exists(target) and sel(load(target), "article", "item", id=frag):
                    good = True
            if not good:
                print("item without a working link:", e.attrs.get("data-item"), links); bad = 1
        sys.exit(bad)
    elif cmd == "hrefs":                       # PAGE -> every href
        print("\n".join(a.attrs.get("href", "") for a in sel(load(args[0]), "a")) if os.path.exists(args[0]) else "")
    elif cmd == "factsok":                     # OUT -> every fact has one value and a file:// source link to an existing file
        bad, n = 0, 0
        for page in pages(args[0]):
            for f in sel(load(page), "div", "fact"):
                n += 1
                vals = [e for e in f.walk() if e.tag == "span" and "v" in e.cls()]
                srcs = [e.attrs.get("href", "") for e in sel(f, "a", "src")]
                files = [unquote(urlparse(h).path) for h in srcs if h.startswith("file://")]
                if len(vals) != 1 or not files or not all(os.path.isfile(p) for p in files):
                    print("%s: fact %s: values %d, sources %s" % (page, f.attrs.get("data-fact"), len(vals), srcs)); bad = 1
        if n == 0:
            print("no facts"); bad = 1
        sys.exit(bad)
    elif cmd == "access":                      # OUT -> every page: language, viewport, skip link, main, stylesheet, CSP, no script
        bad = 0 if list(pages(args[0])) else 1
        for page in pages(args[0]):
            root, raw = load(page), open(page, encoding="utf-8").read()
            html_el = sel(root, "html")
            csp = [m.attrs.get("content", "") for m in sel(root, "meta") if (m.attrs.get("http-equiv") or "").lower() == "content-security-policy"]
            sheets = [l.attrs.get("href", "") for l in sel(root, "link") if l.attrs.get("rel") == "stylesheet"]
            why = []
            if not html_el or not html_el[0].attrs.get("lang"): why.append("no lang")
            if not any("width=device-width" in (m.attrs.get("content") or "") for m in sel(root, "meta") if m.attrs.get("name") == "viewport"): why.append("no viewport")
            if not any(a.attrs.get("href") == "#main" for a in sel(root, "a", "skip")): why.append("no skip link")
            if not sel(root, "main", id="main"): why.append("no main")
            if not sheets or not all(os.path.isfile(os.path.normpath(os.path.join(os.path.dirname(page), s))) for s in sheets): why.append("stylesheet %s" % sheets)
            if not csp or not all(d in csp[0] for d in ("default-src 'self'", "object-src 'none'", "frame-ancestors 'none'")): why.append("csp %s" % csp)
            if re.search(r"<\s*(script|object|embed|iframe|img)\b", raw, re.I): why.append("script, object, embed, iframe or img element")
            for e in root.walk():
                for k, v in e.attrs.items():
                    if k.startswith("on") or k == "style": why.append("attribute %s" % k)
                    if k == "tabindex" and (v or "0").lstrip("-").isdigit() and int(v) > 0: why.append("positive tabindex")
                if e.tag == "a" and "href" not in e.attrs and "id" not in e.attrs: why.append("link without href")
            if why:
                print(page, "; ".join(sorted(set(why)))); bad = 1
        sys.exit(bad)
    elif cmd == "phases":                      # PAGE -> "N:after:planned:observed" per phase entry
        out = []
        for e in sel(load(args[0]), "li", "phase") if os.path.exists(args[0]) else []:
            kinds = set(c for x in e.walk() for c in x.cls())
            out.append("%s:%s:%s:%s" % (e.attrs.get("data-phase"), e.attrs.get("data-after", ""), "planned" in kinds, "observed" in kinds))
        print(" ".join(out))
    elif cmd == "view":                        # ARGS -> what `govern.py view ARGS` does
        sys.path.insert(0, os.path.join(os.environ["T"], "concord"))
        import contextlib, govern
        with contextlib.redirect_stderr(sys.stdout):
            sys.exit(govern.main(["view"] + args))
    elif cmd == "treesum":                     # OUT TOP... -> OUT lists every file (size, mtime, mode, hash) and folder under each TOP
        with open(args[0], "w") as out:
            for top in args[1:]:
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
def serve():                               # one question per line (its words end in \x1f); each answer ends with \x1e<exit code>
    import io, traceback
    out = sys.stdout
    for line in sys.stdin:
        words = line.rstrip("\n").split("\x1f")[:-1]
        sys.stdout = buf = io.StringIO()
        rc = 0
        try:
            main(words[0], words[1:])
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
    main(sys.argv[1], sys.argv[2:])
PY
# q CMD ARGS...: one q.py process answers every question of the run (it parses each page once), with the output and exit
# code a q.py run of its own gives; tree_sum asks it too. A question unanswered after 120 s stops it.
# q reads the whole answer before it prints it, so a reader that stops early (grep -q) leaves nothing in the pipe; two
# questions must never be asked at once (not in two parts of one pipeline): they share the pipe.
mkfifo "$T/q.in" "$T/q.out" || setup_failed "the query pipes"
"$PY" -I -B "$T/q.py" serve < "$T/q.in" > "$T/q.out" & QP=$!
exec 7> "$T/q.in" 8< "$T/q.out"
q(){ local line out=
  [ ! -e "$T/q.dead" ] && kill -0 "$QP" 2> /dev/null || { echo "q: the query process is gone" >&2; return 1; }
  printf '%s\037' "$@" >&7; printf '\n' >&7
  while IFS= read -r -t 120 line <&8; do
    case "$line" in $'\036'*) printf '%s' "$out"; return "${line#?}";; esac
    out="$out$line"$'\n'
  done
  : > "$T/q.dead"; echo "q: no answer to: $*" >&2; return 1; }
tree_sum(){ q treesum "$@"; }                       # tree_sum OUT TOP...: every file and folder under each TOP into OUT
sp(){ echo "$1/tasks/$2/sessions/unknown/index.html"; }      # the session page of runs with no session record

# The live view at the default cutoff, used by most letters; the snapshot snap-cut viewed without --at, read by F and H; and
# the first of the two exports that N compares.
O="$T/out-live"; view --repo "$R" --out "$O" > "$T/live.out" 2>&1; LIVE_RC=$?
SV="$T/out-snap"; if sel F || sel H; then qview --records "$FX/snap-cut" --out "$SV"; fi
if sel N; then qview --repo "$R" --at "$AT_END" --out "$T/n1"; N1=$SECONDS; fi

if sel A; then echo "A: command line and the --out guard"
  t "A view renders the live records (exit 0)" eq "$LIVE_RC" 0
  t "A the inbox page exists" test -f "$O/index.html"
  t "A no subcommand: exit 2 with the usage" rc2 usage "$PY" -B "$T/concord/govern.py"
  t "A view without --out: exit 2 naming --out" rc2 --out view --repo "$R"
  t "A unreadable --at: exit 2 naming --at" rc2 --at view --repo "$R" --at not-a-time --out "$T/a-bad"
  t "A unreadable --at writes nothing" test ! -e "$T/a-bad"
  qview --repo "$R" --at "$AT_END" --out "$T/a-epoch"; t "A --at in epoch seconds: exit 0" eq $? 0
  qview --repo "$R" --at "$ISO_END" --out "$T/a-iso"; t "A --at in ISO-8601 UTC: exit 0" eq $? 0
  mkdir -p "$T/a-foreign" && echo mine > "$T/a-foreign/keep.txt"
  t "A --out holding files this command did not write: exit 2 naming --out" rc2 --out q view --repo "$R" --out "$T/a-foreign"
  t "A ... and the folder is untouched" eq "$(ls "$T/a-foreign")" "keep.txt"
  t "A --out inside the Git metadata: exit 2 naming --out" rc2 --out q view --repo "$R" --out "$R/.git/view"
  t "A ... and nothing is created there" test ! -e "$R/.git/view"
  if [ -d "$R/.GIT" ]; then   # a case-insensitive file system (the macOS default) also spells .git as .GIT
    t "A --out inside the Git metadata spelled in another case: exit 2 naming --out" rc2 --out q view --repo "$R" --out "$R/.GIT/view"
    t "A ... and nothing is created there" test ! -e "$R/.git/view"
  fi
  cp -R "$FX/snap-nosplit" "$T/a-snap"
  t "A --out inside a records snapshot: exit 2 naming --out" rc2 --out q view --records "$T/a-snap" --out "$T/a-snap/view"
  t "A ... and nothing is created there" test ! -e "$T/a-snap/view"
  mkdir -p "$T/a-nogit"; t "A --repo outside a git repository: exit 2 naming --repo" rc2 --repo q view --repo "$T/a-nogit" --out "$T/a-nogit-out"
fi

if sel B; then echo "B: no writes to the records or the Git metadata"
  tree_sum "$T/b-before" "$R/.git"; tree_sum "$T/b-snap-before" "$FX/snap-cut"
  view --repo "$R" --out "$T/b-out" > /dev/null 2>&1; rc1=$?
  qview --repo "$R" --at "$AT_CLOSING" --out "$T/b-out2"; rc2=$?
  qview --records "$FX/snap-cut" --out "$T/b-out3"; rc3=$?
  t "B three views ran (exit 0)" eq "$rc1$rc2$rc3" 000
  tree_sum "$T/b-after" "$R/.git"; tree_sum "$T/b-snap-after" "$FX/snap-cut"
  t "B the record tree and the Git metadata are identical before and after" cmp -s "$T/b-before" "$T/b-after"
  t "B the snapshot is identical before and after" cmp -s "$T/b-snap-before" "$T/b-snap-after"
fi

if sel C; then echo "C: run classification"
  P="$(sp "$O" "$TA")"
  t "C the ordinary run is a phase run" eq "$(q runattr "$P" "$A_ord" data-phase-run)" yes
  for k in A_dry A_lint A_review A_abort A_abortpass; do
    t "C $k is not a phase run" eq "$(q runattr "$P" "${!k}" data-phase-run)" no
  done
  t "C the dry-run folder is classified as a dry run" eq "$(q runattr "$P" "$A_dry" data-kind)" dry
  t "C the lint folder is classified as a lint" eq "$(q runattr "$P" "$A_lint" data-kind)" lint
  t "C the review folder is classified as a review" eq "$(q runattr "$P" "$A_review" data-kind)" review
  t "C only one run of the ticket counts as a phase run" eq "$(q attrs "$P" article run data-phase-run | tr ' ' '\n' | grep -c yes)" 1
  t "C the PR-gate folder is no run of the ticket" eq "$(q runattr "$P" "$A_pr" data-run)" -
  t "C the PR-gate folder is listed as a PR review" has " $(q attrs "$O/index.html" li pr-review data-run) " " $A_pr "
  t "C a PR review gets no run state: without a gate verdict it shows none recorded" eq "$(q prattr "$O/index.html" "$A_pr" data-state)" pr-no-verdict
  RPR=$A_pr
  t "C ... and links the PR gate's meta.json" has "$(q hrefs "$O/index.html" | grep -F "/$RPR/")" "/$RPR/meta.json"
  t "C an aborted run without a report shows abort recorded" eq "$(q runattr "$P" "$A_abort" data-state)" abort-recorded
  t "C an aborted run with a PASS shows abort recorded" eq "$(q runattr "$P" "$A_abortpass" data-state)" abort-recorded
  t "C ... and its PASS stays visible as history" eq "$(q fact "$P" "$A_abortpass" verdict)" PASS
fi

if sel D; then echo "D: run states, rules 1 to 3 with A1's differences"
  P="$(sp "$O" "$TC")"
  st(){ q runattr "$P" "${!1}" data-state; }
  t "D a NOT RUN report with an aborted marker: not launched" eq "$(st C_notrun)" not-launched
  t "D ... with its reason" has "$(q fact "$P" "$C_notrun" state)" "test -s C.1"
  t "D a NOT RUN report without a marker or meta.json (before 3.3.0): open, as the dispatcher reads it (rules.run_open, D9)" eq "$(st C_oldnotrun)" open
  t "D a closed run whose output.log says it did not start: not launched" eq "$(st C_lowdisk)" not-launched
  t "D ... with the RESOURCE LIMIT line as its reason" has "$(q fact "$P" "$C_lowdisk" state)" 99999
  t "D a watchdog stop (also exit 125) is a closed run, not a refusal" eq "$(st C_watchdog)" closed-awaiting-verdict
  t "D a report without meta.json (a close cut in the 3.3.0 order): open, as the dispatcher reads it (rules.run_open, D9)" eq "$(st C_reportonly)" open
  t "D meta.json without a report (a close cut in the v3.4.0 order): open (rules.run_open, D9)" eq "$(st C_metaonly)" open
  t "D an unreadable meta.json beside the report: close incomplete" eq "$(st C_badmeta)" close-incomplete
  t "D a meta.json whose run_id differs from the start state: close incomplete" eq "$(st C_mismatch)" close-incomplete
  t "D neither file and no marker: open" eq "$(st C_open)" open
  t "D a closed run with no verdict: closed, awaiting a verdict" eq "$(st C_awaiting)" closed-awaiting-verdict
  t "D a start that failed while registering (marker, no report): abort recorded" eq "$(st C_registering)" abort-recorded
  t "D a FAIL verdict: closed, FAIL" eq "$(q runattr "$(sp "$O" "$TB")" "$B_gap" data-state)" closed-fail
  t "D ... with its cause" has "$(q fact "$(sp "$O" "$TB")" "$B_gap" verdict)" PLAN_GAP
  t "D a PASS verdict: closed, PASS" eq "$(q runattr "$(sp "$O" "$TB")" "$B_p1pass" data-state)" closed-pass
fi

if sel E; then echo "E: unknown lineage"
  P="$(sp "$O" "$TB")"
  t "E the runs of a historical ticket sit on one session page, session unknown" eq "$(ls "$O/tasks/$TB/sessions" 2>&1)" unknown
  for k in B_p1fail B_p1pass B_gap; do
    t "E $k: session unknown" starts "$(q fact "$P" "${!k}" session)" unknown
    t "E $k: parent unknown" starts "$(q fact "$P" "${!k}" parent)" unknown
  done
  t "E a run shows its location, the checkout it ran in" eq "$(q fact "$P" "$B_p1fail" location)" "$WB"
  t "E the task page links no session other than the unknown one" eq "$(q hrefs "$O/tasks/$TB/index.html" | grep 'sessions/' | grep -vc '^sessions/unknown/')" 0
fi

if sel F; then echo "F: 3.0.x and 3.3.0 record shapes"
  TD=$(q taskattr "$O/index.html" "$KEY_D" data-task)
  t "F a 3.0.x ticket (start states without ticket or revision_hash) is listed under its 3.0.x key" test -n "$TD" -a "$TD" != -
  t "F ... closed by its 3.0.x report entry" eq "$(q taskattr "$O/index.html" "$KEY_D" data-state)" closed
  t "F ... its run renders" eq "$(q runattr "$(sp "$O" "$TD")" "$D_p1" data-state)" closed-pass
  t "F ... a closing record with no executor cost field shows the cost as unknown" starts "$(q fact "$(sp "$O" "$TD")" "$D_p1" executor_cost)" unknown
  t "F ... a start state with no revision shows the plan revision as unknown" starts "$(q fact "$(sp "$O" "$TD")" "$D_p1" revision)" unknown
  t "F a 3.3.0 closing record with a null executor cost and no usage record shows unknown: not recorded" eq "$(q fact "$(sp "$O" "$TC")" "$C_awaiting" executor_cost)" "unknown: not recorded"
  t "F a 3.3.0 closing record with a cost shows it" has "$(q fact "$(sp "$O" "$TC")" "$C_watchdog" executor_cost)" 0.0123
  t "F a 3.3.0 start state shows its plan revision" has "$(q fact "$(sp "$O" "$TA")" "$A_ord" revision)" "$REV_A"
  t "F a 3.0.x start state joins the ticket its checkout id and plan make" eq "$(q runattr "$(sp "$O" "$TC")" "$F_p1" data-state)" closed-pass
  t "F in a snapshot (no live checkout read) the same run is listed under its 3.0.x key" test "$(q taskattr "$SV/index.html" "$WC::PLAN_C.md" data-task)" != -
  q30="3.0.x key"
  t "F a task grouped under its 3.0.x key says so on its page" grep -qF "$q30" "$O/tasks/$TD/index.html"
  t "F ... in a snapshot too" grep -qF "$q30" "$SV/tasks/$(q taskattr "$SV/index.html" "$WC::PLAN_C.md" data-task)/index.html"
  t "F ... and a 3.0.x run that joined its ticket does not" eq "$(grep -cF "$q30" "$O/tasks/$TC/index.html")" 0
  t "F a closing record with NaN or Infinity usage (hand-edited) shows it as unknown" eq "$(q fact "$(sp "$O" "$TC")" "$C_nan" executor_tokens | cut -c1-7)/$(q fact "$(sp "$O" "$TC")" "$C_nan" executor_cost | cut -c1-7)" "unknown/unknown"
  t "F a closing record whose usage records are incomplete says why its cost is unknown" eq "$(q fact "$(sp "$O" "$TC")" "$C_partial" executor_cost)" "unknown: a usage record is incomplete or missing"
  t "F frontier tokens of another session's transcript are marked estimated" eq "$(q fact "$(sp "$O" "$TA")" "$A_abortpass" frontier_tokens)" "97531 (estimated)"
fi

if sel G; then echo "G: split evidence"
  qview --records "$FX/snap-split" --out "$T/g-split"; t "G a snapshot holding the parent plan renders" eq $? 0
  t "G the parent's split table is shown" eq "$(q attrs "$T/g-split/tasks/$TP/index.html" section split data-split)" table
  t "G ... naming each child" eq "$(q attrs "$T/g-split/tasks/$TP/index.html" li split-child data-child)" "P-a P-b"
  t "G a child plan with phases is no split" eq "$(q attrs "$T/g-split/tasks/$TPa/index.html" section split data-split)" none
  qview --records "$FX/snap-nosplit" --out "$T/g-nosplit"; t "G a snapshot without the parent plan renders" eq $? 0
  t "G the parent's split evidence is named as missing" eq "$(q attrs "$T/g-nosplit/tasks/$TP/index.html" section split data-split)" missing
  t "G no split child is invented anywhere" eq "$(cat "$T"/g-nosplit/index.html "$T"/g-nosplit/tasks/*/index.html | grep -c 'split-child')" 0
  t "G the parent page links to no child task" eq "$(q hrefs "$T/g-nosplit/tasks/$TP/index.html" | grep -c "$TPa")" 0
  qview --records "$FX/snap-split" --at "$AT_CHILD" --out "$T/g-early"
  t "G before any record of the parent (made by --estimate, no time), it is listed with its existence unknown" eq "$(q attrs "$T/g-early/index.html" li task data-task | tr ' ' '\n' | grep -c "^$TP\$")/$(q taskattr "$T/g-early/index.html" "$KEY_P" data-state)" 1/unknown
fi

if sel H; then echo "H: cutoff, provable from a snapshot"
  qview --records "$FX/snap-cut" --at "$AT_CUT" --out "$T/h"; t "H the snapshot renders at its capture time" eq $? 0
  P="$(sp "$T/h" "$TA")"
  t "H the run closed before the snapshot shows closed, awaiting a verdict" eq "$(q runattr "$P" "$A_ord" data-state)" closed-awaiting-verdict
  t "H the executor usage in the snapshot is kept" eq "$(q fact "$P" "$A_ord" executor_tokens)" 4242
  t "H without --at, a snapshot's cutoff moves back to its capture time and says so" eq "$(q attrs "$SV/index.html" p cutoff data-moved)" yes
  hz=$(q attrs "$SV/index.html" p cutoff data-horizon)
  t "H ... the cutoff is the capture time" eq "$(q attrs "$SV/index.html" p cutoff data-cutoff)/$hz" "$hz/$(q attrs "$T/h/index.html" p cutoff data-cutoff)$([ "$hz" = - ] && echo /none)"
  # A newer revision of ticket A, approved before the capture, whose plan read the copy does not hold.
  cp -R "$FX/snap-cut" "$T/h-rev"
  "$PY" -I -B - "$T/h-rev/drift.json" "$TA" <<'PY'
import json, sys
drift = json.load(open(sys.argv[1]))
revisions = drift["tickets"][sys.argv[2]]["revisions"]
revisions.append(dict(revisions[0], n=2, hash="9" * 16))
open(sys.argv[1], "w").write(json.dumps(drift))
PY
  qview --records "$T/h-rev" --out "$T/h-rev-out"
  t "H a newest revision without a plan read never borrows an older revision's text" eq "$(q fact "$T/h-rev-out/tasks/$TA/index.html" - revision)" -
  t "H ... and its missing plan read is named" grep -qF "revision 2 (9999999999999999)" "$T/h-rev-out/tasks/$TA/index.html"
  t "H ... and a snapshot never reads the live plan file instead (the checkout holds one)" starts "$(q fact "$T/h-rev-out/tasks/$TA/index.html" - mandate)" unknown
fi

if sel I; then echo "I: cutoff, ambiguous on final records"
  qview --repo "$R" --at "$AT_CLOSING" --out "$T/i"; t "I final records render at a cutoff inside the close bounds" eq $? 0
  P="$(sp "$T/i" "$TA")"
  t "I the close status at the cutoff is unknown" eq "$(q runattr "$P" "$A_ord" data-state)" unknown
  t "I the later verdict is withheld" starts "$(q fact "$P" "$A_ord" verdict)" unknown
  t "I the frontier tokens of the later verdict are withheld" eq "$(q runtext "$P" "$A_ord" | grep -c 97531)" 0
  t "I executor usage written at an unplaced close is withheld" starts "$(q fact "$P" "$A_ord" executor_tokens)" unknown
  t "I the report written at an unplaced close is withheld" eq "$(q runtext "$P" "$A_ord" | grep -c "DELEGATE RESULT $A_ord")" 0
  qview --repo "$R" --at "$AT_OPEN" --out "$T/i2"
  t "I before started + seconds the run is open" eq "$(q runattr "$(sp "$T/i2" "$TA")" "$A_ord" data-state)" open
  qview --repo "$R" --at "$AT_BEFORE" --out "$T/i3"
  t "I before it started the run is not shown (its task is)" eq "$(q runattr "$(sp "$T/i3" "$TA")" "$A_ord" data-run)$(test -f "$T/i3/tasks/$TA/index.html" && echo +)" -+
  qview --repo "$R" --at "$AT_END" --out "$T/i4"
  t "I after the verdict the run is closed with its verdict" eq "$(q runattr "$(sp "$T/i4" "$TA")" "$A_ord" data-state)" closed-pass
  t "I ... and its frontier tokens" eq "$(q fact "$(sp "$T/i4" "$TA")" "$A_ord" frontier_tokens)" 97531
  t "I ... and its report" eq "$(q runtext "$(sp "$T/i4" "$TA")" "$A_ord" | grep -c "DELEGATE RESULT $A_ord")" 1
fi

if sel J; then echo "J: the inbox of open items"
  TD=$(q taskattr "$O/index.html" "$KEY_D" data-task)
  t "J the open FAIL with no later retry is an item of its task (an earlier PASS of its phase resolves nothing)" eq "$(q taskitems "$O/index.html" "$TB")" "fail-$B_gap"
  t "J the DRIFT BLOCK is an item of its task" eq "$(q taskitems "$O/index.html" "$TC")" drift-block
  t "J the 3.0.x FAIL is an item of its task" eq "$(q taskitems "$O/index.html" "$TD")" "fail-$D_p2"
  t "J three open items in all; the FAIL a passing retry resolved is none" eq "$(q attrs "$O/index.html" li item data-item | wc -w | tr -d ' ')" 3
  t "J each item links into its task" q itemlinks "$O"
  t "J every task is listed with a page" eq "$(for x in $(q attrs "$O/index.html" li task data-task); do [ -f "$O/tasks/$x/index.html" ] || echo "$x"; done)$(q attrs "$O/index.html" li task data-task | wc -w | tr -d ' ')" 4
  t "J the unrecorded verifier rejections are named as a gap" has " $(q attrs "$O/index.html" li gap data-gap) " " verifier-rejections "
  qview --repo "$R" --at "$AT_FAIL" --out "$T/j"
  t "J at a cutoff before the retry, the first FAIL is open" eq "$(q taskitems "$T/j/index.html" "$TB")" "fail-$B_p1fail"
  t "J ... and the DRIFT BLOCK, recorded later, is not shown" eq "$(q taskitems "$T/j/index.html" "$TC")" ""
  qview --repo "$R" --at "$AT_NO_B" --out "$T/j0"
  t "J a task whose every record is later than the cutoff is listed, its existence unknown" eq "$(q taskattr "$T/j0/index.html" "$KEY_B" data-state)" unknown
  t "J each inbox entry shows its task's last observation (here its newest drift check)" eq "$(q tasklast "$O/index.html" "$TC")" "$LAST_C"
  t "J ... at a cutoff, the newest observation placed by then (here a verdict)" eq "$(q tasklast "$T/j/index.html" "$TB")" "$LAST_FAIL"
  t "J at the horizon, the task's test report on file is a fact of its task" eq "$(q fact "$O/tasks/$TB/index.html" - test_report)" "REPORT_B-${TB:0:8}.md"
  t "J ... and a test report on file but with no closure placed before the cutoff is unknown" starts "$(q fact "$T/j/tasks/$TB/index.html" - test_report)" unknown
fi

if sel K; then echo "K: record text as plain text"
  t "K every page: a CSP, no script, object, embed, iframe or img element, inline handler or style attribute; a language, viewport, skip link and main landmark" q access "$O"
  t "K record text renders escaped" grep -rqF '&lt;script&gt;alert(1)&lt;/script&gt;' "$O"
  t "K the stylesheet is a file of the export" test -f "$O/assets/govern.css"
fi

if sel L; then echo "L: a source link on every fact"
  t "L every fact on every page links to an existing record file" q factsok "$O"
  P="$(sp "$O" "$TB")"; RB=$B_gap; miss=""
  for f in state session parent phase executor verdict executor_cost revision; do
    [ "$(q fact "$P" "$RB" $f)" = - ] && miss="$miss $f"
  done
  t "L a run shows its state, session, parent, phase, executor, verdict, cost and revision as facts" eq "$miss" ""
fi

if sel M; then echo "M: keyboard and phone width"
  CSS="$O/assets/govern.css"
  t "M focus is visible" grep -q ':focus-visible' "$CSS"
  t "M dark and light themes" grep -q 'prefers-color-scheme: *dark' "$CSS"
  t "M a narrow-screen layout" grep -qE '@media[^{]*max-width' "$CSS"
  t "M the phase graph follows After: and draws planned and observed apart" eq "$(q phases "$O/tasks/$TA/index.html")" "1::True:True 2:1:True:True"
fi

if sel N; then echo "N: deterministic export and its manifest"
  while [ $SECONDS = $N1 ]; do sleep 0.1; done        # a page that leaked the time of the view differs now, even to the second
  view --repo "$R" --at "$AT_END" --out "$T/n2" > /dev/null 2>&1       # ... or the order of a set, which another process orders anew
  t "N the same records and cutoff give identical pages" diff -r "$T/n1" "$T/n2"
  t "N the export carries its manifest" test -f "$T/n1/.govern-view"
  SB="$T/n1/tasks/$TB/sessions/unknown/index.html"     # B's runs start after the earlier cutoff below
  echo mine > "$T/n1/notes.txt" 2> /dev/null; pre=$(test -f "$SB" && echo had)
  qview --repo "$R" --at "$AT_NO_B" --out "$T/n1"; t "N a second view into its own export: exit 0" eq $? 0
  t "N ... removes a page the earlier cutoff does not have" eq "$pre$(test -e "$SB" || echo -gone)" had-gone
  t "N ... keeps a file it did not write" eq "$(cat "$T/n1/notes.txt" 2>&1)" mine
  # a page and the manifest replaced by symlinks to files outside the export: the next view replaces the links and
  # writes nothing through them
  echo theirs > "$T/outside1.txt"; echo theirs > "$T/outside2.txt"
  ln -sf "$T/outside1.txt" "$T/n1/index.html"; ln -sf "$T/outside2.txt" "$T/n1/.govern-view"
  qview --repo "$R" --at "$AT_NO_B" --out "$T/n1"
  t "N ... writes no page or manifest through a symlink planted in its folder" \
    eq "$(cat "$T/outside1.txt" "$T/outside2.txt" | tr '\n' ' ')$(test -L "$T/n1/index.html" || test -L "$T/n1/.govern-view" || test ! -f "$T/n1/index.html" || test ! -f "$T/n1/.govern-view" || echo replaced)" "theirs theirs replaced"
fi

finish
