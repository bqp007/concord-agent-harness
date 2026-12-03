#!/bin/bash
# govern.py flow view (governance plan, step A3): the Flow tab of each task in the static export, rendered from the
# dispatcher's records: ticket P with five attempts of phase 1, a parallel stage (phases 2, 3 and 4 after it), two BLOCKED
# asks and a PR gate; governed ticket G whose BLOCKED question an amend answered. What every exported page must hold (CSP, no
# script, a source on every fact, keyboard, a deterministic export) is govern_view_test K-N's. The fixture also holds odd
# records that must stop nothing: a fenced example heading repeating phase 1, a meta.json reviews and a decision's affected
# that are no list (V1 and V7 still hold).
#   V1 parallel phases stack between a fork and a join     V5 every node opens its drawer: status, why, scope
#   V2 each attempt's state; the newest ones drawn          V6 the cutoff: later runs, reviews and PR records unseen
#   V3 the loop dots: ran, graded, verdict                  V7 decision records placed by their own time, per task
#   V4 asks and the inbox: needs you first
# Zero model tokens, offline, fake HOME. Run: bash concord/tests/govern_flow_test.sh   (exit 0 = every check passed)
. "$(dirname "$0")/lib.sh"; fixture govern.py; . "$SRC/tests/lib_pr.sh"
PY="$(command -v python3)"; IDS="$T/ids"; WG="$T/wg"
cp -R "$T/concord" "$T/late"; printf 'acceptance_after = no\n' >> "$T/late/executors.conf"; LATE="python3 $T/late/concord.py"   # grades no close
origin ':'; git -C "$R" worktree add -q "$WG" -b wg || setup_failed "worktree"
phase(){ printf '## Phase %s - p%s\nExecutor: free-deepseek-flash\nRisk: medium\n%sFiles: %s\nAcceptance:\n- `test -s %s`\n%s\n\n' \
  "$1" "$1" "${3:+After: $3
}" "$2" "$2" "${4:-}"; }                                                                        # N FILE [AFTER [ACCEPTANCE]]
# Ticket N has its checkout D; its commands write to T, which each subshell has to itself. The id of a run goes into KEY and $IDS.
ticket(){ D=$1 N=$2; mkdir -p "$D/.claude"; printf '# Plan %s\nTier: M\n\n%s\n' "$N" "$3" > "$D/.claude/PLAN_$N.md"; approve ".claude/PLAN_$N.md" "$D"; }
dp(){ $DP "$@" --plan ".claude/PLAN_$N.md" --repo "$D" > "$T/out.txt" 2>&1; }
must(){ dp "$@" || setup_failed "$*" "$T/out.txt"; }
id(){ [ -n "$2" ] || setup_failed "run $1" "$T/out.txt"; echo "$1=$2" >> "$IDS"; eval "$1=$2"; }
run(){ FAKE_ACTIONS=$3 dp "$2" --via qwen --model fake/m; id "$1" "$(rid)"; }                                             # KEY PHASE ACTIONS
asking(){ echo "echo 'STATUS: BLOCKED'; echo 'QUESTIONS: $1'"; }                                  # the ACTIONS of an executor that asks

( T="$T/g"; mkdir "$T"; ticket "$WG" G "Governance: on

$(phase 1 a.py; phase 2 b.py 1)"; run G1a 1 "$(asking 'Which port?')"; must --verdict "$G1a" FAIL --cause BLOCKED ) & PG=$!
ticket "$R" P "$(phase 1 a.py '' '- `grep -q 2 a.py`'; phase 2 b.py 1; phase 3 c.py 1; phase 4 d.py 1; phase 5 e.py '2, 3, 4'
  printf '```\n## Phase 1 - an example heading\n```')"
run P1f 1 'echo 1 > a.py'; must --verdict "$P1f" FAIL --cause EXECUTOR; rm "$R/a.py"                  # passed 1 of 2
run P1a 1 'echo 2 > a.py'; must --verdict "$P1a" PASS
DP=$LATE; run P2a 2 "$(asking 'Which config file wins?')"; cp -R "$RUNS/$P2a" "$T/awaiting"           # closed without results
must --verdict "$P2a" FAIL --cause BLOCKED; must --grade "$P2a"; NOW=$SECONDS                         # its verdict judged none
echo x > "$R/c.py"; dp 3 --via qwen --model fake/m; rm "$R/c.py"; NR=$(after "NOT RUN"); id P3b "${NR%:}"
dp --begin 4 --label planner; id P4a "$(bid)"
while [ $SECONDS = $NOW ]; do sleep 0.1; done                                                         # a review's time has whole seconds
record "$P1a" reviewer-opus55 "$T/clean.txt" "$R" > "$T/out.txt" 2>&1 || setup_failed "review" "$T/out.txt"
newpr 9 ':'; flash 9 fake/m; id PR "$(prid)"                                                          # PR 9 holds the work of P1a
wait $PG || exit 1

# One program commits the amend, makes the other attempts, exports at three cutoffs and checks. Those attempts are copies of
# the runs above at another phase and time, as a run each would only cost time; what no command makes on purpose is the rest:
# records of an older version, and fields edited by hand.
"$PY" -I -B - "$T" "$R" "$RUNS" <<'PY'
import html, json, os, re, shutil, subprocess, sys, time
T, repo, rec = sys.argv[1:]
sys.path.insert(0, T + "/concord")
from concordlib.decisions import commit_decision
RUN = dict(line.split("=") for line in open(T + "/ids").read().split())
amend = {"kind": "amend", "assignment": "a1", "text": "Use port 8080.", "expected_seq": 0, "key": "k", "source": "owner-page"}
assert commit_decision(T + "/wg", ".claude/PLAN_G.md", amend)["status"] == "committed"
def read(*path):
    try:
        return open(os.path.join(rec, *path), encoding="utf-8").read()
    except OSError:
        return ""
def load(*path):
    return json.loads(read(*path))
def save(value, *path):
    with open(os.path.join(rec, *path), "w") as fh:
        fh.write(value if isinstance(value, str) else json.dumps(value))
def attempt(key, source, phase, started, *drop):     # run SOURCE again as KEY: an attempt of PHASE started then, without the fields DROP...
    source = os.path.join(rec, RUN.get(source, source))
    first = load(source, "state.json")
    RUN[key] = rid = "%s-%s-p%s-%d" % (time.strftime("%Y%m%d-%H%M%S", time.localtime(started)), first["name"], phase, len(RUN))
    shutil.copytree(source, os.path.join(rec, rid))
    for name in ("state.json", "meta.json"):
        if os.path.exists(os.path.join(rec, rid, name)):
            d = {k: v for k, v in load(rid, name).items() if not k.startswith(drop)}
            moved = {k: d[k] + started - first["started"] for k in ("started", "verdict_at") if d.get(k)}
            save({**d, "run_id": rid, "phase": type(d["phase"])(phase), **moved}, rid, name)
def report(key, change):
    save(change(read(RUN[key], "report.md")), RUN[key], "report.md")
at = {k: load(RUN[k], "state.json")["started"] for k in RUN if k != "PR"}
attempt("P1n", "P3b", 1, at["P1f"] - 3)                                # refused before launch
attempt("P1x", "P4a", 1, at["P1f"] - 2)                                # aborted: the open run with the marker of the refused one
shutil.copy(os.path.join(rec, RUN["P3b"], "aborted"), os.path.join(rec, RUN["P1x"]))
attempt("P3a", "P2a", 3, at["P2a"])                                    # BLOCKED, asking with markup
report("P3a", lambda t: t.replace("Which config file wins?", "Use <b>x</b> or y?"))
attempt("P4z", os.path.join(T, "awaiting"), 4, at["P2a"])              # closed without a question, awaiting its verdict
report("P4z", lambda t: re.sub("EXECUTOR BLOCKED:.*\n", "", t))
OLDER = ("acceptance_after", "verdict_after", "review_gaps")    # an older version kept only the report's line (P1o: none passed), no coverage
attempt("P1o", "P1f", 1, at["P1f"] - 1, *OLDER)
report("P1o", lambda t: t.replace("\nacceptance after run: 1/2", "\nACCEPTANCE AFTER RUN: 0/2"))
attempt("P2b", "P1a", 2, time.time() - load(RUN["P1a"], "meta.json")["verdict_at"] + at["P1a"], *OLDER)      # its PASS was given just now
os.remove(os.path.join(rec, RUN["P2b"], "phase.md"))                   # an older version kept no phase text either
for k in ("P1f", "P1a"):                                               # their acceptance lines lie past the excerpt the view keeps
    report(k, lambda t: "a long diff summary line\n" * 400 + t)
closed = {k: v for k, v in load(RUN["P1f"], "meta.json").items() if not k.startswith("verdict_after")}      # only the close's results
save({**closed, "reviews": 1}, RUN["P1f"], "meta.json")                # edited by hand
# Another task's decision, also its d1, and a hand-edited one of this task.
d1 = load("governance", "decisions.jsonl")
asked, port = (load(RUN[k], "meta.json")["verdict_at"] for k in ("P3a", "G1a"))
save("".join(json.dumps(d) + "\n" for d in (dict(d1, task="0123456789abcdef", text="Another task.", at=port + 0.001), d1, dict(
    d1, id="d2", seq=2, assignment="a9", text="Hand-edited.", affected=5))), "governance", "decisions.jsonl")
drift = load("drift.json")
TID = {e["plan"][-4:-3]: t for t, e in drift["tickets"].items()}
drift["tickets"][TID["G"]]["last"] = time.time()                       # G has the newest observation, P the open ask
save(drift, "drift.json")
# The exports: now; both asks of P open with no retry yet; the question of G open with no amend yet.
for export in [subprocess.Popen([sys.executable, "-B", T + "/concord/govern.py", "view", "--repo", repo, "--out", os.path.join(T, out)]
                                + (["--at", repr(cutoff)] if cutoff else []), stdout=subprocess.DEVNULL)
               for out, cutoff in (("o", 0), ("oc", asked + 0.001), ("og", (port + d1["at"]) / 2))]:
    export.wait()

passed = failed = 0
def check(name, cond, detail=""):
    global passed, failed
    passed, failed = (passed + 1, failed) if cond else (passed, failed + 1)
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or detail == "" else ": %s" % (detail,)))
attrs = lambda tag: {k: html.unescape(v) for k, v in re.findall(r'([\w-]+)="([^"]*)"', tag)}
text = lambda s: " ".join(html.unescape(re.sub(r"<[^>]+>", " ", s)).split())
num = lambda v: int(v) if (v or "").isdigit() else -1
class Page:   # a flow page: nodes <a class="node ..." data-node=NID ...>, edges <g class="edge ..." data-from data-to>, drawers
    def __init__(self, out, t):
        self.raw = read(T, out, "tasks", TID[t], "flow.html")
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
p, g, c, h = Page("o", "P"), Page("o", "G"), Page("oc", "P"), Page("og", "G")
a2, a3, ga = "ask-" + RUN["P2a"], "ask-" + RUN["P3a"], "ask-" + RUN["G1a"]

cols = [p.at(rn(k), "data-col") for k in ("P2a", "P3a", "P4z")]
check("V1 parallel phases 2, 3 and 4 stack in one column (rows 0, 1, 2) between a fork and a join, each edged to both",
      len(set(cols)) == 1 and num(p.at("fork-2", "data-col")) < num(cols[0]) < num(p.at("join-2", "data-col"))
      and [p.at(rn(k), "data-row") for k in ("P2a", "P3a", "P4z")] == ["0", "1", "2"]
      and all((("fork-2", rn(k)) in p.edges) for k in ("P2a", "P3a", "P4z"))
      and all(((rn(k), "join-2") in p.edges) for k in ("P2b", "P3b", "P4a")), cols)
check("V1 a sequential plan draws no fork or join", g.nodes and not [n for n in g.nodes if n.startswith(("fork-", "join-"))])

exp = {"P1x": "aborted", "P1o": "fail", "P1f": "fail", "P1a": "pass", "P2a": "blocked", "P2b": "pass", "P3a": "blocked",
       "P3b": "fail", "P4z": "awaiting", "P4a": "open"}
attempts = ["P1n", "P1x", "P1o", "P1f", "P1a"]
drawn = [k for k in attempts if rn(k) in p.nodes]
got = {k: p.st(rn(k)) for k in exp if k in drawn or k not in attempts}
check("V2 each attempt's state: PASS, FAIL, refused before launch (fail), BLOCKED, started with no close (open), aborted, "
      "closed awaiting its verdict", got == {k: exp[k] for k in got}, {k: v for k, v in got.items() if v != exp[k]})
check("V2 the newest attempts of a phase are drawn; the oldest drawn counts the earlier ones", drawn
      and drawn == attempts[-len(drawn):] and num(p.at(rn(drawn[0]), "data-earlier") or "0") == len(attempts) - len(drawn), drawn)
w5 = p.why("future-5")
check("V2 a phase with no run waits for the phases not done: 3 and 4 (2 passed)", p.st("future-5") == "future"
      and re.search(r"\b3\b", w5) and re.search(r"\b4\b", w5) and not re.search(r"\b2\b", w5), w5)

exp = {"P1o": "ok fail fail", "P1f": "ok fail fail", "P1a": "ok ok ok", "P2b": "ok ok ok", "P2a": "ok none fail",
       "P4z": "ok none wait", "P4a": "run none none"}
got = {k: p.at(rn(k), "data-loop") for k in exp if k in drawn or k not in attempts}
check("V3 loop dots ran, graded, verdict: a passed and a FAILED grading line in records without acceptance results, "
      "the results that a verdict judged (2 of 2) and those that only the closing record holds (1 of 2), each with its "
      "grading line past the report excerpt, a FAIL whose verdict judged no results although a later grade stored some "
      "(none), an open run, a verdict awaited on a run whose acceptance did not run (no results: none)",
      got == {k: exp[k] for k in got}, {k: v for k, v in got.items() if v != exp[k]})

check("V4 an ask is done once its phase ran again, and stays open after a retry refused before launch",
      p.st(a2) == "done" and RUN["P2b"] in p.why(a2) and p.st(a3) == "needs", (p.st(a2), p.why(a2), p.st(a3)))
check("V4 the question is the executor's text, without concord.py's advice, never markup",
      p.at(a3, "data-ask") == "Use <b>x</b> or y?" and "<b>x</b>" not in p.raw, p.at(a3, "data-ask"))
inbox = read(T, "o", "index.html")
tasks = [(attrs(li), href) for li, href in re.findall(r'(<li class="task"[^>]*>)<a href="([^"]*)"', inbox)]
check("V4 the inbox lists the task that needs you first, counts its open asks, and links each task to its Flow tab",
      [a.get("data-task") for a, _ in tasks][:1] == [TID["P"]]
      and {a.get("data-task"): a.get("data-needs") for a, _ in tasks} == {TID["P"]: "1", TID["G"]: "0"}
      and all(href == "tasks/%s/flow.html" % a.get("data-task") for a, href in tasks), tasks)

bad = [n for pg in (p, g) for n in pg.nodes if pg.at(n, "href") != "#d-" + n or n not in pg.drawers]
check("V5 every node opens its own drawer", p.nodes and not bad, bad[:5])
d = p.drawers.get(rn("P1f"), "")
check("V5 an attempt's drawer: why, the plan's scope, the loop step by step, its run record, a way back to the map",
      "FAIL" in p.why(rn("P1f")) and 'class="scope"' in d and "a.py" in text(d) and 'data-step="graded"' in d
      and 'href="sessions/unknown/index.html#run-%s"' % RUN["P1f"] in d and 'href="#flow"' in d, p.why(rn("P1f")))
check("V5 an open ask's drawer says how to answer it: the phase's Decisions", "Decisions" in text(p.drawers.get(a3, "")))

check("V6 at a cutoff before the retry: the retry, the later review and the PR-gate record (no time of its own) are not "
      "shown; the ask is open", rn("P2b") not in c.nodes and c.st(a2) == "needs" and "review-" + RUN["P1a"] not in c.nodes
      and "pr-" + RUN["PR"] not in c.nodes and c.st("pr-none") == "future" and c.st(rn("P1a")) == "pass",
      sorted(n for n in c.nodes if n.startswith(("pr-", "review-"))))
check("V6 ... at the default cutoff the reviews passed, by the stored coverage and, in a record without one, by the "
      "review's verdict; the PR gate awaits its verdict",
      [p.st("review-" + RUN[k]) for k in ("P1a", "P2b")] == ["pass"] * 2 and p.st("pr-" + RUN["PR"]) == "awaiting")

dec = [n for n in g.nodes if g.at(n, "data-kind") == "decision"]
check("V7 the amend placed before the cutoff supersedes the run and answers its ask, both naming d1",
      g.st(rn("G1a")) == "superseded" and "d1" in g.why(rn("G1a")) and g.st(ga) == "done" and "d1" in g.why(ga),
      (g.st(rn("G1a")), g.st(ga), g.why(ga)))
e = g.edges.get((dec[0], "next-1"), ("", "")) if len(dec) == 1 else ("", "")
check("V7 one decision node, d1 (another task's d1 is not), citing decisions.jsonl, leading to the attempt it calls for (rev 1)",
      len(dec) == 1 and g.at(dec[0], "data-decision") == "d1" and "decisions.jsonl" in g.drawers.get(dec[0], "")
      and g.st("next-1") == "future" and e[0] == "decision" and "rev 1" in e[1], (dec, e))
check("V7 at a cutoff before the amend: blocked, the ask open, no decision drawn",
      h.st(rn("G1a")) == "blocked" and h.st(ga) == "needs" and not [n for n in h.nodes if h.at(n, "data-kind") == "decision"])
print("passed %d, failed %d" % (passed, failed))
sys.exit(0 if failed == 0 else 1)
PY
