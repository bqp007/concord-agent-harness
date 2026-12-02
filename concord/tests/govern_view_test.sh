#!/bin/bash
# govern.py view: the static, read-only governance view of Concord's records (governance plan, step A1). Pages render
# from fixture record trees of every shape Concord 3.3.0 and 3.0.x write: the command line and its --out guard (A); no
# write to the records or the Git metadata (B); only an ordinary run counts as a phase run, beside dry-, lint-,
# review- and pr<n>- folders and aborted runs, and an aborted run's PASS stays visible (C); run states, rules 1 to 3
# with A1's differences (D); session and parent unknown, no invented tree (E); 3.0.x and 3.3.0 start states and
# closing records without usage (F); split evidence shown, or named as missing (G); the cutoff, provable from a
# snapshot (H) and ambiguous on final records (I); the inbox of open items across tasks (J); record text as plain text
# under a strict content security policy (K); a source link on every fact (L); keyboard and phone width (M); a
# deterministic export and its manifest (N). Zero model tokens, offline, fake HOME.
# Run: bash ~/.claude/concord/tests/govern_view_test.sh [A-N]...   (no letter = every letter; exit 0 = every check passed)
#      bash ~/.claude/concord/tests/govern_view_test.sh --fixtures DIR   (write the fixture trees into DIR and exit)
set -u
SRC="$(cd "$(dirname "$0")/.." && pwd -P)"
T="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/govern-view-test.XXXXXX")" && pwd -P)"; export T
trap 'chmod -R u+rwx "$T" 2> /dev/null; rm -rf "$T"' EXIT
mkdir -p "$T/concord" "$T/home"
[ -f "$SRC/govern.py" ] && cp -p "$SRC/govern.py" "$T/concord/"
# The /usr/bin git and python3 are xcrun shims that print cache warnings inside the macOS sandbox: prefer the real ones.
XDEV="$(xcode-select -p 2>/dev/null)"; [ -n "$XDEV" ] && [ -x "$XDEV/usr/bin/git" ] && [ -x "$XDEV/usr/bin/python3" ] && export PATH="$XDEV/usr/bin:$PATH"
export HOME="$T/home"
PY="$(command -v python3)"
pass=0; fail=0
ok(){ pass=$((pass+1)); echo "  ok   $1"; }
bad(){ fail=$((fail+1)); echo "  FAIL $1"; }
t(){ local name=$1; shift; if "$@" > /dev/null 2>&1; then ok "$name"; else bad "$name"; fi; }
eq(){ [ "$1" = "$2" ]; }
starts(){ case "$1" in "$2"*) return 0;; esac; return 1; }
has(){ case "$1" in *"$2"*) return 0;; esac; return 1; }
rc2(){ local word=$1; shift; "$@" > "$T/rc2.out" 2>&1; [ $? = 2 ] && has "$(< "$T/rc2.out")" "$word"; }   # exit 2, naming WORD

# ---------- fixtures: one git repository with live records, three snapshots ----------
cat > "$T/mkfix.py" <<'PY'
import hashlib, json, os, shutil, subprocess, sys
root = sys.argv[1]
T0 = 1793000000.0          # 2026-10-26
T1 = T0 + 5000             # ticket E's run starts here
CID = "c1d2e3f4a5b6c7d8"   # the checkout id of the fixture repository (<git-dir>/concord-id)
repo = os.path.join(root, "repo")
os.makedirs(repo)
G = ["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false"]
def sh(*args):
    subprocess.run(G + list(args), cwd=repo, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)
def tid(cid, plan):   # Concord's ticket id: the first 16 hex of SHA-256 of "<checkout id>::<plan path>"
    return hashlib.sha256(("%s::%s" % (cid, plan)).encode()).hexdigest()[:16]
sh("init", "-q")
write(os.path.join(repo, "a.py"), "x = 1\n")
sh("add", "a.py"); sh("commit", "-qm", "init")
write(os.path.join(repo, ".git", "concord-id"), CID + "\n")
rec = os.path.join(repo, ".git", "concord")
INJ = "<script>alert(1)</script>"
IMG = "<img src=x onerror=alert(1)>"

def plan_text(name, split=None):
    head = "# Plan: Ticket %s %s\n\nTier: M\nSize: ~120 lines\nTests: +40/-0 lines\nDone when: the fixture renders\n\n" % (name, INJ)
    if split:
        rows = "".join("| %s | its part works | %s.py | none | - |\n" % (c, c) for c in split)
        return head + "## Split\n| Child | Done when | Files | Interface it gives the others | After |\n|---|---|---|---|---|\n" + rows
    return head + ("## Phase 1 - First part\nExecutor: free-deepseek-flash\nRisk: medium\nSize: ~60 lines\nFiles: a.py\n"
                   "Acceptance:\n- `true`\n\n## Phase 2 - Second part %s\nExecutor: planner\nRisk: low\nSize: ~60 lines\n"
                   "After: 1 (needs the first part)\nFiles: b.py\nAcceptance:\n- `true`\n" % IMG)

def state33(rid, plan, phase, started, rev_hash, mode="full"):
    return {"run_id": rid, "repo": repo, "plan": plan, "plan_hash": "0" * 64, "ticket": tid(CID, plan), "revision": 1,
            "revision_hash": rev_hash, "acceptance_expect": ["green"], "phase": phase,
            "who": "planner" if mode == "session" else "executor",
            "executor": "planner" if mode == "session" else "opencode",
            "model": "planner" if mode == "session" else "opencode/deepseek-v4.1-flash-free#high",
            "name": "planner" if mode == "session" else "free-deepseek-flash", "mode": mode, "files": ["a.py"],
            "follow_through": [], "acceptance": ["true"], "notes": [], "risk": "medium", "head_before": "0" * 40,
            "branch_before": "main", "started": started, "pid": 31337}

def state30(rid, repo_path, plan, phase, started):
    return {"run_id": rid, "repo": repo_path, "plan": plan, "plan_hash": "0" * 64, "phase": phase, "who": "executor",
            "executor": "opencode", "model": "opencode-go/deepseek-v4.1-flash", "name": "deepseek-flash", "mode": "full",
            "files": ["a.py"], "acceptance": ["true"], "backed_up": [], "notes": [], "track_ignored": [],
            "head_before": "0" * 40, "branch_before": "main", "started": started, "pre": {}, "pid": 31338}

def meta33(st, seconds, verdict=None, cause=None, verdict_at=None, cost=None, tokens=None, frontier=None, rc=0, note="",
           rid=None):
    m = {"run_id": rid or st["run_id"], "repo": st["repo"], "who": st["who"], "executor": st["executor"],
         "model": st["model"], "name": st["name"], "mode": st["mode"], "rc": rc, "seconds": seconds,
         "plan": st["plan"], "phase": st["phase"], "plan_modified": False, "files": ["a.py"], "acceptance": ["true"],
         "acceptance_expect": ["green"], "changed": ["a.py"], "created": [], "deleted": [], "out_of_scope": [],
         "generated": [], "backed_up": [], "head_before": "0" * 40, "head_after": "0" * 40, "branch_before": "main",
         "branch_after": "main", "started": st["started"], "verdict": verdict, "cause": cause, "provider_refusals": [],
         "risk": "medium", "diff_lines": 12, "user_approved": [], "acceptance_after_rc": [0],
         "ticket": st.get("ticket"), "revision": st.get("revision"), "revision_hash": st.get("revision_hash"),
         "executor_tokens": tokens, "executor_cost": cost, "executor_cache_read": 0 if tokens is not None else None,
         "usage": ({"input": tokens, "output": 10, "cache_read": 0, "cost_usd": cost} if tokens is not None else None)}
    if verdict is not None:
        m.update(verdict_note=note, verdict_at=verdict_at)
    if frontier is not None:
        m.update(frontier_tokens=frontier, frontier_cache_read=0, frontier_tokens_mode="manual")
    return m

def meta30(st, seconds, verdict=None, cause=None, verdict_at=None):
    m = {"run_id": st["run_id"], "repo": st["repo"], "who": st["who"], "executor": st["executor"], "model": st["model"],
         "name": st["name"], "mode": st["mode"], "rc": 0, "seconds": seconds, "plan": st["plan"], "phase": st["phase"],
         "plan_modified": False, "files": ["a.py"], "acceptance": ["true"], "changed": ["a.py"], "created": [],
         "deleted": [], "out_of_scope": [], "backed_up": [], "head_before": "0" * 40, "head_after": "0" * 40,
         "branch_before": "main", "branch_after": "main", "started": st["started"], "verdict": verdict, "cause": cause}
    if verdict is not None:
        m.update(verdict_note="", verdict_at=verdict_at)
    return m

def run(base, rid, state=None, meta=None, report=None, aborted=None, log=None, prompt=None, raw_meta=None):
    d = os.path.join(base, rid)
    os.makedirs(d)
    if state is not None:
        write(os.path.join(d, "state.json"), json.dumps(state))
    if meta is not None:
        write(os.path.join(d, "meta.json"), json.dumps(meta, indent=1))
    if raw_meta is not None:
        write(os.path.join(d, "meta.json"), raw_meta)
    if report is not None:
        write(os.path.join(d, "report.md"), report)
    if aborted is not None:
        write(os.path.join(d, "aborted"), "%r\n" % aborted)
    if log is not None:
        write(os.path.join(d, "output.log"), log)
    if prompt is not None:
        write(os.path.join(d, "prompt.txt"), prompt)

ids, runs, keys = {}, {}, {}
REV = {"A": "1a1a1a1a1a1a1a1a", "B": "2b2b2b2b2b2b2b2b", "C": "3c3c3c3c3c3c3c3c", "E": "5e5e5e5e5e5e5e5e",
       "F": "6f6f6f6f6f6f6f6f"}
AT = {"A": T0 + 10, "B": T0 + 20, "C": T0 + 30, "E": T0 + 40, "F": T0 + 50}
LAST = {"A": T0 + 450, "B": T0 + 1550, "C": T0 + 3000, "E": T1 + 1100, "F": T0 + 4200}
tickets = {}
for n in "ABCEF":
    plan = "PLAN_%s.md" % n
    ids[n], keys[n] = tid(CID, plan), "%s::%s" % (CID, plan)
    tickets[ids[n]] = {"key": keys[n], "plan": plan, "checkout": repo,
                       "revisions": [{"n": 1, "hash": REV[n], "at": AT[n]}], "estimate": 45, "base": "0" * 40,
                       "elapsed": 600.0, "last": LAST[n], "pre": {}, "level": "BLOCK" if n == "C" else "OK"}
    write(os.path.join(rec, "plan-reads", REV[n] + ".md"), plan_text(n))
    write(os.path.join(repo, plan), plan_text(n))
OLD = "/nonexistent/old-checkout"
keys["D"] = OLD + "::PLAN_D.md"
drift = {"tickets": tickets,
         OLD: {"plan": "PLAN_D.md", "base": "0" * 40, "elapsed": 300.0, "last": T0 - 50500, "pre": {}},
         "verdicts": {}, "estimates": {"PLAN_D.md": 30}, "reports": {keys["D"]: T0 - 50000}}
write(os.path.join(rec, "drift.json"), json.dumps(drift, indent=1))

# Ticket A: the run classification set, beside one ordinary run.
def a(rid, phase, started):
    runs[rid.split("|")[0]] = rid.split("|")[1]
    return state33(rid.split("|")[1], "PLAN_A.md", phase, started, REV["A"])
s = a("A_ord|20261026-090000-freedeepseekflash-p1", 1, T0 + 100)
run(rec, s["run_id"], s, meta33(s, 50, "PASS", None, T0 + 400, 0.002, 900), "PASS report\n")
for key, rid, started in (("A_dry", "20261026-090100-dry-freedeepseekflash-p1", T0 + 200),
                          ("A_lint", "20261026-090110-lint-freedeepseekflash-p1", T0 + 210),
                          ("A_review", "20261026-090120-review-freedeepseekflash-p1", T0 + 220)):
    s = a("%s|%s" % (key, rid), 1, started)
    run(rec, rid, s, meta33(s, 20, "PASS", None, started + 100, 0.001, 100), "report\n")
# PR-gate folders as Concord's PR gate writes them: meta.json (kind "pr-review", the reviews) and the review packet,
# no start state and no report; the gate's verdict and verdict_at join meta.json once one is given.
def pr_gate(key, rid, pr, verdict=None, verdict_at=None):
    runs[key] = rid
    m = {"kind": "pr-review", "pr": pr, "slug": "owner/repo", "base": "main", "head": rid.split("-")[1] + "0" * 32,
         "files": ["a.py"], "excluded": [], "tier": "medium", "run_id": rid,
         "reviews": [{"reviewer": "deepseek-flash", "verdict": "CLEAN", "blockers": 0, "highs": 0}]}
    if verdict is not None:
        m.update(verdict=verdict, cause=None, verdict_note="", verdict_at=verdict_at)
    run(rec, rid, meta=m)
    write(os.path.join(rec, rid, "review-packet-1.md"), "# Review packet\n")
pr_gate("A_pr", "pr7-39b37c47-deepseekflash-1", 7)
pr_gate("A_prv", "pr8-4a4a4a4a-packet-1", 8, "PASS", T0 + 260)
s = a("A_abort|20261026-090200-freedeepseekflash-p2", 2, T0 + 300)
run(rec, s["run_id"], s, aborted=T0 + 310)
s = a("A_abortpass|20261026-090220-freedeepseekflash-p2", 2, T0 + 320)
run(rec, s["run_id"], s, meta33(s, 20, "PASS", None, T0 + 420, 0.001, 100), "PASS report\n", aborted=T0 + 430)

# Ticket B: a FAIL that a passing retry of the same phase resolves, and a FAIL with no retry.
def b(key, rid, phase, started):
    runs[key] = rid
    return state33(rid, "PLAN_B.md", phase, started, REV["B"])
s = b("B_p1fail", "20261026-091640-freedeepseekflash-p1", 1, T0 + 1000)
run(rec, s["run_id"], s, meta33(s, 60, "FAIL", "EXECUTOR", T0 + 1100, 0.002, 800), "FAIL report\n",
    prompt="phase 1 task\n")
s = b("B_p1pass", "20261026-092000-freedeepseekflash-p1", 1, T0 + 1200)
run(rec, s["run_id"], s, meta33(s, 60, "PASS", None, T0 + 1300, 0.002, 800), "PASS report\n")
s = b("B_p2early", "20261026-092230-freedeepseekflash-p2", 2, T0 + 1350)     # a PASS before the FAIL resolves nothing
run(rec, s["run_id"], s, meta33(s, 30, "PASS", None, T0 + 1390, 0.001, 300), "PASS report\n")
s = b("B_p2fail", "20261026-092320-freedeepseekflash-p2", 2, T0 + 1400)
run(rec, s["run_id"], s, meta33(s, 60, "FAIL", "PLAN_GAP", T0 + 1500, 0.002, 800, note="needs " + INJ),
    "FAIL report " + INJ + "\n", log="executor output " + IMG + "\n")
write(os.path.join(rec, "reports", "REPORT_B-%s.md" % ids["B"][:8]), "# Test report B\n")

# Ticket C: a DRIFT BLOCK, and one run per state of rules 1 to 3.
def c(key, rid, phase, started, mode="full"):
    runs[key] = rid
    return state33(rid, "PLAN_C.md", phase, started, REV["C"], mode)
s = c("C_notrun", "20261026-100000-freedeepseekflash-p1", 1, T0 + 2000)
run(rec, s["run_id"], s, report="NOT RUN %s: these acceptance commands already pass BEFORE the change: true. Mark each "
    "(characterization) if it guards existing behaviour.\n" % s["run_id"], aborted=T0 + 2001)
s = c("C_lowdisk", "20261026-100010-freedeepseekflash-p1", 1, T0 + 2010)
run(rec, s["run_id"], s, meta33(s, 0.1, rc=125), "run report\n",
    log="RESOURCE LIMIT: free disk 1.2 GB below the 2 GB floor; the run did not start (free disk, re-run; not an attempt)\n")
s = c("C_watchdog", "20261026-100020-freedeepseekflash-p1", 1, T0 + 2020)
run(rec, s["run_id"], s, meta33(s, 900, rc=125), "run report\n",
    log="working\n\nRESOURCE LIMIT: memory 9 GB above the 8 GB cap; the run was stopped (FAIL EXECUTOR, or PLAN_GAP if it needs more)\n")
s = c("C_reportonly", "20261026-100030-freedeepseekflash-p1", 1, T0 + 2030)
run(rec, s["run_id"], s, report="run report\n")
s = c("C_metaonly", "20261026-100040-freedeepseekflash-p1", 1, T0 + 2040)
run(rec, s["run_id"], s, meta33(s, 30))
s = c("C_badmeta", "20261026-100050-freedeepseekflash-p1", 1, T0 + 2050)
run(rec, s["run_id"], s, report="run report\n", raw_meta='{\n "run_id": "%s",\n "repo": ' % s["run_id"])
s = c("C_mismatch", "20261026-100100-freedeepseekflash-p1", 1, T0 + 2060)
run(rec, s["run_id"], s, meta33(s, 30, rid="20261026-100059-freedeepseekflash-p1"), "run report\n")
s = c("C_open", "20261026-100110-freedeepseekflash-p1", 1, T0 + 2070)
run(rec, s["run_id"], s)
s = c("C_awaiting", "20261026-100120-planner-p2", 2, T0 + 2080, mode="session")
run(rec, s["run_id"], s, meta33(s, 30), "session run report\n")
s = c("C_oldnotrun", "20261026-100140-freedeepseekflash-p1", 1, T0 + 2100)    # versions before 3.3.0: no marker
run(rec, s["run_id"], s, report="NOT RUN %s: every acceptance command already passes BEFORE the change, so the "
    "executor would be graded by tests that do not test this phase.\n" % s["run_id"])
s = c("C_nan", "20261026-100150-freedeepseekflash-p1", 1, T0 + 2110)          # a hand-edited closing record
m = meta33(s, 30)
m.update(executor_tokens=float("nan"), executor_cost=float("inf"))
run(rec, s["run_id"], s, m, "run report\n")
runs["C_registering"] = "20261026-100130-freedeepseekflash-p2"
run(rec, runs["C_registering"], {"run_id": runs["C_registering"], "repo": repo, "plan": "PLAN_C.md", "phase": 2,
                                 "started": T0 + 2090, "registering": True}, aborted=T0 + 2091)

# Ticket D: 3.0.x records, closed by a 3.0.x "reports" entry; its checkout folder is gone.
runs["D_p1"], runs["D_p2"] = "20261025-050000-deepseekflash-p1", "20261025-053000-deepseekflash-p2"
s = state30(runs["D_p1"], OLD, "PLAN_D.md", 1, T0 - 60000)
run(rec, s["run_id"], s, meta30(s, 100, "PASS", None, T0 - 59000), "PASS report\n")
s = state30(runs["D_p2"], OLD, "PLAN_D.md", 2, T0 - 58000)
run(rec, s["run_id"], s, meta30(s, 100, "FAIL", "TEST_DEFECT", T0 - 57000), "FAIL report\n")

# Ticket E: closed at T1 + 100, verdict at T1 + 1000; the cutoff cases.
runs["E_p1"] = "20261026-110000-freedeepseekflash-p1"
s = state33(runs["E_p1"], "PLAN_E.md", 1, T1, REV["E"])
run(rec, s["run_id"], s, meta33(s, 100, "PASS", None, T1 + 1000, 0.0123, 4242, frontier=97531), "PASS report\n")

# Ticket F: a 3.0.x start state (no ticket) in the live repository, whose concord-id file names the ticket.
runs["F_p1"] = "20261026-113000-deepseekflash-p1"
s = state30(runs["F_p1"], repo, "PLAN_F.md", 1, T0 + 4000)
run(rec, s["run_id"], s, meta30(s, 100, "PASS", None, T0 + 4100), "PASS report\n")

# snap-cut: the records copied after E's close and before its verdict, with the time they were captured; it holds
# nothing written after that time (E's newest drift check included).
cut = os.path.join(root, "snap-cut")
shutil.copytree(rec, cut)
dc = json.load(open(os.path.join(cut, "drift.json")))
dc["tickets"][ids["E"]]["last"] = T1 + 400
write(os.path.join(cut, "drift.json"), json.dumps(dc, indent=1))
s = state33(runs["E_p1"], "PLAN_E.md", 1, T1, REV["E"])
write(os.path.join(cut, runs["E_p1"], "meta.json"), json.dumps(meta33(s, 100, None, None, None, 0.0123, 4242), indent=1))
write(os.path.join(cut, "snapshot.json"), json.dumps({"captured": T1 + 500}))

# snap-split and snap-nosplit: a split parent created by --estimate (no revision) and its two children.
P = "/nonexistent/split-parent"
for name, with_plan in (("snap-split", True), ("snap-nosplit", False)):
    base = os.path.join(root, name)
    tk = {}
    for n, plan, rev in (("P", "PLAN_P.md", None), ("Pa", "PLAN_P-a.md", "7a7a7a7a7a7a7a7a"),
                         ("Pb", "PLAN_P-b.md", "7b7b7b7b7b7b7b7b")):
        ids[n], keys[n] = tid("d4d4d4d4d4d4d4d4", plan), "d4d4d4d4d4d4d4d4::" + plan
        tk[ids[n]] = {"key": keys[n], "plan": plan, "checkout": P if n == "P" else P + "-" + n[-1],
                      "revisions": [{"n": 1, "hash": rev, "at": T0 + 7000}] if rev else [], "estimate": 120}
        if rev:
            write(os.path.join(base, "plan-reads", rev + ".md"), plan_text(n))
    write(os.path.join(base, "drift.json"), json.dumps({"tickets": tk}, indent=1))
    snap = {"captured": T0 + 9000, "plans": {}}
    if with_plan:
        write(os.path.join(base, "plans", "PLAN_P.md"), plan_text("P", split=["P-a", "P-b"]))
        snap["plans"][ids["P"]] = "plans/PLAN_P.md"
    write(os.path.join(base, "snapshot.json"), json.dumps(snap))

write(os.path.join(root, "ids.json"), json.dumps({"T0": T0, "T1": T1, "repo": repo, "records": rec, "ids": ids,
                                                   "keys": keys, "runs": runs}, indent=1))
PY

if [ "${1:-}" = "--fixtures" ]; then
  [ -n "${2:-}" ] || { echo "usage: $0 --fixtures DIR" >&2; exit 2; }
  mkdir -p "$2" && "$PY" -I -B "$T/mkfix.py" "$(cd "$2" && pwd -P)/fixtures" && echo "fixtures in $2/fixtures" && exit 0
  exit 1
fi
SEL="${*:-ABCDEFGHIJKLMN}"
sel(){ case "$SEL" in *$1*) return 0;; esac; return 1; }

FX="$T/fx"; mkdir -p "$FX"
"$PY" -I -B "$T/mkfix.py" "$FX" || { echo "setup failed: fixtures"; exit 1; }
R="$FX/repo"; REC="$R/.git/concord"
view(){ "$PY" -B "$T/concord/govern.py" view "$@"; }

# HTML queries over the rendered pages (the render contract):
#   run articles  <article class="run" id="run-RUN" data-run data-kind data-phase-run data-state>
#   facts         <div class="fact" data-fact="NAME"> ... <span class="v">VALUE</span> ... <a class="src" href="file://...">
#   inbox         <li class="task" data-task data-key data-state>, inside it <li class="item" data-item data-kind>,
#                 <li class="gap" data-gap>, <li class="pr-review" data-run>; the cutoff in <p class="cutoff" ...>
#   task page     <article class="item" id="item-ITEM" data-open>, <section class="split" data-split>,
#                 <li class="split-child" data-child>, <li class="phase" data-phase data-after> with .planned and .observed
cat > "$T/q.py" <<'PY'
import datetime, hashlib, json, os, re, sys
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
PARSED, JSON = {}, {}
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
def load_json(path):
    key = stamp(path)
    if key not in JSON:
        with open(path) as fh:
            JSON[key] = json.load(fh)
    return JSON[key]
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
    elif cmd == "json":                        # FILE KEY... -> the value under those keys (j)
        d = load_json(args[0])
        for k in args[1:]:
            d = d[k]
        print(d)
    elif cmd == "at":                          # EPOCH SECONDS -> their sum (at)
        print(repr(float(args[0]) + float(args[1])))
    elif cmd == "isoat":                       # EPOCH SECONDS -> their sum as ISO-8601 UTC (isoat)
        print(datetime.datetime.fromtimestamp(float(args[0]) + float(args[1]), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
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
# code a q.py run of its own gives; j, at, isoat and tree_sum ask it too. A question unanswered after 120 s stops it.
# q reads the whole answer before it prints it, so a reader that stops early (grep -q) leaves nothing in the pipe; two
# questions must never be asked at once (not in two parts of one pipeline): they share the pipe.
mkfifo "$T/q.in" "$T/q.out" || { echo "setup failed: the query pipes"; exit 1; }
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
j(){ q json "$FX/ids.json" "$@"; }                  # j KEY...: a value of the fixture's ids.json
at(){ q at "$1" "$2"; }                             # at EPOCH SECONDS: the --at value that many seconds later
isoat(){ q isoat "$1" "$2"; }                       # isoat EPOCH SECONDS: the same time in ISO-8601 UTC
tree_sum(){ q treesum "$@"; }                       # tree_sum OUT TOP...: every file and folder under each TOP into OUT
T0=$(j T0); T1=$(j T1)
TA=$(j ids A); TB=$(j ids B); TC=$(j ids C); TE=$(j ids E); TF=$(j ids F)
sp(){ echo "$1/tasks/$2/sessions/unknown/index.html"; }      # the session page of runs with no session record

# The live view at the default cutoff, used by most letters.
O="$T/out-live"; view --repo "$R" --out "$O" > "$T/live.out" 2>&1; LIVE_RC=$?
# The snapshot snap-cut viewed without --at, read by F and H.
SV="$T/out-snap"; if sel F || sel H; then view --records "$FX/snap-cut" --out "$SV" > /dev/null 2>&1; fi

if sel A; then echo "A: command line and the --out guard"
  t "A view renders the live records (exit 0)" eq "$LIVE_RC" 0
  t "A the inbox page exists" test -f "$O/index.html"
  t "A no subcommand: exit 2 with the usage" rc2 usage "$PY" -B "$T/concord/govern.py"
  t "A view without --out: exit 2 naming --out" rc2 --out view --repo "$R"
  t "A unreadable --at: exit 2 naming --at" rc2 --at view --repo "$R" --at not-a-time --out "$T/a-bad"
  t "A unreadable --at writes nothing" test ! -e "$T/a-bad"
  view --repo "$R" --at "$(at "$T0" 2000)" --out "$T/a-epoch" > /dev/null 2>&1; t "A --at in epoch seconds: exit 0" eq $? 0
  view --repo "$R" --at 2026-10-26T12:00:00Z --out "$T/a-iso" > /dev/null 2>&1; t "A --at in ISO-8601 UTC: exit 0" eq $? 0
  mkdir -p "$T/a-foreign" && echo mine > "$T/a-foreign/keep.txt"
  t "A --out holding files this command did not write: exit 2 naming --out" rc2 --out view --repo "$R" --out "$T/a-foreign"
  t "A ... and the folder is untouched" eq "$(ls "$T/a-foreign")" "keep.txt"
  # --out inside the records (.git/concord) lies inside the Git metadata: govern_view "A --out inside the Git metadata: exit 2 naming --out" and its "A ... and nothing is created there"
  t "A --out inside the Git metadata: exit 2 naming --out" rc2 --out view --repo "$R" --out "$R/.git/view"
  t "A ... and nothing is created there" test ! -e "$R/.git/view"
  if [ -d "$R/.GIT" ]; then   # a case-insensitive file system (the macOS default) also spells .git as .GIT
    t "A --out inside the Git metadata spelled in another case: exit 2 naming --out" rc2 --out view --repo "$R" --out "$R/.GIT/view"
    t "A ... and nothing is created there" test ! -e "$R/.git/view"
  fi
  cp -R "$FX/snap-nosplit" "$T/a-snap"
  t "A --out inside a records snapshot: exit 2 naming --out" rc2 --out view --records "$T/a-snap" --out "$T/a-snap/view"
  t "A ... and nothing is created there" test ! -e "$T/a-snap/view"
  mkdir -p "$T/a-nogit"; t "A --repo outside a git repository: exit 2 naming --repo" rc2 --repo view --repo "$T/a-nogit" --out "$T/a-nogit-out"
fi

if sel B; then echo "B: no writes to the records or the Git metadata"
  tree_sum "$T/b-before" "$R/.git"; tree_sum "$T/b-snap-before" "$FX/snap-cut"
  view --repo "$R" --out "$T/b-out" > /dev/null 2>&1; rc1=$?
  view --repo "$R" --at "$(at "$T1" 500)" --out "$T/b-out2" > /dev/null 2>&1; rc2=$?
  view --records "$FX/snap-cut" --out "$T/b-out3" > /dev/null 2>&1; rc3=$?
  t "B three views ran (exit 0)" eq "$rc1$rc2$rc3" 000
  tree_sum "$T/b-after" "$R/.git"; tree_sum "$T/b-snap-after" "$FX/snap-cut"
  t "B the record tree and the Git metadata are identical before and after" cmp -s "$T/b-before" "$T/b-after"
  t "B the snapshot is identical before and after" cmp -s "$T/b-snap-before" "$T/b-snap-after"
fi

if sel C; then echo "C: run classification"
  P="$(sp "$O" "$TA")"
  t "C the ordinary run is a phase run" eq "$(q runattr "$P" "$(j runs A_ord)" data-phase-run)" yes
  for k in A_dry A_lint A_review A_abort A_abortpass; do
    t "C $k is not a phase run" eq "$(q runattr "$P" "$(j runs $k)" data-phase-run)" no
  done
  t "C the dry-run folder is classified as a dry run" eq "$(q runattr "$P" "$(j runs A_dry)" data-kind)" dry
  t "C the lint folder is classified as a lint" eq "$(q runattr "$P" "$(j runs A_lint)" data-kind)" lint
  t "C the review folder is classified as a review" eq "$(q runattr "$P" "$(j runs A_review)" data-kind)" review
  t "C only one run of the ticket counts as a phase run" eq "$(q attrs "$P" article run data-phase-run | tr ' ' '\n' | grep -c yes)" 1
  t "C the PR-gate folder is no run of the ticket" eq "$(q runattr "$P" "$(j runs A_pr)" data-run)" -
  t "C the PR-gate folder is listed as a PR review" has " $(q attrs "$O/index.html" li pr-review data-run) " " $(j runs A_pr) "
  t "C a PR review gets no run state: without a gate verdict it shows none recorded" eq "$(q prattr "$O/index.html" "$(j runs A_pr)" data-state)" pr-no-verdict
  RPR=$(j runs A_pr)
  t "C ... and links the PR gate's meta.json" has "$(q hrefs "$O/index.html" | grep -F "/$RPR/")" "/$RPR/meta.json"
  t "C a PR review with a gate verdict shows that verdict" eq "$(q prattr "$O/index.html" "$(j runs A_prv)" text | sed 's/ meta\.json$//')" "$(j runs A_prv) PR verdict PASS"
  view --repo "$R" --at "$(at "$T0" 240)" --out "$T/c-pr" > /dev/null 2>&1
  t "C at a cutoff before the gate verdict, that PR review is unknown" eq "$(q prattr "$T/c-pr/index.html" "$(j runs A_prv)" data-state)" unknown
  t "C an aborted run without a report shows abort recorded" eq "$(q runattr "$P" "$(j runs A_abort)" data-state)" abort-recorded
  t "C an aborted run with a PASS shows abort recorded" eq "$(q runattr "$P" "$(j runs A_abortpass)" data-state)" abort-recorded
  t "C ... and its PASS stays visible as history" eq "$(q fact "$P" "$(j runs A_abortpass)" verdict)" PASS
fi

if sel D; then echo "D: run states, rules 1 to 3 with A1's differences"
  P="$(sp "$O" "$TC")"
  st(){ q runattr "$P" "$(j runs "$1")" data-state; }
  t "D a NOT RUN report with an aborted marker: not launched" eq "$(st C_notrun)" not-launched
  t "D ... with its reason" has "$(q fact "$P" "$(j runs C_notrun)" state)" "already pass BEFORE the change"
  t "D a NOT RUN report without a marker (before 3.3.0): close incomplete, since rule 1 needs the marker" eq "$(st C_oldnotrun)" close-incomplete
  t "D ... and its state names the markerless refusal" has "$(q fact "$P" "$(j runs C_oldnotrun)" state)" "NOT RUN refusal without an aborted marker"
  t "D a closed run whose output.log says it did not start: not launched" eq "$(st C_lowdisk)" not-launched
  t "D ... with the RESOURCE LIMIT line as its reason" has "$(q fact "$P" "$(j runs C_lowdisk)" state)" "the run did not start"
  t "D a watchdog stop (also exit 125) is a closed run, not a refusal" eq "$(st C_watchdog)" closed-awaiting-verdict
  t "D a report without meta.json (3.3.0 order): close incomplete" eq "$(st C_reportonly)" close-incomplete
  t "D meta.json without a report (v3.4.0 order): close incomplete" eq "$(st C_metaonly)" close-incomplete
  t "D an unreadable meta.json beside the report: close incomplete" eq "$(st C_badmeta)" close-incomplete
  t "D a meta.json whose run_id differs from the start state: close incomplete" eq "$(st C_mismatch)" close-incomplete
  t "D neither file and no marker: open" eq "$(st C_open)" open
  t "D a closed run with no verdict: closed, awaiting a verdict" eq "$(st C_awaiting)" closed-awaiting-verdict
  t "D a start that failed while registering (marker, no report): abort recorded" eq "$(st C_registering)" abort-recorded
  t "D a FAIL verdict: closed, FAIL" eq "$(q runattr "$(sp "$O" "$TB")" "$(j runs B_p2fail)" data-state)" closed-fail
  t "D ... with its cause" has "$(q fact "$(sp "$O" "$TB")" "$(j runs B_p2fail)" verdict)" PLAN_GAP
  t "D a PASS verdict: closed, PASS" eq "$(q runattr "$(sp "$O" "$TB")" "$(j runs B_p1pass)" data-state)" closed-pass
fi

if sel E; then echo "E: unknown lineage"
  P="$(sp "$O" "$TB")"
  t "E the runs of a historical ticket sit on one session page, session unknown" eq "$(ls "$O/tasks/$TB/sessions" 2>&1)" unknown
  for k in B_p1fail B_p1pass B_p2fail; do
    t "E $k: session unknown" starts "$(q fact "$P" "$(j runs $k)" session)" unknown
    t "E $k: parent unknown" starts "$(q fact "$P" "$(j runs $k)" parent)" unknown
  done
  t "E a run shows its location, the checkout it ran in" eq "$(q fact "$P" "$(j runs B_p1fail)" location)" "$R"
  t "E the task page links no session other than the unknown one" eq "$(q hrefs "$O/tasks/$TB/index.html" | grep 'sessions/' | grep -vc '^sessions/unknown/')" 0
fi

if sel F; then echo "F: 3.0.x and 3.3.0 record shapes"
  TD=$(q taskattr "$O/index.html" "$(j keys D)" data-task)
  t "F a 3.0.x ticket (start states without ticket or revision_hash) is listed under its 3.0.x key" test -n "$TD" -a "$TD" != -
  t "F ... closed by its 3.0.x report entry" eq "$(q taskattr "$O/index.html" "$(j keys D)" data-state)" closed
  t "F ... its run renders" eq "$(q runattr "$(sp "$O" "$TD")" "$(j runs D_p1)" data-state)" closed-pass
  t "F ... a closing record with no executor cost field shows the cost as unknown" starts "$(q fact "$(sp "$O" "$TD")" "$(j runs D_p1)" executor_cost)" unknown
  t "F ... a start state with no revision shows the plan revision as unknown" starts "$(q fact "$(sp "$O" "$TD")" "$(j runs D_p1)" revision)" unknown
  t "F a 3.3.0 closing record with a null executor cost shows unknown" starts "$(q fact "$(sp "$O" "$TC")" "$(j runs C_awaiting)" executor_cost)" unknown
  t "F a 3.3.0 closing record with a cost shows it" has "$(q fact "$(sp "$O" "$TE")" "$(j runs E_p1)" executor_cost)" 0.0123
  t "F a 3.3.0 start state shows its plan revision" has "$(q fact "$(sp "$O" "$TE")" "$(j runs E_p1)" revision)" 5e5e5e5e5e5e5e5e
  t "F a 3.0.x start state joins the ticket its checkout id and plan make" eq "$(q runattr "$(sp "$O" "$TF")" "$(j runs F_p1)" data-state)" closed-pass
  t "F in a snapshot (no live checkout read) the same run is listed under its 3.0.x key" test "$(q taskattr "$SV/index.html" "$R::PLAN_F.md" data-task)" != -
  q30="Grouped under the Concord 3.0.x key"
  t "F a task grouped under its 3.0.x key says so on its page" grep -qF "$q30" "$O/tasks/$TD/index.html"
  t "F ... in a snapshot too" grep -qF "$q30" "$SV/tasks/$(q taskattr "$SV/index.html" "$R::PLAN_F.md" data-task)/index.html"
  t "F ... and a 3.0.x run that joined its ticket does not" eq "$(grep -cF "$q30" "$O/tasks/$TF/index.html")" 0
  t "F a closing record with NaN or Infinity usage (hand-edited) shows it as unknown" eq "$(q fact "$(sp "$O" "$TC")" "$(j runs C_nan)" executor_tokens | cut -c1-7)/$(q fact "$(sp "$O" "$TC")" "$(j runs C_nan)" executor_cost | cut -c1-7)" "unknown/unknown"
fi

if sel G; then echo "G: split evidence"
  view --records "$FX/snap-split" --out "$T/g-split" > /dev/null 2>&1; t "G a snapshot holding the parent plan renders" eq $? 0
  TP=$(j ids P); TPA=$(j ids Pa); TPB=$(j ids Pb)
  t "G the parent's split table is shown" eq "$(q attrs "$T/g-split/tasks/$TP/index.html" section split data-split)" table
  t "G ... naming each child" eq "$(q attrs "$T/g-split/tasks/$TP/index.html" li split-child data-child)" "P-a P-b"
  t "G a child plan with phases is no split" eq "$(q attrs "$T/g-split/tasks/$TPA/index.html" section split data-split)" none
  view --records "$FX/snap-nosplit" --out "$T/g-nosplit" > /dev/null 2>&1; t "G a snapshot without the parent plan renders" eq $? 0
  t "G the parent's split evidence is named as missing" eq "$(q attrs "$T/g-nosplit/tasks/$TP/index.html" section split data-split)" missing
  t "G no split child is invented anywhere" eq "$(cat "$T"/g-nosplit/index.html "$T"/g-nosplit/tasks/*/index.html | grep -c 'split-child')" 0
  t "G the parent page links to no child task" eq "$(q hrefs "$T/g-nosplit/tasks/$TP/index.html" | grep -cE "$TPA|$TPB")" 0
  view --records "$FX/snap-split" --at "$(at "$T0" 8000)" --out "$T/g-early" > /dev/null 2>&1
  t "G before any record of the parent (made by --estimate, no time), it is listed with its existence unknown" eq "$(q attrs "$T/g-early/index.html" li task data-task | tr ' ' '\n' | grep -c "^$TP\$")/$(q taskattr "$T/g-early/index.html" "$(j keys P)" data-state)" 1/unknown
fi

if sel H; then echo "H: cutoff, provable from a snapshot"
  view --records "$FX/snap-cut" --at "$(at "$T1" 500)" --out "$T/h" > /dev/null 2>&1; t "H the snapshot renders at its capture time" eq $? 0
  P="$(sp "$T/h" "$TE")"; RE=$(j runs E_p1)
  t "H the run closed before the snapshot shows closed, awaiting a verdict" eq "$(q runattr "$P" "$RE" data-state)" closed-awaiting-verdict
  t "H the executor usage in the snapshot is kept" eq "$(q fact "$P" "$RE" executor_tokens)" 4242
  # (H no frontier tokens are shown) the snapshot holds none to show; keepers: govern_view "I the frontier tokens of the later verdict are withheld" and, for a read of the live records instead, "H the run closed before the snapshot shows closed, awaiting a verdict"
  t "H without --at, a snapshot's cutoff moves back to its capture time and says so" eq "$(q attrs "$SV/index.html" p cutoff data-moved)" yes
  hz=$(q attrs "$SV/index.html" p cutoff data-horizon)
  t "H ... the cutoff is the capture time" eq "$(q attrs "$SV/index.html" p cutoff data-cutoff)/$hz" "$hz/$(q attrs "$T/h/index.html" p cutoff data-cutoff)$([ "$hz" = - ] && echo /none)"
  # A newer revision of ticket A, approved before the capture, whose plan read the copy does not hold.
  cp -R "$FX/snap-cut" "$T/h-rev"
  "$PY" -I -B - "$T/h-rev/drift.json" "$TA" "$T0" <<'PY'
import json, sys
path, ticket, t0 = sys.argv[1], sys.argv[2], float(sys.argv[3])
with open(path) as fh:
    drift = json.load(fh)
drift["tickets"][ticket]["revisions"].append({"n": 2, "hash": "9" * 16, "at": t0 + 15})
with open(path, "w") as fh:
    json.dump(drift, fh, indent=1)
PY
  view --records "$T/h-rev" --out "$T/h-rev-out" > /dev/null 2>&1
  t "H a newest revision without a plan read never borrows an older revision's text" eq "$(q fact "$T/h-rev-out/tasks/$TA/index.html" - revision)" -
  t "H ... and its missing plan read is named" grep -qF "revision 2 (9999999999999999)" "$T/h-rev-out/tasks/$TA/index.html"
  t "H ... and a snapshot never reads the live plan file instead (the checkout holds one)" starts "$(q fact "$T/h-rev-out/tasks/$TA/index.html" - mandate)" unknown
fi

if sel I; then echo "I: cutoff, ambiguous on final records"
  RE=$(j runs E_p1)
  view --repo "$R" --at "$(at "$T1" 500)" --out "$T/i" > /dev/null 2>&1; t "I final records render at a cutoff inside the close bounds" eq $? 0
  P="$(sp "$T/i" "$TE")"
  t "I the close status at the cutoff is unknown" eq "$(q runattr "$P" "$RE" data-state)" unknown
  t "I the later verdict is withheld" starts "$(q fact "$P" "$RE" verdict)" unknown
  t "I the frontier tokens of the later verdict are withheld" eq "$(q runtext "$P" "$RE" | grep -c 97531)" 0
  t "I executor usage written at an unplaced close is withheld" starts "$(q fact "$P" "$RE" executor_tokens)" unknown
  t "I the report written at an unplaced close is withheld" eq "$(q runtext "$P" "$RE" | grep -c 'PASS report')" 0
  view --repo "$R" --at "$(at "$T1" 50)" --out "$T/i2" > /dev/null 2>&1
  t "I before started + seconds the run is open" eq "$(q runattr "$(sp "$T/i2" "$TE")" "$RE" data-state)" open
  view --repo "$R" --at "$(at "$T1" -10)" --out "$T/i3" > /dev/null 2>&1
  t "I before it started the run is not shown (its task is)" eq "$(q runattr "$(sp "$T/i3" "$TE")" "$RE" data-run)$(test -f "$T/i3/tasks/$TE/index.html" && echo +)" -+
  view --repo "$R" --at "$(at "$T1" 2000)" --out "$T/i4" > /dev/null 2>&1
  t "I after the verdict the run is closed with its verdict" eq "$(q runattr "$(sp "$T/i4" "$TE")" "$RE" data-state)" closed-pass
  t "I ... and its frontier tokens" eq "$(q fact "$(sp "$T/i4" "$TE")" "$RE" frontier_tokens)" 97531
  t "I ... and its report" eq "$(q runtext "$(sp "$T/i4" "$TE")" "$RE" | grep -c 'PASS report')" 1
fi

if sel J; then echo "J: the inbox of open items"
  TD=$(q taskattr "$O/index.html" "$(j keys D)" data-task)
  t "J the open FAIL with no later retry is an item of its task (an earlier PASS of its phase resolves nothing)" eq "$(q taskitems "$O/index.html" "$TB")" "fail-$(j runs B_p2fail)"
  t "J the DRIFT BLOCK is an item of its task" eq "$(q taskitems "$O/index.html" "$TC")" drift-block
  t "J the 3.0.x FAIL is an item of its task" eq "$(q taskitems "$O/index.html" "$TD")" "fail-$(j runs D_p2)"
  t "J three open items in all; the FAIL a passing retry resolved is none" eq "$(q attrs "$O/index.html" li item data-item | wc -w | tr -d ' ')" 3
  t "J each item links into its task" q itemlinks "$O"
  t "J every task is listed with a page" eq "$(for x in $(q attrs "$O/index.html" li task data-task); do [ -f "$O/tasks/$x/index.html" ] || echo "$x"; done)$(q attrs "$O/index.html" li task data-task | wc -w | tr -d ' ')" 6
  t "J the unrecorded verifier rejections are named as a gap" has " $(q attrs "$O/index.html" li gap data-gap) " " verifier-rejections "
  view --repo "$R" --at "$(at "$T0" 1150)" --out "$T/j" > /dev/null 2>&1
  t "J at a cutoff before the retry, the first FAIL is open" eq "$(q taskitems "$T/j/index.html" "$TB")" "fail-$(j runs B_p1fail)"
  t "J ... and the DRIFT BLOCK, recorded later, is not shown" eq "$(q taskitems "$T/j/index.html" "$TC")" ""
  view --repo "$R" --at "$(at "$T0" 15)" --out "$T/j0" > /dev/null 2>&1
  t "J a task whose every record is later than the cutoff is listed, its existence unknown" eq "$(q taskattr "$T/j0/index.html" "$(j keys B)" data-state)" unknown
  t "J each inbox entry shows its task's last observation (here its newest drift check)" eq "$(q tasklast "$O/index.html" "$TB")" "$(isoat "$T0" 1550)"
  t "J ... at a cutoff, the newest observation placed by then (here a verdict)" eq "$(q tasklast "$T/j/index.html" "$TB")" "$(isoat "$T0" 1100)"
  t "J at the horizon, the task's test report on file is a fact of its task" eq "$(q fact "$O/tasks/$TB/index.html" - test_report)" "REPORT_B-${TB:0:8}.md"
  t "J ... and a test report on file but with no closure placed before the cutoff is unknown" starts "$(q fact "$T/j/tasks/$TB/index.html" - test_report)" "unknown at the cutoff"
fi

if sel K; then echo "K: record text as plain text"
  t "K pages hold no script, object, embed, iframe or img element, inline handler, style attribute; CSP on every page" q access "$O"
  t "K record text renders escaped" grep -rqF '&lt;script&gt;alert(1)&lt;/script&gt;' "$O"
  t "K the stylesheet is a file of the export" test -f "$O/assets/govern.css"
fi

if sel L; then echo "L: a source link on every fact"
  t "L every fact on every page links to an existing record file" q factsok "$O"
  P="$(sp "$O" "$TB")"; RB=$(j runs B_p2fail); miss=""
  for f in state session parent phase executor verdict executor_cost revision; do
    [ "$(q fact "$P" "$RB" $f)" = - ] && miss="$miss $f"
  done
  t "L a run shows its state, session, parent, phase, executor, verdict, cost and revision as facts" eq "$miss" ""
fi

if sel M; then echo "M: keyboard and phone width"
  CSS="$O/assets/govern.css"
  t "M every page has a language, viewport, skip link and main landmark" q access "$O"
  t "M focus is visible" grep -q ':focus-visible' "$CSS"
  t "M dark and light themes" grep -q 'prefers-color-scheme: *dark' "$CSS"
  t "M a narrow-screen layout" grep -qE '@media[^{]*max-width' "$CSS"
  t "M the phase graph follows After: and draws planned and observed apart" eq "$(q phases "$O/tasks/$TA/index.html")" "1::True:True 2:1:True:True"
fi

if sel N; then echo "N: deterministic export and its manifest"
  view --repo "$R" --at "$(at "$T0" 9000)" --out "$T/n1" > /dev/null 2>&1
  sleep 1   # a page that leaked the time of the view would now differ, even to the second
  view --repo "$R" --at "$(at "$T0" 9000)" --out "$T/n2" > /dev/null 2>&1
  t "N the same records and cutoff give identical pages" diff -r "$T/n1" "$T/n2"
  t "N the export carries its manifest" test -f "$T/n1/.govern-view"
  SB="$T/n1/tasks/$TB/sessions/unknown/index.html"     # B's runs start after the earlier cutoff below
  echo mine > "$T/n1/notes.txt" 2> /dev/null; pre=$(test -f "$SB" && echo had)
  view --repo "$R" --at "$(at "$T0" 15)" --out "$T/n1" > /dev/null 2>&1; t "N a second view into its own export: exit 0" eq $? 0
  t "N ... removes a page the earlier cutoff does not have" eq "$pre$(test -e "$SB" || echo -gone)" had-gone
  t "N ... keeps a file it did not write" eq "$(cat "$T/n1/notes.txt" 2>&1)" mine
  # a page and the manifest replaced by symlinks to files outside the export: the next view replaces the links and
  # writes nothing through them
  echo theirs > "$T/outside1.txt"; echo theirs > "$T/outside2.txt"
  ln -sf "$T/outside1.txt" "$T/n1/index.html"; ln -sf "$T/outside2.txt" "$T/n1/.govern-view"
  view --repo "$R" --at "$(at "$T0" 15)" --out "$T/n1" > /dev/null 2>&1
  t "N ... writes no page or manifest through a symlink planted in its folder" \
    eq "$(cat "$T/outside1.txt" "$T/outside2.txt" | tr '\n' ' ')$(test -L "$T/n1/index.html" || test -L "$T/n1/.govern-view" || test ! -f "$T/n1/index.html" || test ! -f "$T/n1/.govern-view" || echo replaced)" "theirs theirs replaced"
fi

echo "passed $pass, failed $fail"
[ "$fail" = 0 ]
