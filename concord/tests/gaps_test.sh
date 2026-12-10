#!/bin/bash
# concord.py plan-gap loop (PLAN_kit-plangap, lean revision 2026-10-23): the verdict cause rules (A: --cause is for
# FAIL verdicts only, SPEC_GAP is not a cause, FAIL BLOCKED is stored), the EXECUTOR BLOCKED report line (B), sub-phase
# ids N.k (D) and the review packet of a sub-phase run (E).
# Zero model tokens, offline, fake HOME, fake qwen executor.
# Run: bash ~/.claude/concord/tests/gaps_test.sh [A B D E]...   (no letter = every letter; exit 0 = every selected check passed).
. "$(dirname "$0")/lib.sh"; sections "A B D E" "$@"; fixture
# newrepo NAME: a fresh repository at $T/NAME (R and RUNS point at it)
newrepo(){ R="$T/$1"; RUNS="$R/.git/concord"; rm -rf "${R:?}"; mkdir -p "$R" && ( cd "$R" && git init -q && printf 'x = 1\n' > a.py && printf 'a = 1\nb = 2\n' > b.py && printf 'seed\n' > big.txt \
  && printf '.claude/\n' > .gitignore && git add -A && git commit -qm init ) || setup_failed "$1"; }
# run PHASE PLAN [args]: one fake executor run (FA = its shell actions, default: append to a.py); output in out.txt
run(){ local ph=$1 pl=$2; shift 2
  FAKE_ACTIONS="${FA:-echo '# r' >> a.py}" $DP "$ph" --plan "$pl" --via qwen --model fake/m --no-baseline --repo "$R" "$@" > "$T/out.txt" 2>&1; }
verdict(){ $DP --verdict "$@" --repo "$R" > "$T/out.txt" 2>&1; }
# phase N [extra field lines]: a minimal phase on a.py whose acceptance fails before the change
phase(){ printf '## Phase %s - p%s\nExecutor: deepseek-flash\n%bFiles: a.py\nAcceptance:\n- `grep -q NEVER a.py`\n\n' "$1" "$1" "${2:-Risk: low\n}"; }
rline(){ sed -n "${2}p" "$RUNS/$1/report.md" 2> /dev/null; }
# idx RUN FIELD: the field of the run's last row in the cross-repo index, as a Python list
idx(){ python3 -I -c 'import json, sys
rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
print([r.get(sys.argv[3]) for r in rows if r.get("run_id") == sys.argv[2]][-1:])' "$T/concord/runs.jsonl" "$1" "$2" 2>&1; }
lint(){ $DP --lint "$1" --dry-run --via qwen --model fake/m --plan "$2" --repo "$R" > "$T/out.txt" 2>&1; }
packet(){ $DP --review "$1" --packet --repo "$R" > "$T/out.txt" 2>&1; cat "$(pkt)" > "$T/pk.txt" 2> /dev/null; }
pk(){ grep -F -- "$1" "$T/pk.txt" > /dev/null; }

if sel A; then echo "== A. verdict causes: FAIL verdicts only, no SPEC_GAP, BLOCKED stored"
newrepo a; phase 1 > "$R/PLAN_A.md"; approve PLAN_A.md "$R"
run 1 PLAN_A.md; A1=$(rid); [ -n "$A1" ] || setup_failed "a run" "$T/out.txt"
verdict "$A1" PASS --cause EXECUTOR; RC=$?; verdict "$A1" FAIL --cause SPEC_GAP; RC2=$?
[ "$RC $RC2" = "2 2" ] && [ "$(meta "$A1" verdict)" = None ] && ok "A.1 a PASS with a --cause and the cause SPEC_GAP are refused (exit 2), no verdict recorded" \
  || { bad "A.1 rc=$RC/$RC2"; tail -3 "$T/out.txt"; }
verdict "$A1" FAIL --cause BLOCKED; RC=$?
[ $RC -eq 0 ] && [ "$(meta "$A1" cause)" = BLOCKED ] && [ "$(idx "$A1" cause)" = "['BLOCKED']" ] \
  && ok "A.3 FAIL --cause BLOCKED stored in meta.json and the index" || { bad "A.3 rc=$RC"; tail -3 "$T/out.txt"; }
fi

if sel B; then echo "== B. the EXECUTOR BLOCKED report line"
newrepo b; phase 1 > "$R/PLAN_B.md"; approve PLAN_B.md "$R"
# One run checks what only the report shows: the ANSI codes it strips from the log before the parse, and the order of a
# provider refusal line and the BLOCKED line (B.1). The other cases are the parse alone: executor_blocked() of the
# dispatcher under test over each case's log (printf %b escapes, the bytes a run's log would hold), all in one Python start.
Q='1. Should parse() strip a BOM or reject it?'
printf '%b' "usage limit exceeded\n\033[1mSTATUS: BLOCKED - need a decision\033[0m\nQUESTIONS: $Q\nFILES: a.py\n" > "$T/blog.txt"
FA="echo '# r' >> a.py; cat '$T/blog.txt'" run 1 PLAN_B.md; BR=$(rid)
rline "$BR" 2 | grep -q "^PROVIDER LIMIT: " && case "$(rline "$BR" 3)" in "EXECUTOR BLOCKED: $Q"*) true;; *) false;; esac \
  && ok "B.1 the report names the question of an ANSI-coloured BLOCKED line, below the provider refusal line" || { bad "B.1"; rline "$BR" 2,3; }
# one row per case: NAME<TAB>LOG<TAB>QUESTION ("None": no BLOCKED status)
Y=$(printf 'y%.0s' $(seq 1 400))
printf '%s\n' "markdown	**STATUS:** BLOCKED\n**QUESTIONS:** which file?\n	which file?" "template	STATUS: PASS | FAIL | BLOCKED\n	None" \
  "pipe	STATUS: BLOCKED | waiting\n	None" "later PASS	STATUS: BLOCKED\nQUESTIONS: x\nSTATUS: PASS\n	None" \
  "continuation	STATUS: BLOCKED\nQUESTIONS:\n1. first part\n2. second part\n\nFILES: a.py\n	1. first part 2. second part" \
  "over 300	STATUS: BLOCKED\nQUESTIONS: $Y\n	${Y:0:297}..." "no question	STATUS: BLOCKED\n	(no question given)" \
  "None.	STATUS: BLOCKED\nQUESTIONS: None.\n	(no question given)" "carriage return	a\rb\rQUESTIONS: STALE\nSTATUS: BLOCKED\nQUESTIONS: real\n	real" > "$T/bq.tsv"
unit "B.2 the parse: markdown decoration, the contract's template line, a pipe after BLOCKED, a later PASS, continuation lines, a cut at 300 characters, no question, a bare carriage return" "$T/bq.tsv" <<'PY'
import codecs
from concordlib.executors import executor_blocked
bad = []
for row in open(sys.argv[1]).read().splitlines():
    case, log, want = row.split("\t")
    got = executor_blocked(codecs.decode(log, "unicode_escape"))
    if str(got) != want:
        bad.append(f"{case}: {got!r}")
assert not bad, "; ".join(bad)
PY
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
FA="seq 1 60000 >> big.txt" run 2.2 PLAN_E.md; E2=$(rid)
packet "$E2"
[ -n "$E2" ] && pk "[diff truncated at" && ! pk "+PARENT_BIG" && ok "E.6 a sub-phase delta over the cap is cut and still holds no parent hunk" || { bad "E.6 $E2"; tail -3 "$T/out.txt"; }
packet "$EP"
pk "+PARENT_LINE = 1" && ! pk "+SUB_LINE = 2" && ok "E.7 a whole-phase run shows its own change (start tree to candidate), not a later run's" || { bad "E.7"; tail -3 "$T/out.txt"; }
fi

finish
