#!/bin/bash
# concord.py test-quality regression (2026-10-19, PLAN_kit-testquality): per-command red run (an acceptance command that
# already passes before an implementing change warns, unless it is marked "(characterization)") and the
# (characterization) marker. No network, fake qwen executor.
# Run: bash ~/.claude/concord/tests/testquality_test.sh
. "$(dirname "$0")/lib.sh"; fixture
# Phase 1 holds an unmarked green command, a green command marked in mixed case and a marked command that fails before
# the change; phase 2 is Baseline: pass with every command green.
gitrepo "$R" 'mkdir tests; printf "x = 1\n" > a.py; printf "assert True\n" > tests/test_a.py'
cat > "$R/PLAN_T.md" <<'P'
# Plan
## Phase 1 - change a
Executor: deepseek-flash
Files: a.py
Acceptance:
- `grep -q y a.py`
- `python3 tests/test_a.py`
- `test -f a.py` (Characterization)
- `python3 tests/test_b.py` (characterization)

## Phase 2 - keep a
Executor: deepseek-flash
Files: a.py
Baseline: pass
Acceptance:
- `python3 tests/test_a.py`
- `test -f a.py`
P
approve PLAN_T.md "$R"
run(){ FAKE_ACTIONS="$2" $DP "$1" --plan PLAN_T.md --via qwen --model fake/m --repo "$R" > "$T/out.txt" 2>&1; }

echo "== per-command red run"
run 1 'echo y >> a.py; touch ran.txt'; RC=$?
warned(){ grep "^BASELINE WARNING" "$T/out.txt" | grep -qF -- "$1"; }
[ $RC -eq 0 ] && [ -e "$R/ran.txt" ] && warned "python3 tests/test_a.py" && ! warned "grep -q y a.py" && ! warned "test -f a.py" \
  && ok "an unmarked green command: the executor runs and a BASELINE WARNING names that command only, not a green command marked (Characterization) in any case" \
  || { bad "partial green rc=$RC"; tail -4 "$T/out.txt"; }
[ $RC -eq 0 ] && line "note:" "python3 tests/test_b.py" \
  && ok "a marked command that fails before the change -> run proceeds with a note" || { bad "marked-red rc=$RC"; grep -i "characterization" "$T/out.txt" | head -3; }
run 2 'echo z >> a.py'; RC=$?
[ $RC -eq 0 ] && line "changed in scope:" "a.py" && ! line "BASELINE WARNING" "" \
  && ok "Baseline: pass with all-green acceptance runs without a baseline warning" || { bad "baseline pass rc=$RC"; tail -3 "$T/out.txt"; }
$DP --begin 1 --label planner --plan PLAN_T.md --repo "$R" > "$T/out.txt" 2>&1; RC=$?
BID=$(bid); [ $RC -eq 0 ] && [ -n "$BID" ] && line "BASELINE WARNING" "python3 tests/test_a.py" \
  && ok "--begin (session run) with a green command: warning only, not refused" || { bad "begin rc=$RC"; cat "$T/out.txt"; }

finish
