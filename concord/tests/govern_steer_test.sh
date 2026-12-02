#!/bin/bash
# Task governance, step B (the steering proof), backend. A ticket opts in with a `Governance: on` line. Assignments are
# recorded at delegation, one per phase, the parent declared with --parent. Decisions commit once, in one sequence per
# task, under the decision lock; each assignment's instruction revision, effective instruction and active holds are
# derived from them. The start, credit, apply and close fences refuse a superseded run or a held assignment with exit
# 12 and name the decision, also when it commits between a fence's first check and the operation's effect; stale work
# can still --end and --abort. Instruction states come only from their own evidence.
#   A  opt-in, assignments at delegation, the worker's input, the launch record, process identity
#   B  commit once (duplicate, stale, malformed, restart, torn write), revisions and holds per assignment, advisory
#      refusals, relayed words, the report under a hold
#   C  steer one branch with forks: stale work finishes but earns no credit and joins nothing; the replacement, the
#      sibling, the report over an old PASS
#   F  a decision in the gap of each fence: dispatch, --verdict PASS, wt.py join, wt.py join --ungraded
#   S  honest instruction states: dry run, --begin runs, adapter acknowledgement, refusals before launch
#   J  a stale fork stays refused: a later run refused before launch, or one that changed nothing, unlocks no join
#   R  once on, a ticket stays governed: the plan put back to an earlier approved text turns no fence off
#   D  relayed words at a drift block are recorded as a refusal and lift nothing
#   P  the view reads an approved plan's phases as the dispatcher does: a phase heading inside a fence is no phase, a
#      multi-line After waits for each phase it names, a multi-line Files shows every item
#   V  the view's phase states and try numbers are the dispatcher's, on real runs: a refusal before launch (NOT RUN,
#      no try), a FAIL, a planner session PASS whose retry stays open (OPEN, try 2)
#   W  the decision control in govern.py's live view: the assignment tree, the control page, the impact preview, the
#      write route (gate, commit once, restart, two commits at once), the decision page's states, a refused release;
#      the live flow page (a superseded run, the decision, an executor's BLOCKED question with its answer form, a lens).
#      W needs local port binding; where it is refused (a sandbox), W prints SKIP.
# The executor is a deterministic test double (a fake qwen, and a fake pi for the adapter that supplies an
# acknowledgement): it records the input it received and writes "blue" under the amended instruction, "red" otherwise.
# Each section builds its own ticket, so any set of sections runs alone; run_all.sh starts the suite in parts this way.
# Zero model tokens, offline, fake HOME. Run: bash concord/tests/govern_steer_test.sh [A|B|C|F|S|J|R|D|P|V|W]...
# (no letter = every section; letters may be one word or separate words; exit 0 = every selected check passed).
# --sections prints the section letters and exits; an unknown letter exits 2.
set -u
SECTIONS="A B C F S J R D P V W"
[ "${1:-}" = --sections ] && { echo "$SECTIONS"; exit 0; }
SEL="${*:-$SECTIONS}"
for s in $(printf '%s' "$SEL" | tr -d ' ' | sed 's/./& /g'); do
  case " $SECTIONS " in *" $s "*) ;; *) echo "govern_steer_test.sh: unknown section '$s' (sections: $SECTIONS)" >&2; exit 2;; esac
done
SRC="$(cd "$(dirname "$0")/.." && pwd -P)"
T="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/govern-steer-test.XXXXXX")" && pwd -P)"; export T
cleanup(){ for f in "$T"/w.*.pid; do [ -f "$f" ] && kill -9 "$(cat "$f")" 2> /dev/null; done
  for p in $(jobs -p); do kill -9 "$p" 2> /dev/null; done; chmod -R u+rwx "$T" 2> /dev/null; rm -rf "$T"; }
trap cleanup EXIT
mkdir -p "$T/bin" "$T/concord" "$T/home/.claude" "$T/pz"
bash "$SRC/tests/copy_concord.sh" "$T/concord" govern.py
rm -f "$T/concord/runs.jsonl"   # an installed copy holds an index
# The test double. With FAKE_FILE set it is the executor: it records its input in $T/received.<FAKE_TAG>, writes "blue"
# to FAKE_FILE when that input carries the amended instruction ("use blue") and "red" otherwise, marks
# $T/started.<FAKE_TAG>, echoes the decision ids of its GOVERNANCE line as the worker's claim, ends with
# "STATUS: BLOCKED" and "QUESTIONS: <FAKE_BLOCKED>" when FAKE_BLOCKED is set, then sleeps FAKE_SLEEP seconds. Before
# that sleep, with FAKE_LAUNCH (a runs root) set, it stays alive, at most 30 s, until a launch.json there names its
# pid: the dispatcher reads the executor's process identity before it writes that file. Without FAKE_FILE it is a
# reviewer that answers CLEAN.
WORKER='if [ -n "${FAKE_FILE:-}" ]; then
  tag=${FAKE_TAG:-x}; echo $$ > "$T/w.$tag.pid"
  printf "%s\n" "$@" > "$T/received.$tag"
  case "$*" in *"use blue"*) c=blue;; *) c=red;; esac
  printf "%s\n" "$c" > "$FAKE_FILE"
  : > "$T/started.$tag"
  printf "%s\n" "$@" | sed -n "s/^GOVERNANCE: .*decisions=\([^ ]*\).*/DECISIONS: \1/p" | head -1
  [ -z "${FAKE_BLOCKED:-}" ] || printf "STATUS: BLOCKED\nQUESTIONS: %s\n" "$FAKE_BLOCKED"
  k=0; while [ -n "${FAKE_LAUNCH:-}" ] && ! grep -qs "\"executor_pid\": $$," "$FAKE_LAUNCH"/*/launch.json && [ $k -lt 600 ]; do
    sleep 0.05; k=$((k+1)); done
  sleep "${FAKE_SLEEP:-0}"
  exit 0
fi
cat "$T/clean.txt"'
printf '#!/bin/sh\n%s\n' "$WORKER" > "$T/bin/qwen"
# pi: the session folder the adapter links into the run, then the same worker
printf '#!/bin/sh\nd=""; prev=""; for a in "$@"; do [ "$prev" = "--session-dir" ] && d="$a"; prev="$a"; done\n[ -z "$d" ] || mkdir -p "$d"\n%s\n' \
  "$WORKER" > "$T/bin/pi"
chmod +x "$T/bin/qwen" "$T/bin/pi"
mkdir -p "$T/home/.config/concord-keys" "$T/home/.pi/agent"; printf 'test-key\n' > "$T/home/.config/concord-keys/opencode.key"
for f in models.json models-store.json settings.json; do printf '{}\n' > "$T/home/.pi/agent/$f"; done
XDEV="$(xcode-select -p 2>/dev/null)"; [ -n "$XDEV" ] && [ -x "$XDEV/usr/bin/git" ] && [ -x "$XDEV/usr/bin/python3" ] && export PATH="$XDEV/usr/bin:$PATH"
export PATH="$T/bin:$PATH" HOME="$T/home"
for v in $(env | sed -n 's/^\(CMUX[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$v"; done   # the channel reason must not see a real cmux
PY="$(command -v python3)"
DP="$PY $T/concord/concord.py"
WT="$PY $T/concord/wt.py"
. "$(dirname "$0")/lib.sh"
pass=0; fail=0
ok(){ pass=$((pass+1)); echo "  ok   $1"; }
bad(){ fail=$((fail+1)); echo "  FAIL $1"; }
sel(){ case "$SEL" in *$1*) return 0;; esac; return 1; }
has(){ grep -F -- "$1" "$T/out.txt" > /dev/null; }
rid(){ sed -n 's/^DELEGATE RESULT \([^ ]*\).*/\1/p' "${1:-$T/out.txt}" | head -1; }
bid(){ sed -n 's/^BEGIN \([^ ]*\).*/\1/p' "${1:-$T/out.txt}" | head -1; }
nrid(){ sed -n 's/^NOT RUN \([^ :]*\).*/\1/p' "${1:-$T/out.txt}" | head -1; }
srid(){ sed -n 's/^delegate: started \([^:]*\):.*/\1/p' "${1:-$T/out.txt}" | head -1; }
conf(){ cp -p "$SRC/executors.conf" "$T/concord/executors.conf"; fake_env; for l in "$@"; do printf '%s\n' "$l" >> "$T/concord/executors.conf"; done; }
printf 'REVIEW-JSON\n{"findings": [], "clauses": [], "tests": [], "verdict": "CLEAN"}\nEND-REVIEW-JSON\n' > "$T/clean.txt"
conf
# js FILE EXPR: EXPR of the JSON in FILE (bound to m); jl FILE EXPR: the same for a JSON-lines file (m: the list of
# its readable lines)
js(){ python3 -I -c 'import json,sys; m=json.load(open(sys.argv[1])); print(eval(sys.argv[2], {"m": m}))' "$1" "$2" 2>&1; }
jl(){ python3 -I -c 'import json,sys
m = []
for line in open(sys.argv[1]):
    try: m.append(json.loads(line))
    except ValueError: pass
print(eval(sys.argv[2], {"m": m}))' "$1" "$2" 2>&1; }
# gpy REPO CODE [ARGS...]: CODE with d (the dispatcher under test), repo, plan (PLAN_G.md), root, task and args bound
gpy(){ local repo=$1 code=$2; shift 2; python3 -I -B - "$T/concord/concord.py" "$repo" "$code" "$@" <<'PY'
import importlib.util, json, sys
from pathlib import Path
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("d", sys.argv[1]); d = importlib.util.module_from_spec(spec); spec.loader.exec_module(d)
repo, plan, args = Path(sys.argv[2]), "PLAN_G.md", sys.argv[4:]
root, task = d.runs_root(repo), d.ticket_id(repo, plan)[0]
exec(sys.argv[3])
PY
}
# decide REPO JSON: commit_decision (the call the page's write route makes) on PLAN_G.md of REPO; the result in
# $T/dec.json, its status printed. dec EXPR reads that result.
decide(){ rm -f "$T/dec.json"; gpy "$1" 'r = d.commit_decision(repo, plan, json.loads(args[0])); open(args[1], "w").write(json.dumps(r)); print(r.get("status"))' \
  "$2" "$T/dec.json" 2>&1 | tail -1; }
dec(){ js "$T/dec.json" "$1"; }
# rq KIND ASSIGNMENT TEXT SEQ KEY [JSON FIELDS]: a decision request from the owner's page
rq(){ printf '{"kind": "%s", "assignment": "%s", "text": "%s", "expected_seq": %s, "key": "%s", "source": "owner-page"%s}' \
  "$1" "$2" "$3" "$4" "$5" "${6:+, $6}"; }
# der REPO: derive() of the ticket into $T/der.json; dv EXPR reads it
der(){ rm -f "$T/der.json"; gpy "$1" 'open(args[0], "w").write(json.dumps(d.derive(root, task)))' "$T/der.json" > "$T/der.err" 2>&1; }
dv(){ js "$T/der.json" "$1"; }
# sts REPO DECISION [FILE]: instruction_states of DECISION into FILE (default $T/sts.json)
sts(){ local f=${3:-$T/sts.json}; rm -f "$f"
  gpy "$1" 'open(args[1], "w").write(json.dumps(d.instruction_states(root, task, args[0])))' "$2" "$f" > "$T/sts.err" 2>&1; }
# srow [-f FILE] ASSIGNMENT STATE RUN: a row of STATE for RUN ("-": no run) is shown for ASSIGNMENT
srow(){ local f="$T/sts.json"; [ "$1" = -f ] && { f=$2; shift 2; }; python3 -I -c 'import json,sys
m = json.load(open(sys.argv[1])).get(sys.argv[2]) or []
run = None if sys.argv[4] == "-" else sys.argv[4]
sys.exit(0 if any(r.get("state") == sys.argv[3] and r.get("run") == run for r in m) else 1)' "$f" "$1" "$2" "$3" 2> /dev/null; }
# rows ASSIGNMENT RUN: the states shown for RUN, joined by " | "; sev ASSIGNMENT STATE RUN: that row's evidence
rows(){ python3 -I -c 'import json,sys
m = json.load(open(sys.argv[1])).get(sys.argv[2]) or []
print(" | ".join(str(r.get("state")) for r in m if r.get("run") == sys.argv[3]))' "$T/sts.json" "$1" "$2" 2>&1; }
sev(){ python3 -I -c 'import json,sys
m = json.load(open(sys.argv[1])).get(sys.argv[2]) or []
print(" ".join(str(r.get("evidence")) for r in m if r.get("state") == sys.argv[3] and r.get("run") == sys.argv[4]))' "$T/sts.json" "$1" "$2" "$3" 2>&1; }
# idok FILE EXPR: the process identity at EXPR has its pid and this platform's fields, none of them null
idok(){ python3 -I -c 'import json,sys,platform
m = json.load(open(sys.argv[1])); i = eval(sys.argv[2], {"m": m})
keys = ["pid", "unique_id", "start_us"] if platform.system() == "Darwin" else ["pid", "boot_id", "pid_ns", "start_ticks"]
sys.exit(0 if isinstance(i, dict) and all(i.get(k) is not None for k in keys) else 1)' "$1" "$2" 2> /dev/null; }
# readyfor PID FILE: up to 120 s for FILE to appear while process PID lives (a loaded runner starts a run slowly)
readyfor(){ local k=0; while [ ! -e "$2" ] && kill -0 "$1" 2> /dev/null && [ $k -lt 600 ]; do sleep 0.2; k=$((k+1)); done; [ -e "$2" ]; }
plan_g(){ cat > "$1/PLAN_G.md" <<'EOF'
# Plan G
Governance: on

## Phase 1 - root
Executor: deepseek-flash
Risk: low
Files: root.txt
Acceptance:
- `test -s root.txt`

## Phase 2 - first child
Executor: deepseek-flash
Risk: low
Files: c1.txt
Acceptance:
- `test -s c1.txt`

## Phase 3 - second child
Executor: deepseek-flash
Risk: low
Files: c2.txt
Acceptance:
- `test -s c2.txt`

## Phase 4 - grandchild
Executor: deepseek-flash
Risk: low
Files: g1.txt
Acceptance:
- `test -s g1.txt`
EOF
}
M="$T/main"; mkdir -p "$M"
( cd "$M" && git init -q -b main && git config user.email t@t && git config user.name t && printf 'readme\n' > README.md \
  && printf '.claude/\n' > .gitignore && git add -A && git commit -qm init ) || { echo "setup failed: main repository"; exit 1; }
RUNS="$M/.git/concord"
DECF="$RUNS/governance/decisions.jsonl"; ASGF="$RUNS/governance/assignments.jsonl"
# ticket NAME: a ticket worktree of the main repository at $M/.claude/worktrees/NAME holding PLAN_G.md, approved
ticket(){ $WT new "$1" --repo "$M" --no-fetch --base main > "$T/wt.$1.txt" 2>&1 || { echo "setup failed: wt.py new $1"; cat "$T/wt.$1.txt"; exit 1; }
  plan_g "$M/.claude/worktrees/$1"; approve PLAN_G.md "$M/.claude/worktrees/$1" || exit 1; }
IDS="(m.get('assignment'), m.get('instruction_rev'), m.get('decision_seq'), m.get('decisions'))"

if sel A; then echo "== A. opt-in, assignments at delegation, the worker's input, the launch record, process identity"
cat > "$M/PLAN_N.md" <<'EOF'
# Plan N

## Phase 1 - plain
Executor: deepseek-flash
Risk: low
Files: n.txt
Acceptance:
- `test -s n.txt`
EOF
plan_g "$M"; approve PLAN_N.md "$M" || exit 1; approve PLAN_G.md "$M" || exit 1
$DP 1 --plan PLAN_N.md --via qwen --model fake/m --repo "$M" --parent a1 > "$T/out.txt" 2>&1; R1=$?
$DP --begin 1 --label planner --plan PLAN_N.md --repo "$M" --parent a1 > "$T/out2.txt" 2>&1; R2=$?
[ $R1 -eq 2 ] && [ $R2 -eq 2 ] && has "Governance: on" && grep -qF "Governance: on" "$T/out2.txt" && [ ! -e "$RUNS/governance" ] \
  && ok "a ticket without 'Governance: on' refuses --parent on dispatch and --begin (exit 2, naming the opt-in line) and records nothing" \
  || { bad "--parent on an ungoverned ticket rc=$R1/$R2"; tail -2 "$T/out.txt" "$T/out2.txt"; }
# FAKE_LAUNCH: the executor still lives when the dispatcher reads its identity (an exited one reads as None on macOS)
CMUX_WORKSPACE_ID=wA FAKE_FILE=n.txt FAKE_TAG=n FAKE_LAUNCH="$RUNS" $DP 1 --plan PLAN_N.md --via qwen --model fake/m --repo "$M" > "$T/out.txt" 2>&1; RC=$?; RN=$(rid)
[ $RC -eq 0 ] && [ -n "$RN" ] && [ "$(js "$RUNS/$RN/state.json" "m.get('assignment')")" = None ] \
  && ! grep -q "^GOVERNANCE:" "$RUNS/$RN/prompt.txt" && [ ! -e "$RUNS/governance" ] \
  && ok "an ungoverned dispatch records no assignment, and its prompt carries no GOVERNANCE line" \
  || { bad "ungoverned dispatch rc=$RC run=$RN"; tail -3 "$T/out.txt"; }
idok "$RUNS/$RN/state.json" "m.get('dispatcher_identity')" && idok "$RUNS/$RN/launch.json" "m.get('executor_identity')" \
  && [ "$(js "$RUNS/$RN/launch.json" "(m['run_id'], m.get('assignment'), m['executor_pid'] == m['harness_group'])")" = "('$RN', None, True)" ] \
  && [ "$(js "$RUNS/$RN/state.json" "m.get('cmux_workspace')")" = wA ] \
  && ok "every new run records the dispatcher's process identity (and the cmux workspace, when set) in its start state and the executor's in launch.json, its harness group the executor's" \
  || { bad "identities of $RN"; js "$RUNS/$RN/state.json" "m.get('dispatcher_identity')"; head -c 400 "$RUNS/$RN/launch.json" 2> /dev/null; echo; }
TM=$(gpy "$M" 'print(task)')
$DP --begin 1 --label planner --plan PLAN_G.md --repo "$M" > "$T/out.txt" 2>&1; RC=$?; B1=$(bid)
A1REC=$(jl "$ASGF" "[(r['id'], r['parent'], r['parent_source'], r['scope']['phases'], r['scope']['files'], r['label'], isinstance(r['created_at'], (int, float))) for r in m if r['task'] == '$TM']")
[ $RC -eq 0 ] && [ "$A1REC" = "[('a1', None, 'root-default', [1], ['root.txt'], 'planner', True)]" ] \
  && [ "$(js "$RUNS/$B1/state.json" "$IDS")" = "('a1', 0, 0, [])" ] && idok "$RUNS/$B1/state.json" "m.get('dispatcher_identity')" \
  && [ "$(js "$RUNS/$B1/state.json" "'cmux_workspace' in m")" = False ] \
  && ok "--begin on a governed ticket records the root assignment (no parent: root-default), and its start state names it at revision 0" \
  || { bad "governed --begin rc=$RC: $A1REC"; tail -2 "$T/out.txt"; js "$RUNS/$B1/state.json" "$IDS"; }
printf 'red\n' > "$M/root.txt"; $DP --end "$B1" --repo "$M" > /dev/null 2>&1
$DP 3 --dry-run --plan PLAN_G.md --via qwen --model fake/m --repo "$M" > "$T/out.txt" 2>&1; RC=$?
N3=$(jl "$ASGF" "len([r for r in m if r['task'] == '$TM' and 3 in r['scope']['phases']])")
[ $RC -eq 0 ] && [ "$N3" = 0 ] && ok "a dry run records no assignment" || { bad "dry run rc=$RC: assignments for phase 3: $N3"; tail -2 "$T/out.txt"; }
FAKE_FILE=c1.txt FAKE_TAG=a2 $DP 2 --plan PLAN_G.md --via qwen --model fake/m --repo "$M" --parent a1 > "$T/out.txt" 2>&1; RC=$?; RA=$(rid)
A2REC=$(jl "$ASGF" "[(r['parent'], r['parent_source'], r['scope']['phases'], r['scope']['files'], bool(r['label'])) for r in m if r['task'] == '$TM' and r['id'] == 'a2']")
GL="GOVERNANCE: assignment=a2 revision=0 seq=0 decisions=-"
[ $RC -eq 0 ] && [ "$A2REC" = "[('a1', 'declared', [2], ['c1.txt'], True)]" ] && grep -qxF "$GL" "$RUNS/$RA/prompt.txt" \
  && grep -qxF "$GL" "$T/received.a2" && [ "$(js "$RUNS/$RA/state.json" "$IDS")" = "('a2', 0, 0, [])" ] \
  && [ "$(js "$RUNS/$RA/launch.json" "(m['run_id'], m['assignment'], m['instruction_rev'], m['decision_seq'], m['decisions'], isinstance(m['at'], (int, float)))")" = "('$RA', 'a2', 0, 0, [], True)" ] \
  && ok "a dispatch with --parent records a declared child; its prompt, the worker's input, its start state and launch.json name one revision" \
  || { bad "dispatch --parent rc=$RC run=$RA: $A2REC"; tail -3 "$T/out.txt"; grep -m1 '^GOVERNANCE' "$RUNS/$RA/prompt.txt" 2> /dev/null; }
$DP 2 --plan PLAN_G.md --via qwen --model fake/m --repo "$M" --parent a2 > "$T/out.txt" 2>&1; R1=$?
$DP --begin 4 --label planner --plan PLAN_G.md --repo "$M" --parent a9 > "$T/out2.txt" 2>&1; R2=$?
[ $R1 -eq 2 ] && has "a1" && [ $R2 -eq 2 ] && grep -qF "a9" "$T/out2.txt" && [ "$(jl "$ASGF" "len([r for r in m if r['task'] == '$TM'])")" = 2 ] \
  && ok "a phase keeps the parent its assignment declared, and an unknown parent is refused (exit 2); nothing is recorded" \
  || { bad "parent refusals rc=$R1/$R2"; tail -2 "$T/out.txt" "$T/out2.txt"; }
gpy "$M" '
import os, platform, subprocess
me, again = d.process_identity(os.getpid()), d.process_identity(os.getpid())
import time
t0 = time.time(); q = subprocess.Popen(["sleep", "5"]); kid = d.process_identity(q.pid); q.kill(); q.wait()
fresh = platform.system() != "Darwin" or abs(kid["start_us"] / 1e6 - t0) < 3
p = subprocess.Popen(["true"]); p.wait(); gone = d.process_identity(p.pid)
live = ["unique_id", "start_us"] if platform.system() == "Darwin" else ["boot_id", "pid_ns", "start_ticks"]
dead = ["unique_id", "start_us"] if platform.system() == "Darwin" else ["start_ticks"]
print(me["pid"] == os.getpid() and all(me.get(k) is not None for k in live) and me == again and fresh,
      gone.get("pid") == p.pid and all(gone.get(k) is None for k in dead))' > "$T/out.txt" 2>&1
[ "$(tail -1 "$T/out.txt")" = "True True" ] \
  && ok "process_identity reads this platform's fields of a live process (a fresh child's start time is now), the same twice, and null fields for a process that is gone" \
  || { bad "process_identity"; tail -3 "$T/out.txt"; }
fi

if sel B; then echo "== B. one commit sequence per task: commit once, revisions and holds per assignment, advisory refusals, relayed words"
ticket TH; W="$M/.claude/worktrees/TH"; TK=$(gpy "$W" 'print(task)')
gb(){ local ph=$1; shift; $DP --begin "$ph" --plan PLAN_G.md --repo "$W" "$@" > "$T/out.txt" 2>&1; }
gb 1 --label planner && $DP --abort "$(bid)" --repo "$W" > /dev/null 2>&1
gb 2 --label implementer --parent a1 && $DP --abort "$(bid)" --repo "$W" > /dev/null 2>&1
gb 3 --label planner --parent a1; R3=$(bid); printf 'red\n' > "$W/c2.txt"; $DP --end "$R3" --repo "$W" > /dev/null 2>&1
S1=$(decide "$W" "$(rq amend a2 'first amendment' 0 k1)"); D1=$(dec "m['decision']['id']")
[ "$S1" = committed ] && [ "$(dec "(m['decision']['seq'], m['decision']['kind'], m['decision']['affected'], m['decision']['text'], m['decision']['source'], m['decision']['channel']['mode'], m['decision']['channel']['reason'])")" \
  = "(1, 'amend', ['a2'], 'first amendment', 'owner-page', 'advisory', 'no enforced approval exists')" ] \
  && ok "an amend commits with seq 1, the selected assignment affected, the owner's words, and the advisory channel with its reason" \
  || { bad "first commit: $S1"; head -c 600 "$T/dec.json" 2> /dev/null; echo; }
S2=$(decide "$W" "$(rq amend a2 'first amendment' 0 k1)"); DUP=$(dec "(m['decision']['id'], m['decision']['seq'])")
S3=$(decide "$W" "$(rq amend a2 late 0 k2)"); STALE=$(dec "(m.get('latest_seq'), [r['id'] for r in m.get('decisions') or []])")
S4=$(decide "$W" "$(rq amend a99 x 1 k3)")
S5=$(decide "$W" "$(rq erase a2 x 1 k4)")
S5B=$(decide "$W" '{"kind": "amend", "assignment": ["a2"], "text": "x", "expected_seq": 1, "key": "k4b", "source": "owner-page"}')
KEYS=$(jl "$DECF" "[r.get('key') for r in m if r.get('task') == '$TK']")
[ "$S2" = duplicate ] && [ "$DUP" = "('$D1', 1)" ] && [ "$S3" = stale ] && [ "$STALE" = "(1, ['$D1'])" ] && [ "$S4 $S5 $S5B" = "error error error" ] \
  && [ "$KEYS" = "['k1']" ] \
  && ok "a duplicate key returns the first result; a stale sequence returns the current decisions; neither, nor a malformed request (a list for the assignment included), records anything" \
  || { bad "commit once: $S2 $DUP / $S3 $STALE / $S4 $S5 $S5B / keys $KEYS"; }
gb 4 --label implementer --parent a2 && $DP --abort "$(bid)" --repo "$W" > /dev/null 2>&1
S6=$(decide "$W" "$(rq amend a2 'second amendment' 1 k5)"); D2=$(dec "m['decision']['id']"); AFF=$(dec "sorted(m['decision']['affected'])")
der "$W"
REVS=$(dv "[(a, m[a]['rev'], m[a]['decisions']) for a in ('a1', 'a2', 'a3', 'a4')]")
INS=$(dv "(lambda t: 'c1.txt' in t and 0 <= t.find('first amendment') < t.find('second amendment'))(m['a2']['instruction'])")
[ "$S6" = committed ] && [ "$AFF" = "['a2', 'a4']" ] && [ "$REVS" = "[('a1', 0, []), ('a2', 2, ['$D1', '$D2']), ('a3', 0, []), ('a4', 1, ['$D2'])]" ] \
  && [ "$INS" = True ] \
  && ok "revisions per assignment: the first child at 2, the grandchild created after the first amendment at 1, the sibling at 0; the instruction is the scope, then the amendments in order" \
  || { bad "revisions: $S6 affected $AFF revs $REVS instruction $INS"; tail -2 "$T/der.err"; }
S7=$(decide "$W" "$(rq hold a2 'pause until phase 3 passes' 2 k6 '"release_condition": "phase:3"')"); H1=$(dec "m['decision']['id']")
S8=$(decide "$W" "$(rq hold a2 'owner hold' 3 k7 '"release_condition": "owner"')"); H2=$(dec "m['decision']['id']")
der "$W"; HOLDS=$(dv "[(a, m[a]['holds']) for a in ('a1', 'a2', 'a3', 'a4')]")
[ "$S7 $S8" = "committed committed" ] && [ "$HOLDS" = "[('a1', []), ('a2', ['$H1', '$H2']), ('a3', []), ('a4', ['$H1', '$H2'])]" ] \
  && ok "a reversible pause and an owner-only hold on the first child hold it and the grandchild, not the sibling or the root" \
  || { bad "holds: $S7 $S8 $HOLDS"; }
gb 2 --label implementer; RB=$?; [ $RB -eq 0 ] && $DP --abort "$(bid)" --repo "$W" > /dev/null 2>&1
FAKE_FILE=c1.txt FAKE_TAG=h2 $DP 2 --plan PLAN_G.md --via qwen --model fake/m --repo "$W" > "$T/out2.txt" 2>&1; RD=$?
[ $RB -eq 12 ] && has "REFUSED (governance)" && has "$H2" && [ $RD -eq 12 ] && grep -qF "$H2" "$T/out2.txt" && [ ! -e "$T/started.h2" ] \
  && ok "the start fence refuses --begin and dispatch on the held assignment (exit 12), names the hold, and no worker starts" \
  || { bad "start fence on a hold rc=$RB/$RD"; tail -2 "$T/out.txt" "$T/out2.txt"; }
gb 2 --label implementer --user-approved "owner says go"; RU=$?; [ $RU -eq 0 ] && $DP --abort "$(bid)" --repo "$W" > /dev/null 2>&1
REL=$(jl "$DECF" "[(r['kind'], r.get('seq'), r.get('assignment'), r.get('text')) for r in m if r.get('task') == '$TK' and r.get('source') == 'relayed']")
S9=$(decide "$W" "{\"kind\": \"release\", \"hold\": \"$H1\", \"assignment\": \"a2\", \"text\": \"the owner said to release it\", \"expected_seq\": 4, \"key\": \"k8\", \"source\": \"relayed\"}")
der "$W"
[ $RU -eq 12 ] && [ "$REL" = "[('refusal', None, 'a2', 'owner says go')]" ] && [ "$S9" = refused ] && [ "$(dv "m['a2']['holds']")" = "['$H1', '$H2']" ] \
  && ok "relayed words lift nothing: --user-approved on the held assignment is refused and recorded as a relayed refusal, and a relayed release is refused" \
  || { bad "relayed words rc=$RU records $REL release $S9"; tail -2 "$T/out.txt"; }
S10=$(decide "$W" "$(rq release a2 'release the pause' 4 k9 "\"hold\": \"$H1\"")")
EARLY=$(js "$T/dec.json" "(m['decision']['kind'], m['decision'].get('seq'), 'phase 3' in str(m['decision'].get('refused')))")
S11=$(decide "$W" "$(rq amend a2 'also edit outside.txt' 4 k10 '"scope": {"files": ["outside.txt"]}')")
S12=$(decide "$W" "$(rq amend a2 'take 90 more minutes' 4 k11 '"scope": {"minutes": 90}')")
S12B=$(decide "$W" "$(rq amend a2 'edit through a dot-dot path' 4 k11b '"scope": {"files": ["c1.txt/../outside.txt"]}')")
REFS=$(jl "$DECF" "[(r.get('key'), r['kind'], r.get('seq')) for r in m if r.get('task') == '$TK' and r.get('key') in ('k9', 'k10', 'k11', 'k11b')]")
der "$W"
[ "$S10 $S11 $S12 $S12B" = "refused refused refused refused" ] && [ "$EARLY" = "('refusal', None, True)" ] \
  && [ "$REFS" = "[('k9', 'refusal', None), ('k10', 'refusal', None), ('k11', 'refusal', None), ('k11b', 'refusal', None)]" ] && [ "$(dv "m['a2']['holds']")" = "['$H1', '$H2']" ] \
  && ok "the advisory channel refuses and records a release before its condition holds, and an amend that widens the files (through a .. part too) or the time" \
  || { bad "advisory refusals: $S10 $S11 $S12 $S12B $EARLY $REFS"; }
$DP --verdict "$R3" PASS --repo "$W" > "$T/out.txt" 2>&1; RV=$?
S13=$(decide "$W" "$(rq release a2 'release the pause' 4 k12 "\"hold\": \"$H1\"")")
RELD=$(dec "(m['decision']['seq'], m['decision']['kind'], m['decision']['hold'], sorted(m['decision']['affected']))")
S14=$(CMUX_WORKSPACE_ID=w1 decide "$W" "$(rq release a2 'release the owner hold' 5 k13 "\"hold\": \"$H2\"")"); CH=$(dec "m['decision']['channel']['reason']")
der "$W"
[ $RV -eq 0 ] && [ "$S13" = committed ] && [ "$RELD" = "(5, 'release', '$H1', ['a2', 'a4'])" ] && [ "$S14" = refused ] && [ "$CH" = cmux ] \
  && [ "$(dv "[(a, m[a]['holds']) for a in ('a2', 'a4')]")" = "[('a2', ['$H2']), ('a4', ['$H2'])]" ] \
  && ok "once phase 3 passes, a release naming the pause clears it; the owner-only hold survives the same request (channel reason: cmux)" \
  || { bad "release: verdict rc=$RV $S13 $RELD / $S14 $CH"; }
printf '{"id": "d99", "task": "%s", "seq": 6, "kind": "rel' "$TK" >> "$DECF"      # an append torn by a crash
S15=$(decide "$W" "$(rq release a2 'release the pause' 4 k12 "\"hold\": \"$H1\"")"); SEQ15=$(dec "m['decision']['seq']")
der "$W"; AFTER=$(dv "[(a, m[a]['rev'], m[a]['holds']) for a in ('a2', 'a3', 'a4')]")
gb 2 --label implementer; RB2=$?; [ $RB2 -eq 0 ] && $DP --abort "$(bid)" --repo "$W" > /dev/null 2>&1
S16=$(decide "$W" "$(rq hold a3 'owner hold on the sibling' 5 k14 '"release_condition": "owner"')"); H3=$(dec "m['decision']['id']")
N12=$(jl "$DECF" "len([r for r in m if r.get('task') == '$TK' and r.get('key') == 'k12'])")
der "$W"
[ "$S15" = duplicate ] && [ "$SEQ15" = 5 ] && [ "$N12" = 1 ] && [ "$AFTER" = "[('a2', 2, ['$H2']), ('a3', 0, []), ('a4', 1, ['$H2'])]" ] \
  && [ $RB2 -eq 12 ] && has "$H2" && [ "$S16" = committed ] && [ "$(dv "(m['a3']['rev'], m['a3']['holds'])")" = "(0, ['$H3'])" ] \
  && ok "after a restart and a torn append: the retry returns the first result, one decision, one sequence advance, the same revisions, holds and fence; the next commit is readable" \
  || { bad "restart: $S15 seq $SEQ15 n=$N12 $AFTER begin rc=$RB2 next $S16"; }
$DP --report --plan PLAN_G.md --repo "$W" > "$T/out.txt" 2>&1; RR=$?
[ $RR -eq 12 ] && has "REFUSED (governance)" && has "$H2" && [ ! -e "$RUNS/reports/REPORT_G-${TK:0:8}.md" ] \
  && ok "--report refuses to close while an assignment is held (exit 12), names the hold, and writes nothing" \
  || { bad "report under a hold rc=$RR"; tail -2 "$T/out.txt"; }
fi

if sel C; then echo "== C. steer one branch: stale work finishes but earns no credit and joins nothing; the replacement, the sibling, the report"
ticket TG; W="$M/.claude/worktrees/TG"; TK=$(gpy "$W" 'print(task)')
$DP --begin 1 --label planner --plan PLAN_G.md --repo "$W" > "$T/out.txt" 2>&1; R1=$(bid)
printf 'red\n' > "$W/root.txt"; $DP --end "$R1" --repo "$W" > /dev/null 2>&1; $DP --verdict "$R1" PASS --repo "$W" > /dev/null 2>&1
for n in 2 3 4; do $WT fork TG $n --repo "$W" > "$T/f$n.txt" 2>&1 || { echo "setup failed: fork $n"; cat "$T/f$n.txt"; exit 1; }
  approve PLAN_G.md "$M/.claude/worktrees/TG-p$n" || exit 1; done
F2="$M/.claude/worktrees/TG-p2"; F3="$M/.claude/worktrees/TG-p3"; F4="$M/.claude/worktrees/TG-p4"
# Hooks are off (fake HOME). The planner begins both children and runs the grandchild, declared under the first child.
$DP --begin 2 --label implementer --plan PLAN_G.md --repo "$F2" --parent a1 > "$T/out.txt" 2>&1; R2=$(bid)
$DP --begin 3 --label planner --plan PLAN_G.md --repo "$F3" --parent a1 > "$T/out.txt" 2>&1; R3=$(bid)
# The grandchild's executor lives until --abort stops it (a loaded runner takes over a minute to get there).
FAKE_FILE=g1.txt FAKE_TAG=r4old FAKE_SLEEP=600 $DP 4 --plan PLAN_G.md --via qwen --model fake/m --repo "$F4" --parent a2 > "$T/bg4.txt" 2>&1 & BG4=$!
readyfor $BG4 "$T/started.r4old"; R4=$(srid "$T/bg4.txt")
S1=$(decide "$W" "$(rq amend a2 'use blue' 0 g1)"); D1=$(dec "m['decision']['id']")
[ "$S1" = committed ] && [ "$(dec "sorted(m['decision']['affected'])")" = "['a2', 'a4']" ] \
  && ok "1-2. the owner amends the first child's instruction: the decision affects exactly its assignment and the grandchild's" \
  || { bad "amend on the branch: $S1"; head -c 400 "$T/dec.json" 2> /dev/null; echo; }
printf 'red\n' > "$F2/c1.txt"; $DP --end "$R2" --repo "$F2" > "$T/out.txt" 2>&1; RE=$?
[ $RE -eq 0 ] && [ -n "$R2" ] && [ -s "$RUNS/$R2/report.md" ] \
  && ok "3. the first child's late session run, superseded meanwhile, closes with --end and its report" \
  || { bad "--end of the superseded run rc=$RE run=$R2"; tail -2 "$T/out.txt"; }
$DP --verdict "$R2" PASS --repo "$F2" > "$T/v1.txt" 2>&1; V1=$?
$DP --verdict "$R2" PASS --force --repo "$F2" > "$T/v2.txt" 2>&1; V2=$?
$DP --grade "$R2" --repo "$F2" > "$T/v3.txt" 2>&1; V3=$?
[ "$V1 $V2 $V3" = "12 12 12" ] && grep -qF "REFUSED (governance)" "$T/v1.txt" && grep -qF "$D1" "$T/v1.txt" && grep -qF "$D1" "$T/v2.txt" \
  && grep -qF "$D1" "$T/v3.txt" && [ "$(js "$RUNS/$R2/meta.json" "m.get('verdict')")" != PASS ] \
  && ok "4. no credit for the superseded run: --verdict PASS, --verdict PASS --force and --grade refuse (exit 12) and name the decision" \
  || { bad "credit fence rc=$V1/$V2/$V3"; tail -2 "$T/v1.txt" "$T/v2.txt" "$T/v3.txt"; }
printf 'red\n' > "$F3/c2.txt"; $DP --end "$R3" --repo "$F3" > "$T/out.txt" 2>&1; RE3=$?
$DP --verdict "$R3" PASS --repo "$F3" > "$T/out2.txt" 2>&1; RV3=$?
[ $RE3 -eq 0 ] && ! has "OUTSIDE CHECKOUT CHANGED" && [ $RV3 -eq 0 ] \
  && ok "6. the sibling's run ends with no outside-file change from the decision store, and passes" \
  || { bad "sibling rc=$RE3/$RV3"; tail -2 "$T/out.txt" "$T/out2.txt"; }
# The worker's process group, read before the abort (os.getpgid: a sandbox may refuse ps); never this shell's own group,
# since an executor runs in a group of its own.
WG=$(python3 -I -c 'import os, sys; g = os.getpgid(int(sys.argv[1])); print(g if g != os.getpgid(0) else "")' \
  "$(cat "$T/w.r4old.pid" 2> /dev/null)" 2> /dev/null)
$DP --abort "$R4" --repo "$F4" > "$T/out.txt" 2>&1; RA=$?
# That group (the worker and its sleep child) must be gone within 10 s of the abort, long before that 600 s sleep ends;
# a run about to fail stops its dispatcher rather than wait for that sleep.
k=0; while [ -n "$WG" ] && kill -0 -- "-$WG" 2> /dev/null && [ $k -lt 50 ]; do sleep 0.2; k=$((k+1)); done
WA=gone; [ -n "$WG" ] && ! kill -0 -- "-$WG" 2> /dev/null || WA=alive
[ $RA -eq 0 ] && [ $WA = gone ] || { kill $BG4 2> /dev/null; [ -z "$WG" ] || kill -9 -- "-$WG" 2> /dev/null; }; wait $BG4 2> /dev/null
[ $RA -eq 0 ] && [ -n "$R4" ] && [ -e "$RUNS/$R4/aborted" ] && [ ! -e "$RUNS/$R4/report.md" ] && [ -s "$RUNS/$R4/prompt.txt" ] \
  && [ -s "$RUNS/$R4/launch.json" ] && [ "$(cat "$F4/g1.txt" 2> /dev/null)" = red ] && [ $WA = gone ] \
  && ok "3. the grandchild's live executor run, superseded, closes with --abort and no report; its prompt, launch record and output stay" \
  || { bad "--abort of the superseded run rc=$RA run=$R4"; tail -2 "$T/out.txt"; }
$WT join TG 2 --repo "$W" > "$T/j1.txt" 2>&1; J1=$?
$WT join TG 2 --repo "$W" --ungraded > "$T/j2.txt" 2>&1; J2=$?
$WT join TG 4 --repo "$W" > "$T/j3.txt" 2>&1; J3=$?
$WT join TG 4 --repo "$W" --ungraded > "$T/j4.txt" 2>&1; J4=$?
[ "$J1 $J2 $J3 $J4" = "12 12 12 12" ] && grep -qF "$D1" "$T/j1.txt" && grep -qF "$D1" "$T/j2.txt" && grep -qF "$D1" "$T/j4.txt" \
  && [ -d "$F2" ] && [ -d "$F4" ] && [ ! -e "$W/c1.txt" ] && [ ! -e "$W/g1.txt" ] \
  && ok "4. wt.py join of the stale forks refuses with and without --ungraded (exit 12), names the decision, applies nothing, keeps the forks" \
  || { bad "apply fence rc=$J1/$J2/$J3/$J4"; tail -2 "$T/j1.txt" "$T/j2.txt" "$T/j3.txt" "$T/j4.txt"; }
$WT join TG 3 --repo "$W" > "$T/j5.txt" 2>&1; J5=$?
[ $J5 -eq 0 ] && [ "$(cat "$W/c2.txt" 2> /dev/null)" = red ] && [ ! -e "$F3" ] \
  && ok "6. the sibling's fork joins" || { bad "sibling join rc=$J5"; tail -3 "$T/j5.txt"; }
FAKE_FILE=c1.txt FAKE_TAG=r2new $DP 2 --plan PLAN_G.md --via qwen --model fake/m --no-baseline --repo "$F2" > "$T/out.txt" 2>&1; RC=$?; R2N=$(rid)
[ $RC -eq 0 ] && grep -qxF "GOVERNANCE: assignment=a2 revision=1 seq=1 decisions=$D1" "$T/received.r2new" && grep -qF "use blue" "$T/received.r2new" \
  && [ "$(cat "$F2/c1.txt")" = blue ] && grep -qF "revision=0" "$T/received.r4old" && ! grep -qF "use blue" "$T/received.r4old" \
  && [ "$(js "$RUNS/$R2N/state.json" "$IDS")" = "('a2', 1, 1, ['$D1'])" ] \
  && [ "$(js "$RUNS/$R2N/launch.json" "(m['run_id'], m['assignment'], m['instruction_rev'], m['decision_seq'], m['decisions'])")" = "('$R2N', 'a2', 1, 1, ['$D1'])" ] \
  && ok "5. the replacement's worker got the new instruction and wrote blue (the old input, revision 0, gave red); its start state and launch.json name revision 1" \
  || { bad "replacement rc=$RC run=$R2N"; tail -2 "$T/out.txt"; grep -m1 '^GOVERNANCE' "$T/received.r2new" 2> /dev/null; }
sts "$W" "$D1"
srow a2 recorded - && srow a2 prepared "$R2N" && srow a2 opened "$R2N" && srow a2 started "$R2N" && srow a2 resumed "$R2N" \
  && srow a2 "not observable" "$R2N" && ! srow a2 worker-acknowledged "$R2N" && grep -qF "DECISIONS: $D1" "$RUNS/$R2N/output.log" \
  && ok "5. the replacement shows recorded, prepared, opened, started and resumed, each from its own evidence; acknowledgement is not observable here, though its output names the decision in a DECISIONS line (an opaque run)" \
  || { bad "replacement states: $(rows a2 "$R2N")"; tail -2 "$T/sts.err"; }
$DP --verdict "$R2N" PASS --repo "$F2" > /dev/null 2>&1; V2=$?
FAKE_FILE=g1.txt FAKE_TAG=r4new $DP 4 --plan PLAN_G.md --via qwen --model fake/m --no-baseline --repo "$F4" > "$T/out2.txt" 2>&1; RC4=$?; R4N=$(rid "$T/out2.txt")
$DP --verdict "$R4N" PASS --repo "$F4" > /dev/null 2>&1; V4=$?
$WT join TG 2 --repo "$W" > "$T/j6.txt" 2>&1; J6=$?
$WT join TG 4 --repo "$W" > "$T/j7.txt" 2>&1; J7=$?
[ "$V2 $RC4 $V4 $J6 $J7" = "0 0 0 0 0" ] && grep -qxF "GOVERNANCE: assignment=a4 revision=1 seq=1 decisions=$D1" "$T/received.r4new" \
  && [ "$(cat "$W/c1.txt" "$W/g1.txt" 2> /dev/null | tr '\n' ' ')" = "blue blue " ] \
  && ok "5. the replacements pass and their forks join; the grandchild's ran under the same amendment at its own revision 1" \
  || { bad "replacements rc=$V2/$RC4/$V4 joins $J6/$J7"; tail -2 "$T/out2.txt" "$T/j6.txt" "$T/j7.txt"; }
S2=$(decide "$W" "$(rq amend a3 'use blue in c2 too' 1 g2)"); D2=$(dec "m['decision']['id']")
$DP --phases --plan PLAN_G.md --repo "$W" > "$T/ph.txt" 2>&1
$DP --report --plan PLAN_G.md --repo "$W" > "$T/out.txt" 2>&1; RR=$?
REP="$RUNS/reports/REPORT_G-${TK:0:8}.md"
[ "$S2" = committed ] && grep -q "^phase 3: SUPERSEDED" "$T/ph.txt" && grep -q "^phase 1: PASS" "$T/ph.txt" && grep -q "^phase 2: PASS" "$T/ph.txt" \
  && [ $RR -eq 12 ] && has "REFUSED (governance)" && has "$D2" && [ ! -e "$REP" ] \
  && ok "after an old PASS and an amend, --phases shows SUPERSEDED and --report refuses to close over that PASS (exit 12), naming the decision" \
  || { bad "report over an old PASS: $S2 rc=$RR"; cat "$T/ph.txt"; tail -2 "$T/out.txt"; }
"$PY" -B "$T/concord/govern.py" view --repo "$W" --out "$T/cview" > "$T/cview.txt" 2>&1 || { bad "C view failed"; cat "$T/cview.txt"; }
# CS: N=data-state of each li.phase on the task's page, against the dispatcher's --phases words of the same moment
CS=$(python3 -I - "$T/cview/tasks/$TK/index.html" 2>&1 <<'PY'
import html.parser, sys
class Page(html.parser.HTMLParser):
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "li" and "phase" in (a.get("class") or "").split():
            print("%s=%s" % (a.get("data-phase"), a.get("data-state")), end=" ")
Page().feed(open(sys.argv[1], encoding="utf-8").read())
PY
)
CW=$(sed -n 's/^phase \([^:]*\): \([A-Z][A-Z ]*[A-Z]\).*/\1=\2/p' "$T/ph.txt" | tr '\n' ' ')
[ "$CS" = "$CW" ] && case "$CW" in *"3=SUPERSEDED "*) true;; *) false;; esac \
  && ok "the view's state of each phase is the dispatcher's --phases word, the superseded PASS included" \
  || { bad "view phase states '$CS', dispatcher '$CW'"; }
FAKE_FILE=c2.txt FAKE_TAG=r3new $DP 3 --plan PLAN_G.md --via qwen --model fake/m --no-baseline --repo "$W" > "$T/out.txt" 2>&1; R3N=$(rid)
$DP --verdict "$R3N" PASS --repo "$W" > /dev/null 2>&1; V3=$?
$DP --report --plan PLAN_G.md --repo "$W" > "$T/out.txt" 2>&1; RR=$?
CAND=$(js "$RUNS/$R3N/meta.json" "(m.get('verdict_candidate') or 'none')[:12]")
SUP=$(sed -n '/^## Superseded attempts/,/^## [^S]/p' "$REP" 2> /dev/null)
[ $V3 -eq 0 ] && [ $RR -eq 0 ] && [ "$(cat "$W/c2.txt")" = blue ] && printf '%s\n' "$SUP" | grep -qF "$R3" && printf '%s\n' "$SUP" | grep -qF "$R2" \
  && grep -E "^\| 3 \|" "$REP" | grep -qF "| $CAND |" \
  && ok "once the replacement passes, --report closes; the superseded attempts (one with a PASS, one with no verdict) stay as history; the phase row is the replacement's" \
  || { bad "report close rc=$V3/$RR"; tail -2 "$T/out.txt"; printf '%s\n' "$SUP" | head -8; grep -E '^\| 3 \|' "$REP" 2> /dev/null; }
fi

if sel F; then echo "== F. a decision committed between a fence's first check and its effect makes the operation lose"
ticket TF; W="$M/.claude/worktrees/TF"; PZ="$T/pz"
S=""; CONCORD_TEST_PAUSE="run:$PZ" FAKE_FILE=root.txt FAKE_TAG=f1 $DP 1 --plan PLAN_G.md --via qwen --model fake/m --repo "$W" > "$T/g1.txt" 2>&1 & GP=$!
readyfor $GP "$PZ/run.ready" && S=$(decide "$W" "$(rq amend a1 'use blue' 0 f1)") && GD=$(dec "m['decision']['id']")
: > "$PZ/run.go"; wait $GP; RC=$?; NR=$(nrid "$T/g1.txt")
[ "$S" = committed ] && [ $RC -eq 12 ] && grep -qF "$GD" "$T/g1.txt" && [ -n "$NR" ] && [ -e "$RUNS/$NR/aborted" ] && grep -qF "$GD" "$RUNS/$NR/report.md" \
  && [ ! -e "$T/started.f1" ] && [ ! -e "$RUNS/$NR/launch.json" ] \
  && ok "dispatch: refused (exit 12) with a NOT RUN report naming the decision and an aborted marker: not launched, and no worker starts" \
  || { bad "dispatch gap: ${S:-no pause} rc=$RC run=$NR"; tail -2 "$T/g1.txt"; }
FAKE_FILE=c1.txt FAKE_TAG=f2 $DP 2 --plan PLAN_G.md --via qwen --model fake/m --repo "$W" > "$T/out.txt" 2>&1; RF=$(rid)
S=""; CONCORD_TEST_PAUSE="verdict:$PZ" $DP --verdict "$RF" PASS --repo "$W" > "$T/g2.txt" 2>&1 & GP=$!
readyfor $GP "$PZ/verdict.ready" && S=$(decide "$W" "$(rq hold a2 'hold c1' 1 f2 '"release_condition": "owner"')") && GD=$(dec "m['decision']['id']")
: > "$PZ/verdict.go"; wait $GP; RC=$?
[ "$S" = committed ] && [ $RC -eq 12 ] && grep -qF "$GD" "$T/g2.txt" && [ "$(js "$RUNS/$RF/meta.json" "m.get('verdict')")" != PASS ] \
  && ok "--verdict PASS: refused (exit 12) naming the hold, no PASS recorded" || { bad "verdict gap: ${S:-no pause} rc=$RC"; tail -2 "$T/g2.txt"; }
$WT fork TF 3 --repo "$W" > /dev/null 2>&1; FF3="$M/.claude/worktrees/TF-p3"; approve PLAN_G.md "$FF3" || exit 1
FAKE_FILE=c2.txt FAKE_TAG=f3 $DP 3 --plan PLAN_G.md --via qwen --model fake/m --repo "$FF3" > "$T/out.txt" 2>&1; RF=$(rid)
$DP --verdict "$RF" PASS --repo "$FF3" > /dev/null 2>&1
S=""; CONCORD_TEST_PAUSE="join:$PZ" $WT join TF 3 --repo "$W" > "$T/g3.txt" 2>&1 & GP=$!
readyfor $GP "$PZ/join.ready" && S=$(decide "$W" "$(rq amend a3 'use blue' 2 f3)") && GD=$(dec "m['decision']['id']")
: > "$PZ/join.go"; wait $GP; RC=$?
[ "$S" = committed ] && [ $RC -eq 12 ] && grep -qF "$GD" "$T/g3.txt" && [ ! -e "$W/c2.txt" ] && [ -d "$FF3" ] \
  && ok "wt.py join: refused (exit 12) naming the decision, nothing applied, the fork kept" || { bad "join gap: ${S:-no pause} rc=$RC"; tail -2 "$T/g3.txt"; }
$WT fork TF 4 --repo "$W" > /dev/null 2>&1; FF4="$M/.claude/worktrees/TF-p4"; approve PLAN_G.md "$FF4" || exit 1
FAKE_FILE=g1.txt FAKE_TAG=f4 $DP 4 --plan PLAN_G.md --via qwen --model fake/m --repo "$FF4" > "$T/out.txt" 2>&1
S=""; CONCORD_TEST_PAUSE="join-ungraded:$PZ" $WT join TF 4 --repo "$W" --ungraded > "$T/g4.txt" 2>&1 & GP=$!
readyfor $GP "$PZ/join-ungraded.ready" && S=$(decide "$W" "$(rq hold a4 'hold g1' 3 f4 '"release_condition": "owner"')") && GD=$(dec "m['decision']['id']")
: > "$PZ/join-ungraded.go"; wait $GP; RC=$?
[ "$S" = committed ] && [ $RC -eq 12 ] && grep -qF "$GD" "$T/g4.txt" && [ ! -e "$W/g1.txt" ] && [ -d "$FF4" ] \
  && ok "wt.py join --ungraded: refused (exit 12) naming the hold, nothing applied, the fork kept" || { bad "ungraded join gap: ${S:-no pause} rc=$RC"; tail -2 "$T/g4.txt"; }
fi

if sel S; then echo "== S. instruction states come only from their own evidence"
ticket TS; W="$M/.claude/worktrees/TS"
$DP --begin 2 --label planner --plan PLAN_G.md --repo "$W" > "$T/out.txt" 2>&1 && $DP --abort "$(bid)" --repo "$W" > /dev/null 2>&1
S1=$(decide "$W" "$(rq amend a1 'use blue' 0 s1)"); SD=$(dec "m['decision']['id']")
$DP 2 --dry-run --plan PLAN_G.md --via qwen --model fake/m --repo "$W" > "$T/out.txt" 2>&1; DRY=$(sed -n 's/^DRY RUN \([^ ]*\).*/\1/p' "$T/out.txt" | head -1)
$DP --begin 2 --label planner --plan PLAN_G.md --repo "$W" > "$T/out.txt" 2>&1; BP=$(bid); sts "$W" "$SD" "$T/sts.bp.json"
$DP --abort "$BP" --repo "$W" > /dev/null 2>&1
$DP --begin 2 --label implementer --plan PLAN_G.md --repo "$W" > "$T/out.txt" 2>&1; BI=$(bid); sts "$W" "$SD" "$T/sts.bi.json"
$DP --abort "$BI" --repo "$W" > /dev/null 2>&1
FAKE_FILE=c1.txt FAKE_TAG=spi $DP 2 --plan PLAN_G.md --via pi --model opencode-go/x#high --no-baseline --repo "$W" > "$T/out.txt" 2>&1; RPI=$(rid)
FAKE_FILE=c1.txt FAKE_TAG=sg $DP 2 --plan PLAN_G.md --via qwen --model fake/m --repo "$W" > "$T/out.txt" 2>&1; RCG=$?; RG=$(nrid)
conf 'disk_floor_gib = 1000000'
FAKE_FILE=c1.txt FAKE_TAG=sd $DP 2 --plan PLAN_G.md --via qwen --model fake/m --no-baseline --repo "$W" > "$T/out.txt" 2>&1; RCD=$?; RDK=$(srid); conf
sts "$W" "$SD"
[ "$S1" = committed ] && [ -n "$DRY" ] && grep -qF "decisions=$SD" "$RUNS/$DRY/prompt.txt" && [ -z "$(rows a1 "$DRY")" ] \
  && ok "a dry-run prompt that carries the decision never shows as prepared" || { bad "dry run $DRY: '$(rows a1 "$DRY")'"; tail -2 "$T/sts.err"; }
srow -f "$T/sts.bp.json" a1 "opened, worker unverified" "$BP" && ! srow -f "$T/sts.bp.json" a1 started "$BP" \
  && srow -f "$T/sts.bi.json" a1 "opened, worker unverified" "$BI" && ! srow -f "$T/sts.bi.json" a1 started "$BI" \
  && ok "a --begin run, the planner's own included, shows opened, worker unverified, never started" || { bad "--begin runs $BP / $BI"; }
srow a1 started "$RPI" && srow a1 worker-acknowledged "$RPI" && sev a1 worker-acknowledged "$RPI" | grep -qF "worker claim" \
  && ok "a pi run's DECISIONS line shows as worker-acknowledged, labeled a worker claim" || { bad "pi acknowledgement: $(rows a1 "$RPI")"; }
# an opaque run never shows as acknowledged, even when its output carries the DECISIONS line: section C's "5. the
# replacement shows recorded, prepared, opened, started and resumed ..." (a qwen run whose output names its decision)
[ $RCG -eq 6 ] && [ -n "$RG" ] && srow a1 "not launched" "$RG" && ! srow a1 started "$RG" && ! srow a1 resumed "$RG" \
  && [ $RCD -eq 125 ] && [ -n "$RDK" ] && ! srow a1 started "$RDK" && ! srow a1 resumed "$RDK" && [ ! -e "$T/started.sg" ] && [ ! -e "$T/started.sd" ] \
  && ok "runs refused because the acceptance already passes (not launched) or free disk is too low never show as started or resumed" \
  || { bad "refusals rc=$RCG/$RCD: '$(rows a1 "$RG")' / '$(rows a1 "$RDK")'"; }
fi

if sel J; then echo "== J. a later run that changed nothing does not unlock a stale fork"
ticket TJ; W="$M/.claude/worktrees/TJ"
$WT fork TJ 2 --repo "$W" > /dev/null 2>&1; FJ="$M/.claude/worktrees/TJ-p2"; approve PLAN_G.md "$FJ" || exit 1
FAKE_FILE=c1.txt FAKE_TAG=j1 $DP 2 --plan PLAN_G.md --via qwen --model fake/m --repo "$FJ" > "$T/out.txt" 2>&1; RJ=$(rid)
$DP --verdict "$RJ" PASS --repo "$FJ" > /dev/null 2>&1
S=$(decide "$W" "$(rq amend a1 'use blue' 0 j1)"); JD=$(dec "m['decision']['id']")
# the replacement is refused before launch: its acceptance already passes on the stale output
FAKE_FILE=c1.txt FAKE_TAG=j2 $DP 2 --plan PLAN_G.md --via qwen --model fake/m --repo "$FJ" > "$T/out.txt" 2>&1; RG=$?
$WT join TJ 2 --repo "$W" --ungraded > "$T/j1.txt" 2>&1; J1=$?
# a session run at the new revision that changes nothing, so the fork is still the old PASS run's candidate
$DP --begin 2 --label planner --plan PLAN_G.md --repo "$FJ" > "$T/out.txt" 2>&1; BJ=$(bid); $DP --end "$BJ" --repo "$FJ" > /dev/null 2>&1
$WT join TJ 2 --repo "$W" > "$T/j2.txt" 2>&1; J2=$?
$WT join TJ 2 --repo "$W" --ungraded > "$T/j3.txt" 2>&1; J3=$?
[ "$S" = committed ] && [ $RG -eq 6 ] && [ -n "$BJ" ] && [ "$J1 $J2 $J3" = "12 12 12" ] && grep -qF "$JD" "$T/j1.txt" && grep -qF "$JD" "$T/j2.txt" \
  && grep -qF "$JD" "$T/j3.txt" && [ ! -e "$W/c1.txt" ] && [ -d "$FJ" ] \
  && ok "a run refused before launch unlocks no --ungraded join, and a later run that changed nothing unlocks no join of the old output, graded or --ungraded (exit 12, naming the decision)" \
  || { bad "stale fork unlocked: $S rc=$RG begin=$BJ joins $J1/$J2/$J3"; tail -2 "$T/j1.txt" "$T/j2.txt" "$T/j3.txt"; }
fi

if sel R; then echo "== R. once on, a ticket stays governed: the plan put back to an earlier approved text turns no fence off"
$WT new TR --repo "$M" --no-fetch --base main > "$T/wt.TR.txt" 2>&1 || { echo "setup failed: wt.py new TR"; cat "$T/wt.TR.txt"; exit 1; }
W="$M/.claude/worktrees/TR"
plan_g "$W"; grep -vx 'Governance: on' "$W/PLAN_G.md" > "$T/plain.md"; cp "$T/plain.md" "$W/PLAN_G.md"
approve PLAN_G.md "$W" || exit 1                     # revision 1: no opt-in
plan_g "$W"; approve PLAN_G.md "$W" || exit 1        # revision 2 opts in
$DP --begin 1 --label planner --plan PLAN_G.md --repo "$W" > "$T/out.txt" 2>&1; $DP --abort "$(bid)" --repo "$W" > /dev/null 2>&1
S=$(decide "$W" "$(rq hold a1 'owner hold' 0 r1 '"release_condition": "owner"')"); RD=$(dec "m['decision']['id']")
cp "$T/plain.md" "$W/PLAN_G.md"                      # put back to revision 1's text, which has no Governance line
FAKE_FILE=root.txt FAKE_TAG=rv $DP 1 --plan PLAN_G.md --via qwen --model fake/m --repo "$W" > "$T/out.txt" 2>&1; RC=$?
$DP --report --plan PLAN_G.md --repo "$W" > "$T/out2.txt" 2>&1; RR=$?
[ "$S" = committed ] && [ $RC -eq 12 ] && has "$RD" && [ ! -e "$T/started.rv" ] && [ $RR -eq 12 ] && grep -qF "$RD" "$T/out2.txt" \
  && ok "after the plan is put back to an approved text without the line, the owner hold still refuses dispatch and --report (exit 12, naming it)" \
  || { bad "governance turned off by a plan revert: $S dispatch rc=$RC report rc=$RR"; tail -2 "$T/out.txt" "$T/out2.txt"; }
fi

if sel D; then echo "== D. relayed words at a drift block are recorded as a refusal and lift nothing"
$WT new TD --repo "$M" --no-fetch --base main > "$T/wt.TD.txt" 2>&1 || { echo "setup failed: wt.py new TD"; cat "$T/wt.TD.txt"; exit 1; }
W="$M/.claude/worktrees/TD"; plan_g "$W"; perl -pi -e 's/^Governance: on$/Governance: on\nTier: S/' "$W/PLAN_G.md"
approve PLAN_G.md "$W" || exit 1; TKD=$(gpy "$W" 'print(task)')
$DP --begin 1 --label planner --plan PLAN_G.md --repo "$W" > "$T/out.txt" 2>&1; $DP --abort "$(bid)" --repo "$W" > /dev/null 2>&1
printf 'x\n' > "$W/outside.txt"                          # outside every phase's Files: the next gated run blocks
$DP --begin 1 --label planner --plan PLAN_G.md --repo "$W" --user-approved "owner says go" > "$T/out.txt" 2>&1; RC=$?
REL=$(jl "$DECF" "[(r['kind'], r.get('seq'), r.get('assignment'), r.get('text'), r.get('source')) for r in m if r.get('task') == '$TKD']")
[ $RC -eq 10 ] && has "DRIFT BLOCK" && [ "$REL" = "[('refusal', None, 'a1', 'owner says go', 'relayed')]" ] \
  && ok "relayed words at a drift block: the block stands (exit 10) and the words are recorded as a relayed refusal" \
  || { bad "relayed words at a drift block rc=$RC records $REL"; tail -2 "$T/out.txt"; }
fi

if sel P; then echo "== P. the view reads an approved plan's phases as the dispatcher does"
# Phase 2 quotes an example plan in a fence, and Phase 3 writes After and Files as lists. The dispatcher's reading:
# phases 1 to 3 (a heading inside a fence is no phase), Phase 3 waits for 1 and 2 (est_after: a bullet line ends an
# item, and "Phase 2" names phase 2), and Phase 3's Files are both items (parse_scope).
PR="$T/prepo"; mkdir -p "$PR"
( cd "$PR" && git init -q -b main && git config user.email t@t && git config user.name t && printf 'readme\n' > README.md \
  && git add -A && git commit -qm init ) || { echo "setup failed: P repository"; exit 1; }
cat > "$PR/PLAN_P.md" <<'EOF'
# Plan P

## Phase 1 - tests
Executor: deepseek-flash
Risk: low
Files: t1.txt
Acceptance:
- `test -s t1.txt`

## Phase 2 - quotes an example plan
Executor: deepseek-flash
Risk: low
Files: e.txt
Acceptance:
- `test -s e.txt`

The example, not a phase of this plan:

```
## Phase 9 - quoted
Files: fenced.txt
After: 1
```

## Phase 3 - waits for both
Executor: deepseek-flash
Risk: low
After:
- 1 (tests)
- Phase 2
Files:
- c1.txt
- c2.txt
Acceptance:
- `test -s c1.txt`
EOF
approve PLAN_P.md "$PR" || exit 1
$DP --phases --plan PLAN_P.md --repo "$PR" > "$T/out.txt" 2>&1
DPH=$(sed -n 's/^phase \([^:]*\):.*/\1/p' "$T/out.txt" | tr '\n' ' ' | sed 's/ $//')
[ "$DPH" = "1 2 3" ] && ok "P the dispatcher lists phases 1 to 3" || { bad "P dispatcher phases: '$DPH'"; cat "$T/out.txt"; }
"$PY" -B "$T/concord/govern.py" view --repo "$PR" --out "$T/pview" > "$T/pview.txt" 2>&1 || { bad "P view failed"; cat "$T/pview.txt"; }
# KEY|AFTER|FILES LINE of each li.phase on the ticket's page
python3 -I - "$T/pview" > "$T/pphases.txt" 2>&1 <<'PY'
import glob, html.parser, sys
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
class Phases(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.stack = [], []
    def handle_starttag(self, tag, attrs):
        if tag in VOID:
            return
        a = dict(attrs)
        el = {"tag": tag, "text": ""}
        if tag == "li" and "phase" in (a.get("class") or "").split():
            el["phase"] = [a.get("data-phase"), a.get("data-after"), ""]
            self.out.append(el["phase"])
        self.stack.append(el)
    def handle_endtag(self, tag):
        while self.stack:
            el = self.stack.pop()
            owner = next((e["phase"] for e in reversed(self.stack) if "phase" in e), None)
            if owner is not None and el["tag"] == "li" and el["text"].startswith("Files:") and not owner[2]:
                owner[2] = el["text"]
            if el["tag"] == tag:
                break
    def handle_data(self, data):
        if self.stack:
            self.stack[-1]["text"] += data
pages = glob.glob(sys.argv[1] + "/tasks/*/index.html")
p = Phases()
p.feed(open(pages[0], encoding="utf-8").read() if len(pages) == 1 else "")
for key, after, files in p.out:
    print("%s|%s|%s" % (key, after, files))
PY
VK=$(cut -d'|' -f1 "$T/pphases.txt" | tr '\n' ' ' | sed 's/ $//')
[ "$VK" = "$DPH" ] && ok "P the view's phases are the dispatcher's: a heading inside a fence is no phase" || { bad "P view phases: '$VK'"; cat "$T/pphases.txt"; }
[ "$(sed -n 's/^3|\([^|]*\)|.*/\1/p' "$T/pphases.txt")" = "1 2" ] && ok "P Phase 3 waits for 1 and 2: a multi-line After" \
  || { bad "P Phase 3 after"; cat "$T/pphases.txt"; }
F3=$(sed -n 's/^3|[^|]*|//p' "$T/pphases.txt")
case "$F3" in *c1.txt*c2.txt*) ok "P Phase 3's Files line shows both items of a multi-line Files";; *) bad "P Phase 3 Files: '$F3'";; esac
fi

if sel V; then echo "== V. the view's phase states and try numbers are the dispatcher's, on real runs"
# Phase 1 is only refused before launch (its acceptance passes on the untouched tree, so the red run refuses: exit 6),
# Phase 2 runs and gets FAIL --cause EXECUTOR, Phase 3 (the planner's) passes in a session and a second --begin stays
# open. The dispatcher says NOT RUN, FAIL and OPEN (phase_states); the refusal is no try and the open retry is try 2
# (counted_run).
VR="$T/vrepo"; mkdir -p "$VR"
( cd "$VR" && git init -q -b main && git config user.email t@t && git config user.name t && printf 'readme\n' > README.md \
  && git add -A && git commit -qm init ) || { echo "setup failed: V repository"; exit 1; }
cat > "$VR/PLAN_V.md" <<'EOF'
# Plan V

## Phase 1 - refused before launch
Executor: deepseek-flash
Risk: low
Files: a.txt
Acceptance:
- `true`

## Phase 2 - fails
Executor: deepseek-flash
Risk: low
Files: b.txt
Acceptance:
- `test -s b.txt`

## Phase 3 - the planner's
Executor: planner
Risk: low
Files: c.txt
Acceptance:
- `test -s c.txt`
EOF
approve PLAN_V.md "$VR" || exit 1
$DP 1 --plan PLAN_V.md --via qwen --model fake/m --repo "$VR" > "$T/out.txt" 2>&1; RC1=$?; V1=$(nrid)
FAKE_FILE=b.txt FAKE_TAG=v2 $DP 2 --plan PLAN_V.md --via qwen --model fake/m --repo "$VR" > "$T/out.txt" 2>&1; V2=$(rid)
$DP --verdict "$V2" FAIL --cause EXECUTOR --note "the fixture's failure" --repo "$VR" > "$T/v2.txt" 2>&1
$DP --begin 3 --label planner --plan PLAN_V.md --repo "$VR" > "$T/out.txt" 2>&1; V3=$(bid); printf 'c\n' > "$VR/c.txt"
$DP --end "$V3" --repo "$VR" > "$T/v3.txt" 2>&1; $DP --verdict "$V3" PASS --repo "$VR" >> "$T/v3.txt" 2>&1
$DP --begin 3 --label planner --plan PLAN_V.md --repo "$VR" > "$T/out.txt" 2>&1; V4=$(bid)
[ $RC1 -eq 6 ] && [ -n "$V1" ] && [ -n "$V2" ] && [ -n "$V3" ] && [ -n "$V4" ] \
  || { echo "setup failed: V runs (exit $RC1; $V1 $V2 $V3 $V4)"; cat "$T/v2.txt" "$T/v3.txt" "$T/out.txt"; exit 1; }
$DP --phases --plan PLAN_V.md --repo "$VR" > "$T/out.txt" 2>&1
DW=$(sed -n 's/^phase \([^:]*\): \([A-Z][A-Z ]*[A-Z]\).*/\1=\2/p' "$T/out.txt" | tr '\n' ' ' | sed 's/ $//')
[ "$DW" = "1=NOT RUN 2=FAIL 3=OPEN" ] || { echo "setup failed: --phases says '$DW'"; cat "$T/out.txt"; exit 1; }
"$PY" -B "$T/concord/govern.py" view --repo "$VR" --out "$T/vview" > "$T/vview.txt" 2>&1 || { bad "V view failed"; cat "$T/vview.txt"; }
# STATES: N=data-state of each li.phase on the ticket's page; TRY1: the drawer and label of the refusal's flow node, as
# "drawer-try" or "no-try"; LABEL4: the open retry's flow node label
python3 -I - "$T/vview" "$V1" "$V4" > "$T/vv.txt" 2>&1 <<'PY'
import glob, html.parser, sys
out, v1, v4 = sys.argv[1], sys.argv[2], sys.argv[3]
class Page(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.phases, self.nodes, self.ids, self.stack = [], {}, {}, []
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "li" and "phase" in (a.get("class") or "").split():
            self.phases.append("%s=%s" % (a.get("data-phase"), a.get("data-state") or "-"))
        if tag == "a" and "node" in (a.get("class") or "").split() and a.get("data-run"):
            self.nodes[a["data-run"]] = (a.get("aria-label") or "", (a.get("href") or "").lstrip("#"))
        self.stack.append([a.get("id"), ""])
    def handle_endtag(self, tag):
        if self.stack:
            el = self.stack.pop()
            if el[0]:
                self.ids[el[0]] = el[1]
            if self.stack:
                self.stack[-1][1] += el[1]
    def handle_data(self, data):
        if self.stack:
            self.stack[-1][1] += data
task = (glob.glob(out + "/tasks/*/index.html") or [""])[0]
flow = (glob.glob(out + "/tasks/*/flow.html") or [""])[0]
p = Page()
for f in (task, flow):
    if f:
        p.feed(open(f, encoding="utf-8").read())
print("STATES " + " ".join(p.phases))
label1, drawer1 = p.nodes.get(v1, ("", ""))
print("TRY1 " + ("missing" if v1 not in p.nodes else "drawer-try" if "TRY" in p.ids.get(drawer1, "") or "try" in label1 else "no-try"))
print("LABEL4 " + p.nodes.get(v4, ("missing", ""))[0])
PY
[ "$(sed -n 's/^STATES //p' "$T/vv.txt")" = "$DW" ] && ok "V each phase's data-state is the dispatcher's word: NOT RUN, FAIL, OPEN" \
  || { bad "V phase states (dispatcher: $DW)"; cat "$T/vv.txt"; }
[ "$(sed -n 's/^TRY1 //p' "$T/vv.txt")" = no-try ] && ok "V the run refused before launch is drawn without a try number" \
  || { bad "V refusal's try number"; cat "$T/vv.txt"; }
sed -n 's/^LABEL4 //p' "$T/vv.txt" | grep -q "try 2" && ok "V the open retry of phase 3 is try 2" || { bad "V open retry's try number"; cat "$T/vv.txt"; }
fi

if sel W; then echo "== W. the decision control: the assignment tree, the control page, the impact preview, the write route, the decision page"
if ! python3 -I -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(1)' 2> /dev/null; then
  echo "  SKIP W: local port binding is refused here (a sandbox?); run this section outside it"
else
cat > "$T/h.py" <<'PY'
# The suite's browser: requests to govern.py serve (by default with the paired session's cookie and, for a write, the
# X-Concord-Govern header and the server's Origin), and queries on the HTML it answers.
import html.parser, http.client, json, os, sys, threading, time
T = os.environ["T"]
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


class El:
    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.parent, self.kids, self.parts = tag, attrs, parent, [], []

    def text(self):
        return "".join(p if isinstance(p, str) else p.text() for p in self.parts)

    def walk(self):
        yield self
        for k in self.kids:
            yield from k.walk()


class Parser(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = self.cur = El("#root", {}, None)

    def add(self, tag, attrs):
        el = El(tag, {k: "" if v is None else v for k, v in attrs}, self.cur)
        self.cur.kids.append(el)
        self.cur.parts.append(el)
        return el

    def handle_starttag(self, tag, attrs):
        el = self.add(tag, attrs)
        if tag not in VOID:
            self.cur = el

    def handle_startendtag(self, tag, attrs):
        self.add(tag, attrs)

    def handle_endtag(self, tag):
        n = self.cur
        while n is not self.root and n.tag != tag:
            n = n.parent
        if n is not self.root:
            self.cur = n.parent

    def handle_data(self, data):
        self.cur.parts.append(data)


def has(el, k, v):
    if k not in el.attrs:
        return False
    if v is None:
        return True
    return v in el.attrs[k].split() if k == "class" else el.attrs[k] == v


def parse(path):
    p = Parser()
    p.feed(open(path, encoding="utf-8", errors="replace").read())
    p.close()
    return p.root


def query(root, tag, filters):
    """The TAG elements below ROOT that match every filter, in document order: NAME (the attribute is present),
    NAME=VALUE (equal; for class, one of its classes) and ^NAME=VALUE or ^NAME (an ancestor matches)."""
    out = []
    for el in root.walk():
        if el.tag != tag:
            continue
        ok = True
        for f in filters:
            up, f = f.startswith("^"), f.lstrip("^")
            k, eq, v = f.partition("=")
            v = v if eq else None
            if up:
                a = el.parent
                while a is not None and not has(a, k, v):
                    a = a.parent
                ok = a is not None
            else:
                ok = has(el, k, v)
            if not ok:
                break
        if ok:
            out.append(el)
    return out


def request(port, method, path, opts):
    cookie = open(T + "/cookie").read().strip() if os.path.exists(T + "/cookie") else ""
    hdrs, body = {"Host": "127.0.0.1:%d" % port}, None
    origin, send_cookie, send_header = "http://127.0.0.1:%d" % port, True, True
    for o in opts:
        k, _, v = o.partition("=")
        if o == "nocookie":
            send_cookie = False
        elif o == "noheader":
            send_header = False
        elif k == "origin":
            origin = v
        elif k == "body":
            body = v.encode("utf-8")
    if send_cookie and cookie:
        hdrs["Cookie"] = cookie
    if method != "GET":
        hdrs["Origin"] = origin
        hdrs["Content-Type"] = "application/json"
        if send_header:
            hdrs["X-Concord-Govern"] = "1"
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    c.request(method, path, body=body, headers=hdrs)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, [(k.lower(), v) for k, v in r.getheaders()], data


cmd, a = sys.argv[1], sys.argv[2:]
if cmd == "pair":        # PORT CODE: redeem the pairing code; the session cookie goes to $T/cookie
    c = http.client.HTTPConnection("127.0.0.1", int(a[0]), timeout=60)
    c.request("GET", "/pair/" + a[1], headers={"Host": "127.0.0.1:" + a[0]})
    r = c.getresponse()
    r.read()
    open(T + "/cookie", "w").write((r.getheader("Set-Cookie") or "").split(";")[0])
    print(r.status)
elif cmd == "req":       # PORT METHOD PATH [nocookie] [noheader] [origin=O] [body=TEXT]: the status; body in $T/r.body
    try:
        status, headers, data = request(int(a[0]), a[1], a[2], a[3:])
    except OSError as exc:
        status, headers, data = 0, [], str(exc).encode()
    open(T + "/r.headers", "w").write(json.dumps(headers))
    open(T + "/r.body", "wb").write(data)
    print(status)
elif cmd == "hdr":       # NAME: that header of the last answer ("" when absent)
    print(" | ".join(v for k, v in json.load(open(T + "/r.headers")) if k == a[0].lower()))
elif cmd in ("q", "qm"):
    # q FILE TAG [FILTER...] OUT: one line per element: OUT is count (one line), text, or @NAME[,@NAME...] ("-" for an
    # absent one). qm FILE QUERY...: several q of one page in one process, for eval; each QUERY is one argument, the
    # words VAR TAG [FILTER...] OUT, and prints VAR='value': q's lines joined by newlines as $(...) keeps them, or for
    # VAR+ and VAR| each line followed by a space or a "|", as | tr '\n' ' ' and | tr '\n' '|' leave them.
    import shlex
    def lines(root, tag, filters, out):
        els = query(root, tag, filters)
        if out == "count":
            return [str(len(els))]
        if out == "text":
            return [" ".join(e.text().split()) for e in els]
        names = [n.lstrip("@") for n in out.split(",")]
        return [":".join(e.attrs.get(n, "-") for n in names) for e in els]
    if cmd == "q":
        print("\n".join(lines(parse(a[0]), a[1], a[2:-1], a[-1])))
    else:                # an unreadable page sets every VAR to "", as a failed q leaves $(...) empty
        try:
            root = parse(a[0])
        except (OSError, ValueError):
            root = None
        for spec in a[1:]:
            var, tag, *rest = spec.split()
            end = {"+": " ", "|": "|"}.get(var[-1])
            got = lines(root, tag, rest[:-1], rest[-1]) if root is not None else None
            value = "" if got is None else "".join(g + end for g in got or [""]) if end else "\n".join(got).rstrip("\n")
            print("%s=%s" % (var.rstrip("+|"), shlex.quote(value)))
elif cmd == "race":      # PORT PATH BODY1 BODY2 DIR: BODY1 is posted and pauses at the commit point (DIR/commit.ready),
    port, res = int(a[0]), {}    # then BODY2 is posted and reaches the commit lock (DIR/commit-lock.ready), then
                                 # DIR/commit.go; prints both statuses, in that order
    def post(n, body):
        try:
            res[n] = request(port, "POST", a[1], ["body=" + body])[0]
        except OSError:
            res[n] = 0
    first = threading.Thread(target=post, args=(1, a[2]))
    first.start()
    ready, k = os.path.join(a[4], "commit.ready"), 0
    while not os.path.exists(ready) and k < 100:
        time.sleep(0.1)
        k += 1
    if os.path.exists(ready):
        os.remove(ready)
    lock, k = os.path.join(a[4], "commit-lock.ready"), 0     # DIR/commit-lock.go exists: that point only signals
    if os.path.exists(lock):
        os.remove(lock)            # the first post's (or an earlier request's) mark
    second = threading.Thread(target=post, args=(2, a[3]))
    second.start()
    while not os.path.exists(lock) and k < 300:   # the second post is about to take the commit lock the first holds
        time.sleep(0.02)
        k += 1
    open(os.path.join(a[4], "commit.go"), "w").close()
    first.join(90)
    second.join(90)
    print(res.get(1, 0), res.get(2, 0))
PY
hp(){ python3 -I -B "$T/h.py" "$@"; }
wr(){ hp req "$PORT" "$@"; }
hq(){ hp q "$@"; }
# hqm FILE QUERY...: several hq of one page in one Python start; use as eval "$(hqm FILE 'VAR TAG FILTER... OUT' ...)"
hqm(){ hp qm "$@"; }
in_(){ case "$1" in *"$2"*) return 0;; esac; return 1; }
# tsum DIR...: one digest of every file and folder below DIR (path, size, mtime, bytes): equal digests, nothing written
tsum(){ python3 -I -B - "$@" <<'PY'
import hashlib, os, sys
h = hashlib.sha256()
for top in sys.argv[1:]:
    for d, dirs, files in os.walk(top):
        dirs.sort()
        h.update(("%s/ %d\n" % (d, os.lstat(d).st_mtime_ns)).encode())
        for f in sorted(files):
            p = os.path.join(d, f)
            st = os.lstat(p)
            h.update(("%s %d %d\n" % (p, st.st_size, st.st_mtime_ns)).encode())
            if os.path.isfile(p) and not os.path.islink(p):
                h.update(open(p, "rb").read())
print(h.hexdigest())
PY
}
# srv NAME [VAR=VALUE...]: govern.py serve on the main repository's records, in the background, then paired; sets SPID,
# PORT and CODE
srv(){ local name=$1 k=0; shift
  env "$@" "$PY" "$T/concord/govern.py" serve --repo "$M" --port 0 --poll 0.2 --probe 1 > "$T/srv.$name.out" 2> "$T/srv.$name.err" & SPID=$!
  while ! grep -q 'pairing URL' "$T/srv.$name.out" 2> /dev/null && kill -0 $SPID 2> /dev/null && [ $k -lt 600 ]; do sleep 0.1; k=$((k+1)); done
  PORT=$(sed -n 's|.* at http://127\.0\.0\.1:\([0-9][0-9]*\)/$|\1|p' "$T/srv.$name.out" | head -1)
  CODE=$(sed -n 's|.*pairing URL.*/pair/\([^ ]*\)$|\1|p' "$T/srv.$name.out" | head -1)
  [ -n "$PORT" ] && [ -n "$CODE" ] && [ "$(hp pair "$PORT" "$CODE")" = 303 ]; }
# bod KIND ASSIGNMENT TEXT [JSON FIELDS]: a body the control page sends; cbod SEQ KEY [JSON FIELDS]: the commit of the
# amend of a2 to the owner's words
bod(){ printf '{"kind": "%s", "assignment": "%s", "text": "%s"%s}' "$1" "$2" "$3" "${4:+, $4}"; }
cbod(){ bod amend a2 "$WORDS" "\"expected_seq\": $1, \"key\": \"$2\"${3:+, $3}"; }
nrec(){ if [ -f "$DECF" ]; then jl "$DECF" "len([r for r in m if r.get('task') == '$TK'])"; else echo 0; fi; }
latest(){ if [ -f "$DECF" ]; then jl "$DECF" "max([r['seq'] for r in m if r.get('task') == '$TK' and type(r.get('seq')) is int] or [0])"; else echo 0; fi; }
WORDS='use blue <script>alert(1)</script>'
# The fixture: a1 the root (planner), a2 the first child (a PASS run that wrote c1.txt), a3 the second child (ended),
# a4 the grandchild under a2 (aborted); a recorded estimate; and an ungoverned ticket TU with one run.
ticket TW; W="$M/.claude/worktrees/TW"; TK=$(gpy "$W" 'print(task)')
gw(){ local ph=$1; shift; $DP --begin "$ph" --plan PLAN_G.md --repo "$W" "$@" > "$T/out.txt" 2>&1; }
gw 1 --label planner && $DP --abort "$(bid)" --repo "$W" > /dev/null 2>&1
gw 2 --label implementer --parent a1; R2=$(bid); printf 'red\n' > "$W/c1.txt"
$DP --end "$R2" --repo "$W" > /dev/null 2>&1; $DP --verdict "$R2" PASS --repo "$W" > /dev/null 2>&1
gw 3 --label planner --parent a1; R3=$(bid); printf 'red\n' > "$W/c2.txt"; $DP --end "$R3" --repo "$W" > /dev/null 2>&1
gw 4 --label implementer --parent a2 && $DP --abort "$(bid)" --repo "$W" > /dev/null 2>&1
$DP --estimate --plan PLAN_G.md --repo "$W" > "$T/est.txt" 2>&1
EST=$(js "$RUNS/drift.json" "format(float(m['tickets']['$TK']['estimate']), 'g')"); case "$EST" in ''|*[!0-9.e+-]*) EST="";; esac
WF=$(js "$RUNS/$R2/meta.json" "' '.join(sorted(set((m.get('changed') or []) + (m.get('created') or []) + (m.get('deleted') or []))))")
EXPW=""; for f in $WF; do EXPW="$EXPW$R2:$f "; done
[ "$(js "$RUNS/$R2/meta.json" "m.get('verdict')")" = PASS ] && [ -n "$WF" ] && [ -n "$EST" ] \
  || { echo "setup failed: section W's fixture (verdict of $R2, its files '$WF', the estimate '$EST')"; tail -3 "$T/est.txt"; exit 1; }
$WT new TU --repo "$M" --no-fetch --base main > "$T/wt.TU.txt" 2>&1 || { echo "setup failed: wt.py new TU"; cat "$T/wt.TU.txt"; exit 1; }
WU="$M/.claude/worktrees/TU"; plan_g "$WU"; perl -ni -e 'print unless /^Governance: on$/' "$WU/PLAN_G.md"
approve PLAN_G.md "$WU" || exit 1; TKU=$(gpy "$WU" 'print(task)')
$DP --begin 1 --label planner --plan PLAN_G.md --repo "$WU" > "$T/out.txt" 2>&1; $DP --abort "$(bid)" --repo "$WU" > /dev/null 2>&1
srv w1 || { echo "setup failed: govern.py serve"; cat "$T/srv.w1.err"; exit 1; }

TS=$(wr GET "/tasks/$TK/index.html")
eval "$(hqm "$T/r.body" 'TREE+ li class=assignment @data-assignment,@data-parent,@data-revision' 'LINK a href=decide/a2 count')"
DS=$(wr GET "/tasks/$TK/decide/a2")
eval "$(hqm "$T/r.body" 'OPTS+ option ^id=assignment @value' 'SELD option ^id=assignment selected @value' 'CHAN p class=channel text' \
  'SCR+ script @src' 'FORM form id=decide @data-preview,@data-commit' 'CBD button id=commit-btn disabled count' 'BAN p class=live text')"
JS=$(wr GET /assets/decide.js); JST=$(hp hdr content-type)
SINKS=$(grep -c -E 'innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(|new Function' "$T/r.body")
WH=$(grep -c 'X-Concord-Govern' "$T/r.body")
wr GET "/tasks/$TKU/index.html" > /dev/null; UA=$(hq "$T/r.body" section class=assignments count)
UD=$(wr GET "/tasks/$TKU/decide"); UP=$(wr POST "/tasks/$TKU/decisions/preview" "body=$(bod amend a1 x)")
[ "$TS" = 200 ] && [ "$TREE" = "a1:-:0 a2:a1:0 a4:a2:0 a3:a1:0 " ] && [ "$LINK" -ge 1 ] 2> /dev/null && [ "$DS" = 200 ] \
  && [ "$OPTS" = "a1 a2 a3 a4 " ] && [ "$SELD" = a2 ] && in_ "$CHAN" advisory && in_ "$CHAN" "no enforced approval exists" \
  && [ "$SCR" = "/assets/decide.js " ] && [ "$FORM" = "/tasks/$TK/decisions/preview:/tasks/$TK/decisions" ] && [ "$CBD" = 1 ] \
  && in_ "$BAN" "does not update itself" && ! in_ "$BAN" "updates itself every" \
  && [ "$JS" = 200 ] && in_ "$JST" text/javascript && [ "$SINKS" = 0 ] && [ "$WH" -ge 1 ] 2> /dev/null \
  && [ "$UA" = 0 ] && [ "$UD $UP" = "404 404" ] \
  && ok "W1. the control only where decisions can be taken: the task page's assignment tree (a2 and a3 under a1, a4 under a2, each at revision 0) links each assignment to the control page, which offers every assignment, names the advisory channel and its reason, says it does not update itself, and loads only decide.js (no HTML sinks); an ungoverned task has neither (404)" \
  || bad "W1 control: page $TS tree '$TREE' link $LINK / decide $DS options '$OPTS' selected '$SELD' channel '$CHAN' scripts '$SCR' form '$FORM' commit disabled $CBD banner '$BAN' / script $JS '$JST' sinks $SINKS header $WH / ungoverned: section $UA decide $UD preview $UP"

SUM0=$(tsum "$RUNS" "$W")
PS=$(wr POST "/tasks/$TK/decisions/preview" "body=$(bod amend a2 "$WORDS")"); P="$T/pv.html"; cp "$T/r.body" "$P"
eval "$(hqm "$P" 'PV section id=preview @data-ready,@data-expected-seq' 'KEY section id=preview @data-key' \
  'AF+ li class=affected @data-assignment,@data-revision-now,@data-revision-after' 'IND+ li class=independent @data-assignment' \
  'RA2+ li class=run ^data-assignment=a2 @data-run' 'RCK+ li class=recheck @data-run' 'CRD+ li class=credited @data-run' \
  'WRT+ li class=written @data-run,@data-file' 'EXT p class=external @data-recorded' 'GATE p class=gate @data-gate' \
  'ETA p class=eta @data-estimate' 'REDO+ li class=redo @data-phase,@data-minutes' 'PCH p class=channel text' \
  'WQ blockquote class=words text' 'PSC script count')"
SUM1=$(tsum "$RUNS" "$W")
[ "$PS" = 200 ] && [ "$PV" = "yes:0" ] && [ ${#KEY} = 32 ] && [ -z "$(printf '%s' "$KEY" | tr -d '0-9a-f')" ] \
  && [ "$AF" = "a2:0:1 a4:0:1 " ] && [ "$IND" = "a1 a3 " ] && [ "$RA2" = "$R2 " ] && [ "$RCK" = "$R2 " ] && [ "$CRD" = "$R2 " ] \
  && [ "$WRT" = "$EXPW" ] && [ "$EXT" = no ] && [ "$GATE" = unchanged ] && [ "$ETA" = "$EST" ] && [ "$REDO" = "2: " ] \
  && in_ "$PCH" advisory && [ "$WQ" = "$WORDS" ] && [ "$PSC" = 0 ] && [ "$SUM1" = "$SUM0" ] \
  && ok "W2. the impact preview, derived by the server, records nothing: the amend of a2 governs a2 and the grandchild a4 (revision 0 to 1), a1 and a3 continue; a2's PASS run is evidence to check again and a run already credited, with the files it wrote; external actions are not recorded; no approved phase text changes; the recorded estimate and phase 2 to pass again; the advisory channel; a fresh key and the sequence it saw; the owner's words, <script> included, as text" \
  || bad "W2 preview $PS: ready:seq '$PV' key '$KEY' affected '$AF' independent '$IND' runs of a2 '$RA2' recheck '$RCK' credited '$CRD' written '$WRT' (want '$EXPW') external '$EXT' gate '$GATE' estimate '$ETA' (want '$EST') redo '$REDO' channel '$PCH' words '$WQ' scripts $PSC; records unchanged: $([ "$SUM1" = "$SUM0" ] && echo yes || echo no)"

PS3=$(wr POST "/tasks/$TK/decisions/preview" "body=$(bod amend a2 'use blue' '"scope": {"files": ["../outside.txt"]}')"); cp "$T/r.body" "$T/pv3.html"
eval "$(hqm "$T/pv3.html" 'WR3+ li class=will-refuse @data-code' 'G3 p class=gate @data-gate' 'RY3 section id=preview @data-ready')"
SUM2=$(tsum "$RUNS" "$W")
[ "$PS3" = 200 ] && [ "$WR3" = "widens " ] && [ "$G3" = new-revision ] && [ "$RY3" = yes ] && [ "$SUM2" = "$SUM0" ] \
  && ok "W3. the preview names what the backend will refuse before the commit: an amend whose files leave the plan's is a refusal (widens) whose gate cost is a new plan revision; nothing is recorded" \
  || bad "W3 widening preview $PS3: refusals '$WR3' gate '$G3' ready '$RY3'; records unchanged: $([ "$SUM2" = "$SUM0" ] && echo yes || echo no)"

G0=$(wr POST "/tasks/$TK/decisions" noheader "body=$(cbod 0 g0)")
G1=$(wr POST "/tasks/$TK/decisions" "origin=http://attacker.example" "body=$(cbod 0 g1)")
G2=$(wr POST "/tasks/$TK/decisions" nocookie "body=$(cbod 0 g2)")
GP=$(wr GET "/tasks/$TK/decisions"); GA=$(hp hdr allow)
[ "$G0 $G1 $G2" = "403 403 403" ] && [ "$GP $GA" = "405 POST" ] && [ "$(nrec)" = 0 ] \
  && ok "W4. the decision route refuses a write without the X-Concord-Govern header, from a foreign Origin, or without the paired session (403), answers a GET with 405 (Allow: POST), and records nothing" \
  || bad "W4 write gate: $G0 $G1 $G2, GET $GP '$GA', records $(nrec)"

X1=$(wr POST "/tasks/$TK/decisions" "body=$(cbod 0 "$KEY" '"affected": ["a2"]')")
X2=$(wr POST "/tasks/$TK/decisions" "body=$(cbod 0 "$KEY" '"source": "owner-page"')")
X3=$(wr POST "/tasks/$TK/decisions" "body=[1, 2]")
X4=$(wr POST "/tasks/$TK/decisions" "body=$(bod hold a2 stop "\"release_condition\": \"phase:$(printf '%05000d' 0 | tr 0 9)\", \"expected_seq\": 0, \"key\": \"x4\"")")
X5=$(wr POST "/tasks/$TK/decisions" "body=$(bod amend a2 'use \ud800 green' '"expected_seq": 0, "key": "x5"')"); N0=$(nrec)
C1=$(wr POST "/tasks/$TK/decisions" "body=$(cbod 0 "$KEY")"); LOC=$(hp hdr location); cp "$T/r.body" "$T/c1.json"
kill -9 "$SPID" 2> /dev/null; wait "$SPID" 2> /dev/null           # the server dies right after the commit
D1=$(js "$T/c1.json" "m['decision']['id']")
CJ=$(js "$T/c1.json" "(m['status'], m['decision']['seq'], m['decision']['affected'], m['decision']['source'], m['decision']['key'] == '$KEY', m['link'])")
TXT=$(if [ -f "$DECF" ]; then jl "$DECF" "[r['text'] for r in m if r.get('task') == '$TK']"; fi)
[ "$X1 $X2 $X3 $X4 $X5" = "400 400 400 400 400" ] && [ "$N0" = 0 ] && [ "$C1" = 201 ] && [ "$LOC" = "/tasks/$TK/decisions/$D1" ] \
  && [ "$CJ" = "('committed', 1, ['a2', 'a4'], 'owner-page', True, '/tasks/$TK/decisions/$D1')" ] && [ "$TXT" = "['$WORDS']" ] \
  && ok "W5. a commit through the route: 201 with the decision's Location, the affected assignments derived by the server (a2 and the grandchild a4), source owner-page, the preview's key, the owner's exact words; a body that sends affected or source, is not a JSON object, names a release phase too long to read, or holds a lone surrogate in its text, gets 400 and records nothing" \
  || bad "W5 commit: bad bodies $X1 $X2 $X3 $X4 $X5 (records $N0), commit $C1 location '$LOC' result $CJ texts $TXT"

mkdir -p "$T/pw" && : > "$T/pw/commit-lock.go"      # commit-lock only marks a request about to take the commit lock
srv w2 "CONCORD_TEST_PAUSE=commit,commit-lock:$T/pw" || { echo "setup failed: govern.py serve after the restart"; cat "$T/srv.w2.err"; exit 1; }
R1S=$(wr POST "/tasks/$TK/decisions" "body=$(cbod 0 "$KEY")"); DUP=$(js "$T/r.body" "(m['status'], m['decision']['id'], m['decision']['seq'])")
ST1=$(wr POST "/tasks/$TK/decisions" "body=$(cbod 0 k-late)"); STL=$(js "$T/r.body" "(m['status'], m['latest_seq'], [d['id'] for d in m['decisions']])")
SEQS=$(if [ -f "$DECF" ]; then jl "$DECF" "[r.get('seq') for r in m if r.get('task') == '$TK']"; fi)
[ "$R1S" = 200 ] && [ "$DUP" = "('duplicate', '$D1', 1)" ] && [ "$ST1" = 409 ] && [ "$STL" = "('stale', 1, ['$D1'])" ] && [ "$SEQS" = "[1]" ] \
  && ok "W6. after a restart right after the commit: one decision and one sequence advance; the retry with the same key gets the original result (200, duplicate), and a submission against the old sequence gets 409 with the current decisions; neither records anything" \
  || bad "W6 after the restart: retry $R1S $DUP, stale $ST1 $STL, sequences $SEQS"

LS=$(latest)
RACE=$(hp race "$PORT" "/tasks/$TK/decisions" "$(bod amend a3 'use green' "\"expected_seq\": $LS, \"key\": \"r1\"")" \
  "$(bod amend a3 'use green' "\"expected_seq\": $LS, \"key\": \"r2\"")" "$T/pw")
NEXT=$(if [ -f "$DECF" ]; then jl "$DECF" "len([r for r in m if r.get('task') == '$TK' and r.get('seq') == $((LS + 1))])"; fi)
[ "$RACE" = "201 409" ] && [ "$NEXT" = 1 ] \
  && ok "W7. two commits at once in one server, the first held inside the decision lock: it commits, the second finds the sequence moved (409); one record takes the next sequence" \
  || bad "W7 two commits at once: statuses '$RACE' (want '201 409'), records at sequence $((LS + 1)): $NEXT"

FAKE_FILE=c1.txt FAKE_TAG=w8 $DP 2 --plan PLAN_G.md --via qwen --model fake/m --no-baseline --repo "$W" > "$T/out.txt" 2>&1; RW=$(rid)
DPS=$(wr GET "/tasks/$TK/decisions/$D1"); DPG="$T/dp.html"; cp "$T/r.body" "$DPG"
eval "$(hqm "$DPG" 'SA2| li class=state data-assignment=a2 @data-state' 'SA4| li class=state data-assignment=a4 @data-state' \
  'DCH span class=v ^data-fact=channel text' 'DTX span class=v ^data-fact=text text' 'DSC+ script @src')"
[ "$DPS" = 200 ] && [ -n "$RW" ] && in_ "$SA2" "recorded|" && in_ "$SA2" "prepared|" && in_ "$SA2" "opened|" && in_ "$SA2" "started|" \
  && in_ "$SA2" "not observable|" && ! in_ "$SA2" worker-acknowledged && [ "$SA4" = "recorded|" ] \
  && [ "$DCH" = "advisory (no enforced approval exists)" ] && [ "$DTX" = "$WORDS" ] && [ "$DSC" = "/assets/live.js " ] \
  && ok "W8. the decision page shows each instruction state from its own evidence: a2's replacement (a qwen run) recorded, prepared, opened and started, its acknowledgement not observable and never claimed; a4 recorded only; the channel advisory with its reason; the owner's words, <script> included, as text" \
  || bad "W8 decision page $DPS (replacement $RW): a2 '$SA2' a4 '$SA4' channel '$DCH' text '$DTX' scripts '$DSC'"

FAKE_FILE=c2.txt FAKE_TAG=w10 FAKE_BLOCKED='Which colour wins?' $DP 3 --plan PLAN_G.md --via qwen --model fake/m --no-baseline --repo "$W" > "$T/out.txt" 2>&1; RQ=$(rid)
# The server reads the records every 0.2 s and stamps "observed" before each read: wait for a read that began after
# the dispatch returned, so the page shows the blocked run's close (at most 10 s)
TA=$("$PY" -c 'import time; print(time.time())'); k=0
until { [ "$(wr GET /state)" = 200 ] && [ "$(js "$T/r.body" "m['observed'] >= $TA")" = True ]; } || [ $k -ge 100 ]; do sleep 0.1; k=$((k+1)); done
FS=$(wr GET "/tasks/$TK/flow.html"); FP="$T/flow.html"; cp "$T/r.body" "$FP"
FSC=$(hq "$FP" script @src | tr '\n' ' '); LB=$(hq "$FP" span class=live-badge count); SUP=$(hq "$FP" a "data-node=run-$R2" @data-state)
DEC=$(hq "$FP" a data-kind=decision @data-decision | tr '\n' ' '); ASK=$(hq "$FP" a "data-node=ask-$RQ" @data-state,@data-ask)
FRM=$(hq "$FP" form class=answer "^id=d-ask-$RQ" @data-assignment,@data-kind,@data-preview,@data-commit)
TXA=$(hq "$FP" textarea "^id=d-ask-$RQ" text); TOT=$(hq "$FP" form class=answer count)
WY=$(wr GET "/tasks/$TK/why-ask-$RQ.html"); SELN=$(hq "$T/r.body" a class=sel @data-node); NOPE=$(wr GET "/tasks/$TK/why-nope.html")
[ "$FS" = 200 ] && [ -n "$RQ" ] && [ "$FSC" = "/assets/live.js " ] && [ "$LB" = 1 ] && [ "$SUP" = superseded ] && in_ " $DEC" " $D1" \
  && [ "$ASK" = "needs:Which colour wins?" ] && [ "$FRM" = "a3:amend:/tasks/$TK/decisions/preview:/tasks/$TK/decisions" ] \
  && [ -z "$TXA" ] && [ "$TOT" = 1 ] && [ "$WY" = 200 ] && [ "$SELN" = "ask-$RQ" ] && [ "$NOPE" = 404 ] \
  && ok "W10. the live flow page: the LIVE badge and live.js only; a2's PASS superseded by the amend, which is drawn; an executor's BLOCKED question is the one open ask, its drawer holding an empty answer form that amends its assignment through the decision routes; a lens page marks its node; an unknown node is 404" \
  || bad "W10 flow page $FS (blocked run '$RQ'): scripts '$FSC' badge $LB superseded '$SUP' decisions '$DEC' ask '$ASK' form '$FRM' textarea '$TXA' forms $TOT / lens $WY sel '$SELN' / unknown $NOPE"

LS=$(latest)
HS=$(wr POST "/tasks/$TK/decisions" "body=$(bod hold a1 'owner stop' "\"release_condition\": \"owner\", \"expected_seq\": $LS, \"key\": \"h1\"")")
DH=$(js "$T/r.body" "m['decision']['id']")
RLS=$(wr POST "/tasks/$TK/decisions" "body=$(bod release a1 'go on' "\"hold\": \"$DH\", \"expected_seq\": $((LS + 1)), \"key\": \"h2\"")")
RLJ=$(js "$T/r.body" "(m['status'], m['decision']['kind'], m['decision']['request_kind'], m['decision']['seq'], m['decision'].get('hold'))")
wr GET "/tasks/$TK/index.html" > /dev/null; HELD=$(hq "$T/r.body" span class=hold "data-hold=$DH" count)
[ "$HS" = 201 ] && [ "$RLS" = 422 ] && [ "$RLJ" = "('refused', 'refusal', 'release', None, '$DH')" ] && [ "$HELD" = 4 ] \
  && ok "W9. a release through the route names its hold: an owner hold's release is refused (422) and recorded with no sequence, and the task page still shows the hold on a1 and on every assignment below it" \
  || bad "W9 release: hold $HS ($DH), release $RLS $RLJ, assignments shown held: $HELD"
kill -9 "$SPID" 2> /dev/null; wait "$SPID" 2> /dev/null
fi
fi

echo
echo "passed $pass, failed $fail"
[ "$fail" -eq 0 ]
