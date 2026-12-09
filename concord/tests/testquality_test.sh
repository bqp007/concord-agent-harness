#!/bin/bash
# concord.py test-quality regression (2026-10-19, PLAN_kit-testquality): per-command red run (an acceptance command that
# already passes before an implementing change warns, unless it is marked "(characterization)") and the
# (characterization) marker. No network, fake qwen executor.
# Run: bash ~/.claude/concord/tests/testquality_test.sh
# newrepo PLAN_BODY: a.py, tests/test_a.py (passes) and a plan whose phase 1 text is PLAN_BODY (printf format), approved.
# The committed repository is made on the first call and kept as $T/tpl before anything else touches it; later calls
# copy that to the same path and write their plan.
. "$(dirname "$0")/lib.sh"; fixture
newrepo(){ rm -rf "$R"
  if [ -d "$T/tpl" ]; then cp -Rp "$T/tpl" "$R" || setup_failed "copy of $T/tpl"
  else mkdir -p "$R/tests"; (
    cd "$R" && git init -q
    printf 'x = 1\n' > a.py; printf 'assert True\n' > tests/test_a.py; printf '.claude/\n' > .gitignore
    git add -A && git commit -qm init ) && cp -Rp "$R" "$T/tpl" || setup_failed "newrepo"; fi
  printf "# Plan\n## Phase 1 - change a\nExecutor: deepseek-flash\n$1" > "$R/PLAN_T.md"
  approve PLAN_T.md "$R"; }
run(){ FAKE_ACTIONS="$1" $DP 1 --plan PLAN_T.md --via qwen --model fake/m --repo "$R" > "$T/out.txt" 2>&1; }
BASE='Files: a.py\nAcceptance:\n- `grep -q y a.py`\n- `python3 tests/test_a.py`%s\n'

echo "== per-command red run"
newrepo "$(printf "$BASE" "")"
run 'echo y >> a.py; touch ran.txt'; RC=$?
[ $RC -eq 0 ] && [ -e "$R/ran.txt" ] && line "BASELINE WARNING" "python3 tests/test_a.py" && ! grep "^BASELINE WARNING" "$T/out.txt" | grep -qF "grep -q y a.py" \
  && ok "one acceptance command already green and unmarked -> the executor runs, and a BASELINE WARNING names that command" \
  || { bad "partial green rc=$RC"; tail -4 "$T/out.txt"; }
# one run: the green command marked "(Characterization)", and a marked command that fails before the change
newrepo "$(printf "$BASE" ' (Characterization)\n- `python3 tests/test_b.py` (characterization)')"
run 'echo y >> a.py'; RC=$?
[ $RC -eq 0 ] && line "changed in scope:" "a.py" \
  && ok "the green command marked (characterization), in any case: (Characterization) -> the run proceeds" || { bad "marked rc=$RC"; tail -4 "$T/out.txt"; }
[ $RC -eq 0 ] && line "note:" "python3 tests/test_b.py" \
  && ok "a marked command that fails before the change -> run proceeds with a note" || { bad "marked-red rc=$RC"; grep -i "characterization" "$T/out.txt" | head -3; }
newrepo 'Files: a.py\nAcceptance:\n- `python3 tests/test_a.py` (characterization)\n- `test -f a.py` (characterization)\n'
run 'echo y >> a.py'; RC=$?
[ $RC -eq 0 ] && line "baseline:" "(characterization)" && ! line "BASELINE WARNING" "" && ok "all acceptance commands green and marked: no baseline warning in the report" || { bad "all-marked rc=$RC"; grep -i baseline "$T/out.txt" | head -2; }
newrepo 'Files: a.py\nBaseline: pass\nAcceptance:\n- `python3 tests/test_a.py`\n- `test -f a.py`\n'
run 'echo y >> a.py'; RC=$?
[ $RC -eq 0 ] && line "changed in scope:" "a.py" && ok "Baseline: pass with all-green acceptance is unchanged (runs)" || { bad "baseline pass rc=$RC"; tail -3 "$T/out.txt"; }
newrepo "$(printf "$BASE" "")"
$DP --begin 1 --label planner --plan PLAN_T.md --repo "$R" > "$T/out.txt" 2>&1; RC=$?
BID=$(bid); [ $RC -eq 0 ] && [ -n "$BID" ] && has "baseline:" && ok "--begin (session run) with a green command: warning only, not refused" || { bad "begin rc=$RC"; cat "$T/out.txt"; }
 echo y >> "$R/a.py"; $DP --end "$BID" --repo "$R" > /dev/null 2>&1

finish
