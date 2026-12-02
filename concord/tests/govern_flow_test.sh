#!/bin/bash
# govern.py flow view (governance plan, step A3): the Flow tab of each task in the static export, rendered from fixture
# records: ticket P with a parallel stage (phases 2, 3 and 4 after phase 1), two BLOCKED asks and a PR gate; ticket S
# with five attempts of one phase; governed ticket G whose BLOCKED question an amend answered. What every exported
# page must hold (CSP, no script, a source on every fact, keyboard, a deterministic export) is govern_view_test K-N's.
# The fixture also holds odd records that must stop nothing: a fenced example heading repeating phase 1 of S, a
# meta.json reviews and a decision's affected that are no list (V1 and V7 still hold).
#   V1 parallel phases stack between a fork and a join     V5 every node opens its drawer: status, why, scope
#   V2 each attempt's state; the newest 4 drawn             V6 the cutoff: later runs, reviews and PR records unseen
#   V3 the loop dots: ran, graded, verdict                  V7 decision records placed by their own time, per task
#   V4 asks and the inbox: needs you first
# Zero model tokens, offline, fake HOME. Run: bash concord/tests/govern_flow_test.sh   (exit 0 = every check passed)
set -u
SRC="$(cd "$(dirname "$0")/.." && pwd -P)"
T="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/govern-flow-test.XXXXXX")" && pwd -P)"
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/home" && bash "$SRC/tests/copy_concord.sh" "$T/concord" --only govern.py
XDEV="$(xcode-select -p 2>/dev/null)"; [ -n "$XDEV" ] && [ -x "$XDEV/usr/bin/git" ] && [ -x "$XDEV/usr/bin/python3" ] && export PATH="$XDEV/usr/bin:$PATH"
export HOME="$T/home"
PY="$(command -v python3)"

"$PY" -I -B - "$T/fx" <<'PY' || { echo "setup failed: fixtures"; exit 1; }
import hashlib, json, os, subprocess, sys
from datetime import datetime, timezone
root = sys.argv[1]; repo = os.path.join(root, "repo"); os.makedirs(repo)
T0, CID = 1793000000.0, "f1f2f3f4f5f6f7f8"
G = ["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false"]
for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "init"]):
    subprocess.run(G + args, cwd=repo, check=True, stdout=subprocess.DEVNULL)
def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write(text)
write(os.path.join(repo, ".git", "concord-id"), CID + "\n")
rec = os.path.join(repo, ".git", "concord")
SUFFIX = "(answer it in the phase's Decisions, record FAIL --cause BLOCKED: not an attempt; a second BLOCKED on this phase is a PLAN_GAP)"
def phase(n, files, after=""):
    return "## Phase %s - p%s\nExecutor: free-deepseek-flash\nRisk: medium\n%sFiles: %s\nAcceptance:\n- `true`\n\n" % (
        n, n, "After: %s\n" % after if after else "", files)
PLANS = {"P": phase(1, "a.py") + phase(2, "b.py", "1") + phase(3, "c.py", "1") + phase(4, "d.py", "1") + phase(5, "e.py", "2, 3, 4"),
         "S": phase(1, "a.py") + phase(2, "b.py", "1") + "```\n## Phase 1 - an example heading\n```\n",
         "G": "Governance: on\n\n" + phase(1, "a.py")}
ids, runs, tickets = {}, {}, {}
for n, text in PLANS.items():
    plan, rev = "PLAN_%s.md" % n, hashlib.sha256(n.encode()).hexdigest()[:16]
    ids[n] = hashlib.sha256(("%s::%s" % (CID, plan)).encode()).hexdigest()[:16]
    tickets[ids[n]] = {"key": "%s::%s" % (CID, plan), "plan": plan, "checkout": repo, "revisions": [{"n": 1, "hash": rev, "at": T0 + 10}],
                       "estimate": 45, "base": "0" * 40, "elapsed": 60.0, "last": T0 + 4000, "pre": {}, "level": "OK"}
    for path in (os.path.join(rec, "plan-reads", rev + ".md"), os.path.join(repo, plan)):
        write(path, "# Plan %s\nTier: M\n\n%s" % (n, text))
write(os.path.join(rec, "drift.json"), json.dumps({"tickets": tickets, "verdicts": {}}))
def run(key, n, ph, started, seconds=None, verdict=None, cause=None, verdict_at=None, report=None, aborted=None, extra=None, meta_extra=None):
    rid = "20261026-%06d-freedeepseekflash-p%s" % (started - T0, ph)
    runs[key] = rid
    s = {"run_id": rid, "repo": repo, "plan": "PLAN_%s.md" % n, "ticket": ids[n], "revision": 1, "revision_hash": tickets[ids[n]]["revisions"][0]["hash"],
         "phase": ph, "who": "executor", "executor": "opencode", "model": "m", "name": "free-deepseek-flash", "mode": "full", "started": started, **(extra or {})}
    write(os.path.join(rec, rid, "state.json"), json.dumps(s))
    if seconds is not None:
        m = dict(s, seconds=seconds, rc=0, verdict=verdict, cause=cause, **(meta_extra or {}))
        if verdict:
            m.update(verdict_at=verdict_at, verdict_note="")
        write(os.path.join(rec, rid, "meta.json"), json.dumps(m))
    if report is not None:
        write(os.path.join(rec, rid, "report.md"), report.replace("RID", rid))
    if aborted is not None:
        write(os.path.join(rec, rid, "aborted"), "%r\n" % aborted)
NOT_RUN = "NOT RUN RID: these acceptance commands already pass BEFORE the change: true.\n"
OK = "acceptance after run: 1 of 1 passed\n"
iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()
run("P1a", "P", 1, T0 + 100, 30, "PASS", None, T0 + 200, "report\n" + OK,
    meta_extra={"reviews": [{"reviewer": "reviewer-opus55", "verdict": "CLEAN", "at": iso(T0 + 390)}]})
# P2a: its FAIL verdict judged no acceptance results; a later --grade stored results for the close
run("P2a", "P", 2, T0 + 300, 30, "FAIL", "BLOCKED", T0 + 360, "report\nEXECUTOR BLOCKED: Which config file wins? %s\n" % SUFFIX,
    meta_extra={"acceptance": ["true"], "verdict_after_rc": [], "acceptance_after_rc": [0]})
run("P3a", "P", 3, T0 + 320, 30, "FAIL", "BLOCKED", T0 + 370, "report\nEXECUTOR BLOCKED: Use <b>x</b> or y? %s\n" % SUFFIX)
run("P2b", "P", 2, T0 + 400, 30, "PASS", None, T0 + 460, "report\n" + OK)
run("P3b", "P", 3, T0 + 500, report=NOT_RUN, aborted=T0 + 501)
run("P4a", "P", 4, T0 + 600)
runs["PR"] = PR = "pr9-5e5e5e5e-deepseekflash-1"
write(os.path.join(rec, PR, "meta.json"), json.dumps({"kind": "pr-review", "pr": 9, "run_id": PR, "runs": [runs["P1a"], runs["P2b"]], "reviews": []}))
run("S1a", "S", 1, T0 + 1000, report=NOT_RUN, aborted=T0 + 1001)
run("S1b", "S", 1, T0 + 1100, aborted=T0 + 1110)
run("S1c", "S", 1, T0 + 1200, 30, "FAIL", "EXECUTOR", T0 + 1250, "report\nACCEPTANCE AFTER RUN: 0 of 1 passed\n")
run("S1d", "S", 1, T0 + 1300, 30, "FAIL", "EXECUTOR", T0 + 1350,
    "report\n" + "a long diff summary line\n" * 400 + "ACCEPTANCE AFTER RUN: 1/2 pass\n",
    meta_extra={"acceptance": ["true", "test -s a.py"], "acceptance_after_rc": [0, 1]})
run("S1e", "S", 1, T0 + 1400, 30, "PASS", None, T0 + 1450, "report\n" + OK, meta_extra={"reviews": 1})
run("S2a", "S", 2, T0 + 1500, 30, report="report\n", meta_extra={"acceptance": ["true"], "acceptance_after_rc": []})
run("G1a", "G", 1, T0 + 3000, 30, "FAIL", "BLOCKED", T0 + 3060, "report\nEXECUTOR BLOCKED: Which port? %s\n" % SUFFIX,
    extra={"assignment": "a1", "instruction_rev": 0})
# Decision ids are global to the file (concord.py's next_id), seq is per task: another task's amend of its a1 is d1.
amend = lambda i, task, at, text: {"id": i, "seq": 1, "kind": "amend", "task": task, "assignment": "a1", "text": text, "key": i,
                                   "source": "owner-page", "expected_seq": 0, "at": at, "affected": ["a1"]}
write(os.path.join(rec, "governance", "decisions.jsonl"),
      json.dumps(amend("d1", "0123456789abcdef", T0 + 3100, "Another task.")) + "\n" + json.dumps(amend("d2", ids["G"], T0 + 3200, "Use port 8080.")) + "\n"
      + json.dumps(dict(amend("d3", ids["G"], T0 + 3300, "Hand-edited."), seq=2, assignment="a9", affected=5)) + "\n")
write(os.path.join(root, "ids.json"), json.dumps({"ids": ids, "runs": runs}))
PY
# three exports at once: now, and the cutoffs T0 + 380 s and T0 + 3150 s (T0 = 1793000000, the fixture's)
for x in "o:" "oc:--at $((1793000000 + 380))" "og:--at $((1793000000 + 3150))"; do
  # $opt is split into its two words on purpose
  opt=${x#*:}; "$PY" -B "$T/concord/govern.py" view --repo "$T/fx/repo" $opt --out "$T/${x%%:*}" > "$T/${x%%:*}.log" 2>&1 &
done
wait

"$PY" -I -B - "$T" <<'PY'
import html, json, os, re, sys
T = sys.argv[1]
IDS = json.load(open(os.path.join(T, "fx", "ids.json"))); TID, RUN = IDS["ids"], IDS["runs"]
passed = failed = 0
def check(name, cond, detail=""):
    global passed, failed
    passed, failed = (passed + 1, failed) if cond else (passed, failed + 1)
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or detail == "" else ": %s" % (detail,)))
def read(path):
    try:
        return open(path, encoding="utf-8").read()
    except OSError:
        return ""
attrs = lambda tag: {k: html.unescape(v) for k, v in re.findall(r'([\w-]+)="([^"]*)"', tag)}
text = lambda s: " ".join(html.unescape(re.sub(r"<[^>]+>", " ", s)).split())
num = lambda v: int(v) if (v or "").isdigit() else -1
class Page:   # a flow page: nodes <a class="node ..." data-node=NID ...>, edges <g class="edge ..." data-from data-to>, drawers
    def __init__(self, out, t):
        self.raw = read(os.path.join(T, out, "tasks", TID[t], "flow.html"))
        self.nodes = {a.get("data-node"): a for a in map(attrs, re.findall(r'<a class="node [^>]*>', self.raw))}
        self.edges = {(a.get("data-from"), a.get("data-to")): (a.get("data-kind"), text(body))
                      for tag, body in re.findall(r'(<g class="edge [^>]*>)(.*?)</g>', self.raw, re.S) for a in [attrs(tag)]}
        self.drawers = dict(re.findall(r'<aside class="drawer" id="d-([^"]+)"[^>]*>(.*?)</aside>', self.raw, re.S))
    def st(self, nid):
        return self.nodes.get(nid, {}).get("data-state")
    def at(self, nid, name):
        return self.nodes.get(nid, {}).get(name)
    def why(self, nid):
        m = re.search(r'<p class="why">(.*?)</p>', self.drawers.get(nid, ""), re.S)
        return text(m.group(1)) if m else ""
rn = lambda k: "run-" + RUN[k]
p, s, g, c, h = Page("o", "P"), Page("o", "S"), Page("o", "G"), Page("oc", "P"), Page("og", "G")
a2, a3, ga = "ask-" + RUN["P2a"], "ask-" + RUN["P3a"], "ask-" + RUN["G1a"]

cols = [p.at(rn(k), "data-col") for k in ("P2a", "P3a", "P4a")]
check("V1 parallel phases 2, 3 and 4 stack in one column (rows 0, 1, 2) between a fork and a join, each edged to both",
      len(set(cols)) == 1 and num(p.at("fork-2", "data-col")) < num(cols[0]) < num(p.at("join-2", "data-col"))
      and [p.at(rn(k), "data-row") for k in ("P2a", "P3a", "P4a")] == ["0", "1", "2"]
      and all((("fork-2", rn(k)) in p.edges) for k in ("P2a", "P3a", "P4a"))
      and all(((rn(k), "join-2") in p.edges) for k in ("P2b", "P3b", "P4a")), cols)
check("V1 a sequential plan draws no fork or join", s.nodes and not [n for n in s.nodes if n.startswith(("fork-", "join-"))])

exp = {"P1a": "pass", "P2a": "blocked", "P2b": "pass", "P3a": "blocked", "P3b": "fail", "P4a": "open",
       "S1b": "aborted", "S1c": "fail", "S1d": "fail", "S1e": "pass", "S2a": "awaiting"}
got = {k: (p if k[0] == "P" else s).st(rn(k)) for k in exp}
check("V2 each attempt's state: PASS, FAIL, refused before launch (fail), BLOCKED, started with no close (open), aborted, "
      "closed awaiting its verdict", got == exp, {k: v for k, v in got.items() if v != exp[k]})
check("V2 the newest 4 attempts of a phase are drawn; the oldest drawn says +1 earlier",
      rn("S1a") not in s.nodes and s.at(rn("S1b"), "data-earlier") == "1")
w5 = p.why("future-5")
check("V2 a phase with no run waits for the phases not done: 3 and 4 (2 passed)", p.st("future-5") == "future"
      and re.search(r"\b3\b", w5) and re.search(r"\b4\b", w5) and not re.search(r"\b2\b", w5), w5)

exp = {"P1a": "ok ok ok", "P2a": "ok none fail", "P4a": "run none none", "S1c": "ok fail fail", "S1d": "ok fail fail", "S2a": "ok none wait"}
got = {k: (p if k[0] == "P" else s).at(rn(k), "data-loop") for k in exp}
check("V3 loop dots ran, graded, verdict: a passed and a FAILED grading line in records without acceptance results, "
      "a record whose acceptance results passed 1 of 2 (graded fail by acceptance_tally, its grading line past the "
      "report excerpt), a FAIL whose verdict judged no results although a later grade stored some (none), an open run, "
      "a verdict awaited on a run whose acceptance did not run (no results: none)", got == exp, {k: v for k, v in got.items() if v != exp[k]})

check("V4 an ask is done once its phase ran again, and stays open after a retry refused before launch",
      p.st(a2) == "done" and RUN["P2b"] in p.why(a2) and p.st(a3) == "needs", (p.st(a2), p.why(a2), p.st(a3)))
check("V4 the question is the executor's text, without concord.py's advice, never markup",
      p.at(a3, "data-ask") == "Use <b>x</b> or y?" and "<b>x</b>" not in p.raw, p.at(a3, "data-ask"))
inbox = read(os.path.join(T, "o", "index.html"))
tasks = [(attrs(li), href) for li, href in re.findall(r'(<li class="task"[^>]*>)<a href="([^"]*)"', inbox)]
check("V4 the inbox lists the task that needs you first, counts its open asks, and links each task to its Flow tab",
      [a.get("data-task") for a, _ in tasks][:1] == [TID["P"]]
      and {a.get("data-task"): a.get("data-needs") for a, _ in tasks} == {TID["P"]: "1", TID["S"]: "0", TID["G"]: "0"}
      and all(href == "tasks/%s/flow.html" % a.get("data-task") for a, href in tasks), tasks)

bad = [n for pg in (p, s, g) for n in pg.nodes if pg.at(n, "href") != "#d-" + n or n not in pg.drawers]
check("V5 every node opens its own drawer", p.nodes and not bad, bad[:5])
d = s.drawers.get(rn("S1c"), "")
check("V5 an attempt's drawer: why, the plan's scope, the loop step by step, its run record, a way back to the map",
      "FAIL" in s.why(rn("S1c")) and 'class="scope"' in d and "a.py" in text(d) and 'data-step="graded"' in d
      and 'href="sessions/unknown/index.html#run-%s"' % RUN["S1c"] in d and 'href="#flow"' in d, s.why(rn("S1c")))
check("V5 an open ask's drawer says how to answer it: the phase's Decisions", "Decisions" in text(p.drawers.get(a3, "")))

check("V6 at a cutoff before the retry: the retry, the later review and the PR-gate record (no time of its own) are not "
      "shown; the ask is open", rn("P2b") not in c.nodes and c.st(a2) == "needs" and "review-" + RUN["P1a"] not in c.nodes
      and "pr-" + RUN["PR"] not in c.nodes and c.st("pr-none") == "future" and c.st(rn("P1a")) == "pass",
      sorted(n for n in c.nodes if n.startswith(("pr-", "review-"))))
check("V6 ... at the default cutoff the review passed and the PR gate awaits its verdict",
      p.st("review-" + RUN["P1a"]) == "pass" and p.st("pr-" + RUN["PR"]) == "awaiting")

dec = [n for n in g.nodes if g.at(n, "data-kind") == "decision"]
check("V7 the amend placed before the cutoff supersedes the run and answers its ask, both naming d2",
      g.st(rn("G1a")) == "superseded" and "d2" in g.why(rn("G1a")) and g.st(ga) == "done" and "d2" in g.why(ga),
      (g.st(rn("G1a")), g.st(ga), g.why(ga)))
e = g.edges.get((dec[0], "next-1"), ("", "")) if len(dec) == 1 else ("", "")
check("V7 one decision node, d2 (another task's d1 is not), citing decisions.jsonl, leading to the attempt it calls for (rev 1)",
      len(dec) == 1 and g.at(dec[0], "data-decision") == "d2" and "decisions.jsonl" in g.drawers.get(dec[0], "")
      and g.st("next-1") == "future" and e[0] == "decision" and "rev 1" in e[1], (dec, e))
check("V7 at a cutoff before the amend: blocked, the ask open, no decision drawn",
      h.st(rn("G1a")) == "blocked" and h.st(ga) == "needs" and not [n for n in h.nodes if h.at(n, "data-kind") == "decision"])
print("passed %d, failed %d" % (passed, failed))
sys.exit(0 if failed == 0 else 1)
PY
