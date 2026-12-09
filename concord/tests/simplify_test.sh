#!/bin/bash
# The review prompt comes from REVIEW.md (B); acceptance files come from the Test plan's Home column and the repository's
# Cases file (F). No network: fake qwen executor.
# Run: bash ~/.claude/concord/tests/simplify_test.sh   (exit 0 = every check passed)
. "$(dirname "$0")/lib.sh"; fixture
# newrepo FILES [BEHAVIOR]: a fresh repository whose approved phase 1 may write FILES; the Test plan's row names BEHAVIOR
# and the home tests/test_a.py, the acceptance commands name test_a.py and test_b.py
newrepo(){ rm -rf "$R"
  gitrepo "$R" 'mkdir tests; printf "x = 1\n" > a.py; printf "y = 2\n" > b.py; printf "case 1\n" > cases.md
    printf "assert True\n" > tests/test_a.py; cp tests/test_a.py tests/test_b.py'
  cat > "$R/PLAN_T.md" <<P
# Plan
## Test plan
| Behavior | Existing tests | Action | Home |
|---|---|---|---|
| ${2:-a} | test_a | KEEP | tests/test_a.py |

## Phase 1 - change a
Executor: deepseek-flash
Files: $1
Acceptance:
- \`python3 tests/test_a.py\`
- \`python3 tests/test_b.py\`
P
  approve PLAN_T.md "$R"; }
run(){ FAKE_ACTIONS="$1" $DP 1 --plan PLAN_T.md --via qwen --model fake/m --no-baseline --repo "$R" > "$T/out.txt" 2>&1
  grep -q '^DELEGATE RESULT' "$T/out.txt" || setup_failed "the run did not start" "$T/out.txt"; }

echo "== B. the review prompt comes from REVIEW.md"
newrepo a.py; run 'echo "# r" >> a.py'; RID=$(rid)
printf '\nCHECKLIST-MARKER-9c1e\n' >> "$T/concord/REVIEW.md"
$DP --review "$RID" --packet --repo "$R" > "$T/out.txt" 2>&1; PK=$(pkt)
[ -f "$PK" ] && grep -qF CHECKLIST-MARKER-9c1e "$PK" && ok "B.1 the phase packet carries the REVIEW.md prompt" \
  || { bad "B.1 packet '$PK'"; tail -3 "$T/out.txt"; }

echo "== F. acceptance files come from the Test plan and the repo's Cases file"
printf '# repo: binding facts\nCases: cases.md\n' > "$T/concord/repo-notes/repo.md"
newrepo a.py; run 'echo "# r" >> a.py; echo "# t" >> tests/test_b.py'
[ "$(meta "$(rid)" grading_files)" = "['tests/test_a.py', 'cases.md']" ] \
  && ok "F.3 a test an acceptance command names but the Test plan does not list is no grading file" || bad "F.3: $(meta "$(rid)" grading_files)"
newrepo 'a.py, tests/test_a.py'; run 'echo "# t" >> tests/test_a.py'
[ "$(mj "$RUNS/$(rid)/meta.json" 'bool(m.get("candidate"))')" = True ] \
  && ok "F.4 a Home file that the phase's Files: lists is no grading file: editing it is in scope" || { bad "F.4"; head -3 "$T/out.txt"; }
newrepo 'a.py, cases.md'; run 'echo "case 2" >> cases.md'
line "OUT OF SCOPE (source):" "cases.md" && ok "F.5 the repository's Cases file stays a grading file when Files: lists it: an edit is out of scope" \
  || { bad "F.5 not out of scope"; head -3 "$T/out.txt"; }
newrepo a.py 'mode full\|edit'; run 'echo "# r" >> a.py; echo "# t" >> tests/test_a.py'
line "OUT OF SCOPE (source):" "tests/test_a.py" \
  && ok "F.6 an edit of a Test plan Home file is outside the write scope, and an escaped pipe in a cell leaves the Home column in place" \
  || { bad "F.6 not out of scope"; head -3 "$T/out.txt"; }

finish
