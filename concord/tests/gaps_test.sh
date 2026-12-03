#!/bin/bash
# concord.py plan-gap loop (PLAN_kit-plangap, lean revision 2026-10-23): the verdict cause rules (A: --cause is for
# FAIL verdicts only, SPEC_GAP is not a cause, FAIL BLOCKED is stored), the EXECUTOR BLOCKED report line (B), one
# BLOCKED per phase (C), sub-phase ids N.k (D) and the review packet of a sub-phase run (E).
# Zero model tokens, offline, fake HOME, fake qwen executor and reviewer.
# Run: bash ~/.claude/concord/tests/gaps_test.sh [A-E]...   (no letter = every letter; exit 0 = every selected check passed).
. "$(dirname "$0")/lib.sh"; sections "A B C D E" "$@"; fixture
# newrepo NAME: a fresh repository at $T/NAME (R and RUNS point at it)
newrepo(){ R="$T/$1"; RUNS="$R/.git/concord"; rm -rf "${R:?}"; mkdir -p "$R" && ( cd "$R" && git init -q && printf 'x = 1\n' > a.py && printf 'a = 1\nb = 2\n' > b.py && printf 'seed\n' > big.txt \
  && printf '.claude/\n' > .gitignore && git add -A && git commit -qm init ) || setup_failed "$1"; }
# run PHASE PLAN [args]: one fake executor run (FA = its shell actions, default: append to a.py); output in out.txt
run(){ local ph=$1 pl=$2; shift 2
  FAKE_ACTIONS="${FA:-echo '# r' >> a.py}" $DP "$ph" --plan "$pl" --via qwen --model fake/m --no-baseline --repo "$R" "$@" > "$T/out.txt" 2>&1; }
verdict(){ $DP --verdict "$@" --repo "$R" > "$T/out.txt" 2>&1; }
flash(){ $DP --review "$1" --via qwen --model fake/m --repo "$R" > "$T/rev.txt" 2>&1; }
# phase N [extra field lines]: a minimal phase on a.py whose acceptance fails before the change
phase(){ printf '## Phase %s - p%s\nExecutor: deepseek-flash\n%bFiles: a.py\nAcceptance:\n- `grep -q NEVER a.py`\n\n' "$1" "$1" "${2:-Risk: low\n}"; }
# oldrun RUN PHASE VERDICT CAUSE: a hand-written reported run of 2000 of PLAN_S.md (an empty PHASE, VERDICT or CAUSE is null):
# no command writes a run of an earlier time, or one without a phase
oldrun(){ mkdir -p "$RUNS/$1"; printf 'DELEGATE RESULT %s\n' "$1" > "$RUNS/$1/report.md"; python3 -I -c 'import json, sys
out, repo, run_id, phase, verdict, cause = sys.argv[1:]
json.dump({"run_id": run_id, "repo": repo, "plan": "PLAN_S.md", "kind": "run", "executor": "qwen", "model": "m", "started": 946684800.0,
           "phase": int(phase) if phase else None, "verdict": verdict or None, "cause": cause or None}, open(out, "w"))' "$RUNS/$1/meta.json" "$R" "$@"; }
rline(){ sed -n "${2}p" "$RUNS/$1/report.md" 2> /dev/null; }
# idx RUN FIELD: the field of the run's last row in the cross-repo index, as a Python list
idx(){ python3 -I -c 'import json, sys
rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
print([r.get(sys.argv[3]) for r in rows if r.get("run_id") == sys.argv[2]][-1:])' "$T/concord/runs.jsonl" "$1" "$2" 2>&1; }
lint(){ $DP --lint "$1" --dry-run --via qwen --model fake/m --plan "$2" --repo "$R" > "$T/out.txt" 2>&1; }
# lastp PATTERN: prompt.txt of the newest run directory whose name contains PATTERN
lastp(){ cat "$(ls -td "$RUNS"/*"$1"* 2> /dev/null | head -1)/prompt.txt" 2> /dev/null; }
packet(){ $DP --review "$1" --packet --repo "$R" > "$T/out.txt" 2>&1; cat "$(pkt)" > "$T/pk.txt" 2> /dev/null; }
pk(){ grep -F -- "$1" "$T/pk.txt" > /dev/null; }

if sel A; then echo "== A. verdict causes: FAIL verdicts only, no SPEC_GAP, BLOCKED stored"
newrepo a; phase 1 > "$R/PLAN_A.md"; approve PLAN_A.md "$R"
run 1 PLAN_A.md; A1=$(rid); [ -n "$A1" ] || setup_failed "a run" "$T/out.txt"
verdict "$A1" PASS --cause EXECUTOR; RC=$?
[ $RC -eq 2 ] && [ "$(meta "$A1" verdict)" = None ] && ok "A.1 a PASS with a --cause is refused (exit 2), no verdict recorded" || { bad "A.1 rc=$RC"; tail -3 "$T/out.txt"; }
verdict "$A1" FAIL --cause SPEC_GAP; RC=$?
[ $RC -eq 2 ] && [ "$(meta "$A1" verdict)" = None ] && ok "A.2 SPEC_GAP is no cause (exit 2)" || { bad "A.2 rc=$RC"; tail -3 "$T/out.txt"; }
verdict "$A1" FAIL --cause BLOCKED; RC=$?
[ $RC -eq 0 ] && [ "$(meta "$A1" cause)" = BLOCKED ] && [ "$(idx "$A1" cause)" = "['BLOCKED']" ] \
  && ok "A.3 FAIL --cause BLOCKED stored in meta.json and the index" || { bad "A.3 rc=$RC"; tail -3 "$T/out.txt"; }
fi

if sel B; then echo "== B. the EXECUTOR BLOCKED report line"
newrepo b; { phase 1; phase 2; } > "$R/PLAN_B.md"; approve PLAN_B.md "$R"
Q='1. Should parse() strip a BOM or reject it?'
# brun CONTENT: one phase-1 run whose executor log is CONTENT (printf %b); BR = its run id. Runs check what only the
# report shows: its line 2 (B.1), the ANSI codes it strips from the log before the parse (B.3), no line when the parse finds
# no BLOCKED status (B.4) and the order of its lines (B.10). asks N QUESTION: line N of the report asks it.
asks(){ case "$(rline "$BR" "$1")" in "EXECUTOR BLOCKED: $2"*) return 0;; esac; return 1; }
brun(){ printf '%b' "$1" > "$T/blog.txt"; FA="echo '# r' >> a.py; cat '$T/blog.txt'" run 1 PLAN_B.md; BR=$(rid); }
noblk(){ [ -n "$BR" ] && [ -f "$RUNS/$BR/report.md" ] && ! grep -q '^EXECUTOR BLOCKED' "$RUNS/$BR/report.md"; }
# The other cases are the parse alone: executor_blocked() of the dispatcher under test, the function the report line
# shows, over each case's log (printf %b, the bytes a run's log would hold), all in one Python start.
# bq CASE CONTENT: queue a log; blocked CASE TEXT: the parse of that log found the question TEXT ("None": no BLOCKED status)
bq(){ printf '%b' "$2" > "$T/bq-$1.log"; }
blocked(){ grep -qxF -- "$1 $2" "$T/bq.out"; }
Y=$(printf 'y%.0s' $(seq 1 400))
bq B2 "**STATUS:** BLOCKED\n**QUESTIONS:** which file?\n"; bq B5 "STATUS: BLOCKED | waiting\n"
bq B6 "STATUS: BLOCKED\nQUESTIONS: x\nSTATUS: PASS\n"; bq B7 "STATUS: BLOCKED\nQUESTIONS:\n1. first part\n2. second part\n\nFILES: a.py\n"
bq B8 "STATUS: BLOCKED\nQUESTIONS: $Y\n"; bq B9a "STATUS: BLOCKED\n"; bq B9b "STATUS: BLOCKED\nQUESTIONS: None.\n"
bq B12 "a\rb\rQUESTIONS: STALE\nSTATUS: BLOCKED\nQUESTIONS: real\n"
pkg "$T"/bq-*.log > "$T/bq.out" 2>&1 <<'PY'
import sys
from concordlib.executors import executor_blocked
for f in sys.argv[1:]:
    print(f.rsplit("/bq-", 1)[1][:-len(".log")], executor_blocked(open(f, "rb").read().decode("utf-8", "replace")))
PY
brun "work done\nSTATUS: BLOCKED\nQUESTIONS: $Q\nFILES: a.py\n"
asks 2 "$Q" && ok "B.1 report line 2 names the question" || { bad "B.1"; rline "$BR" 2; }
blocked B2 "which file?" && ok "B.2 markdown-decorated STATUS and QUESTIONS" || { bad "B.2"; grep "^B2 " "$T/bq.out"; }
brun "\033[1mSTATUS: BLOCKED - need a decision\033[0m\nQUESTIONS: q3\n"
asks 2 q3 && ok "B.3 ANSI colour and text after BLOCKED" || { bad "B.3"; rline "$BR" 2; }
brun "STATUS: PASS | FAIL | BLOCKED\n"; noblk && ok "B.4 the contract's template line is not a status" || bad "B.4"
blocked B5 None && ok "B.5 a pipe right after BLOCKED is not a status" || { bad "B.5"; grep "^B5 " "$T/bq.out"; }
blocked B6 None && ok "B.6 a later STATUS PASS wins" || { bad "B.6"; grep "^B6 " "$T/bq.out"; }
blocked B7 "1. first part 2. second part" && ok "B.7 continuation lines after an empty QUESTIONS" || { bad "B.7"; grep "^B7 " "$T/bq.out"; }
blocked B8 "${Y:0:297}..." && ok "B.8 a question over 300 characters is cut" || { bad "B.8"; grep "^B8 " "$T/bq.out" | cut -c1-80; }
blocked B9a "(no question given)" && blocked B9b "(no question given)" && ok "B.9 no question / None. -> (no question given)" \
  || { bad "B.9"; grep "^B9" "$T/bq.out"; }
brun "usage limit exceeded\nSTATUS: BLOCKED\nQUESTIONS: q\n"
rline "$BR" 2 | grep -q "^PROVIDER LIMIT: " && asks 3 q && ok "B.10 a provider refusal line sits above the BLOCKED line" || { bad "B.10"; rline "$BR" 2,3; }
blocked B12 real && ok "B.12 a bare carriage return before STATUS does not shift the question" || { bad "B.12"; grep "^B12 " "$T/bq.out"; }
fi

if sel C; then echo "== C. one BLOCKED per phase"
newrepo c; { phase 1; phase 2; } > "$R/PLAN_S.md"; approve PLAN_S.md "$R"
run 1 PLAN_S.md; C1=$(rid)
verdict "$C1" FAIL --cause BLOCKED; R1=$?; verdict "$C1" FAIL --cause BLOCKED; R2=$?
[ $R1 -eq 0 ] && [ $R2 -eq 0 ] && ok "C.1 a first BLOCKED is recorded, and re-recording it is accepted" || { bad "C.1 rc=$R1/$R2"; tail -3 "$T/out.txt"; }
run 1 PLAN_S.md; C2=$(rid)
verdict "$C2" FAIL --cause BLOCKED; RC=$?
[ $RC -eq 2 ] && has "$C1" && has "PLAN_GAP" && [ "$(meta "$C2" verdict)" = None ] \
  && ok "C.3 a second BLOCKED is refused: the first run and the cause to record instead are named" || { bad "C.3 rc=$RC"; tail -3 "$T/out.txt"; }
run 2 PLAN_S.md; verdict "$(rid)" FAIL --cause BLOCKED; RC=$?
[ $RC -eq 0 ] && ok "C.4 BLOCKED on another phase is accepted" || { bad "C.4 rc=$RC"; tail -3 "$T/out.txt"; }
oldrun 20000101-000000-x-p1 1 FAIL BLOCKED
verdict "$C2" FAIL --cause BLOCKED; RC=$?
[ $RC -eq 2 ] && has "20000101-000000-x-p1" && ! has "$C1" && ok "C.5 the oldest earlier BLOCKED run is named" || { bad "C.5 rc=$RC"; tail -3 "$T/out.txt"; }
oldrun 20000101-000001-x-p0 "" "" ""
verdict 20000101-000001-x-p0 FAIL --cause BLOCKED; RC=$?
[ $RC -eq 0 ] && ok "C.6 a run without a phase records FAIL BLOCKED" || { bad "C.6 rc=$RC"; tail -3 "$T/out.txt"; }
fi

if sel D; then echo "== D. sub-phase ids N.k"
newrepo d       # the headings that start and end a phase: layer1_test.py
{ phase 2; printf 'NOTE_TWO\n\n'; phase 2.1 'Risk: low\nPurpose: SUB_ONE\n'; phase 2.10 'Risk: low\nPurpose: TEN_TEXT\n'
  printf '## Phase 2.0 - not a phase\nBOGUS_TEXT\n\n'; phase 03; printf '## Phase 13b - not a phase either\n'; } > "$R/PLAN_D.md"
approve PLAN_D.md "$R" 2
run 2.1 PLAN_D.md --dry-run; RC=$?; DD="$(ls -td "$RUNS"/*-dry-* 2> /dev/null | head -1)"
[ $RC -eq 0 ] && case "$DD" in *-p2.1) true;; *) false;; esac && grep -q SUB_ONE "$DD/prompt.txt" && ! grep -qE "NOTE_TWO|TEN_TEXT" "$DD/prompt.txt" \
  && ok "D.1 phase 2.1: its own text only, run id ends -p2.1" || { bad "D.1 rc=$RC $DD"; tail -3 "$T/out.txt"; }
lint 2.1 PLAN_D.md; R1=$?
$DP --begin 2.1 --label planner --plan PLAN_D.md --repo "$R" > "$T/out.txt" 2>&1; R2=$?
[ $R1 -eq 0 ] && [ $R2 -eq 0 ] && [ "$(mj "$RUNS/$(bid)/state.json" "m.get('phase')")" = 2.1 ] && ok "D.4 --lint 2.1 and --begin 2.1 accepted; state phase \"2.1\"" \
  || { bad "D.4 rc=$R1/$R2"; tail -3 "$T/out.txt"; }
$DP --abort last --repo "$R" > /dev/null 2>&1
run 2.0 PLAN_D.md --dry-run; R1=$?; lint 2.0 PLAN_D.md; R2=$?; $DP --begin 2.0 --label planner --plan PLAN_D.md --repo "$R" > "$T/out.txt" 2>&1; R3=$?
[ "$R1 $R2 $R3" = "2 2 2" ] && ok "D.5 2.0 is no phase: refused (exit 2) as PHASE and by --lint and --begin" || bad "D.5 rc=$R1/$R2/$R3"
run 9 PLAN_D.md --dry-run; RC=$?
[ $RC -eq 2 ] && has "2, 2.1, 2.10, 3)" && ok "D.8 a missing phase lists the valid ids (2.0 and 13b are not phases)" || { bad "D.8 rc=$RC"; tail -3 "$T/out.txt"; }
fi

if sel E; then echo "== E. the delta review of a sub-phase run"
newrepo e
cat > "$R/PLAN_E.md" <<'P'
# Plan: e

## Phase 2 - parent
Executor: deepseek-flash
Risk: low
Files: b.py, big.txt
Acceptance:
- `grep -q NEVER b.py`

## Phase 2.1 - sub one
Executor: deepseek-flash
Risk: low
Files: b.py, c.py
Acceptance:
- `grep -q NEVER b.py`

## Phase 2.2 - sub two
Executor: deepseek-flash
Risk: low
Files: big.txt
Acceptance:
- `grep -q NEVER big.txt`
P
approve PLAN_E.md "$R" 2
FA="echo 'PARENT_LINE = 1' >> b.py; echo PARENT_BIG >> big.txt" run 2 PLAN_E.md; EP=$(rid)
FA="echo 'SUB_LINE = 2' >> b.py; printf 'NEW_FILE = 1\n' > c.py" run 2.1 PLAN_E.md; ES=$(rid)
packet "$ES"
[ -n "$ES" ] && pk "+SUB_LINE = 2" && pk "+NEW_FILE = 1" && ! pk "+PARENT_LINE" \
  && ok "E.4 a 2.1 packet holds only its own change, a new file whole" || { bad "E.4 $ES"; tail -3 "$T/out.txt"; }
flash "$ES"; lastp -review- > "$T/p.txt"
[ -n "$ES" ] && grep -qF "+SUB_LINE = 2" "$T/p.txt" && ! grep -qF "+PARENT_LINE" "$T/p.txt" && ok "E.5 the flash review of 2.1 sends only its own change" || { bad "E.5"; tail -3 "$T/rev.txt"; }
FA="seq 1 60000 >> big.txt" run 2.2 PLAN_E.md; E2=$(rid)
packet "$E2"
[ -n "$E2" ] && pk "[diff truncated at" && ! pk "+PARENT_BIG" && ok "E.6 a sub-phase delta over the cap is cut and still holds no parent hunk" || { bad "E.6 $E2"; tail -3 "$T/out.txt"; }
packet "$EP"
pk "+PARENT_LINE = 1" && ! pk "+SUB_LINE = 2" && ok "E.7 a whole-phase run shows its own change (start tree to candidate), not a later run's" || { bad "E.7"; tail -3 "$T/out.txt"; }
fi

finish
