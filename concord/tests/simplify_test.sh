#!/bin/bash
# Concord simplification: the review prompt comes from REVIEW.md (B); `After:` takes only the leading phase numbers (D);
# the PR gate holds only on BLOCKER and HIGH, and a HIGH closes by a resolution of a later head (E); acceptance files
# come from the Test plan's Home column and the repository's Cases file (F). No network: fake qwen executor/reviewer,
# fake gh and a local bare repository as the remote.
# Run: bash ~/.claude/concord/tests/simplify_test.sh [B D E F]   (exit 0 = every selected check passed)
. "$(dirname "$0")/lib.sh"; sections "B D E F" "$@"; fixture
. "$SRC/tests/lib_pr.sh"; P="$C"; R="$T/repo"; RUNS="$R/.git/concord"          # P: the pull requests' clone
sec(){ sed -n "/^## $1/,/^## /p" "$2"; }
tokens(){ tr ' ,():|' '\n' | grep -qxF -- "$1"; }
# newrepo: a repository with a.py, b.py, tests/test_a.py, tests/test_b.py and cases.md committed, made on the first call
# and kept as $T/tpl before anything else touches it; later calls copy that to the same path
newrepo(){ rm -rf "$R"; if [ -d "$T/tpl" ]; then cp -Rp "$T/tpl" "$R" || setup_failed "copy of $T/tpl"; return; fi
  gitrepo "$R" 'mkdir tests; printf "x = 1\n" > a.py; printf "y = 2\n" > b.py; printf "case 1\n" > cases.md
    printf "assert True\n" > tests/test_a.py; cp tests/test_a.py tests/test_b.py'; cp -Rp "$R" "$T/tpl"; }
tplan(){ cat > "$R/PLAN_T.md" <<P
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
  approve PLAN_T.md "$R"
}
run(){ FAKE_ACTIONS="$1" $DP 1 --plan PLAN_T.md --via qwen --model fake/m --no-baseline --repo "$R" > "$T/out.txt" 2>&1
  grep -q '^DELEGATE RESULT' "$T/out.txt" || setup_failed "the run did not start" "$T/out.txt"; }
origin 'printf "x = 1\n" > a.py; printf "z = 1\n" > z.py'
newpr 5 'printf "p = 5\n" > p.py'

if sel B; then echo "== B. the review prompt comes from REVIEW.md"
newrepo; tplan a.py
run 'echo "# r" >> a.py'; RID=$(rid)
MARK_B="CHECKLIST-MARKER-9c1e"
printf '\n%s\n' "$MARK_B" >> "$T/concord/REVIEW.md"
$DP --review "$RID" --packet --repo "$R" > "$T/out.txt" 2>&1; PK=$(pkt)
[ -n "$PK" ] && [ -f "$PK" ] && grep -qF "$MARK_B" "$PK" \
  && ok "B.1 the phase packet carries the REVIEW.md prompt" \
  || bad "B.1 packet '$PK' marker=$(grep -cF "$MARK_B" "$PK" 2> /dev/null)"
$DP --review-pr 5 --packet --repo "$P" > "$T/out.txt" 2>&1; PK=$(pkt)
[ -n "$PK" ] && [ -f "$PK" ] && grep -qF "$MARK_B" "$PK" \
  && ok "B.2 the PR packet carries the REVIEW.md prompt" \
  || bad "B.2 packet '$PK' marker=$(grep -cF "$MARK_B" "$PK" 2> /dev/null)"
fi

if sel D; then echo "== D. After: takes the leading phase numbers"
unit "D.1 est_after keeps only the leading phase numbers and lints an unclosed reason" <<'PY'
from concordlib.plan import est_after

def phase(after):
    return f"## Phase 1 - p\nExecutor: deepseek-flash\nFiles: a.py\nAfter: {after}\n"

problems = []
waits, lint = est_after(phase("1 waits for 2 files"))
if [n for n, _ in waits] != [1] or lint:
    problems.append(f"digits in a bare reason are waits: waits={waits!r} lint={lint!r}")
elif not waits[0][1].startswith("waits for"):
    problems.append(f"reason lost: waits={waits!r}")
waits, lint = est_after(phase("2 (shares a.py), 3"))
if [n for n, _ in waits] != [2, 3] or lint or waits[0][1] != "shares a.py":
    problems.append(f"parenthesized reason, comma item: waits={waits!r} lint={lint!r}")
waits, lint = est_after(phase("Phase 1 and 2 (needs both)"))
if [n for n, _ in waits] != [1, 2] or lint:
    problems.append(f"Phase keyword and and-list: waits={waits!r} lint={lint!r}")
waits, lint = est_after(phase("none"))
if waits or lint:
    problems.append(f"none: waits={waits!r} lint={lint!r}")
waits, lint = est_after(phase("2 (needs the parser"))
if not lint:
    problems.append(f"an unclosed reason is not linted: waits={waits!r} lint={lint!r}")
assert not problems, "; ".join(problems)
PY
fi

if sel E; then echo "== E. the gate holds on BLOCKER and HIGH, not on a MEDIUM; a HIGH closes by a resolution of a later head"
answer "$T/e1.txt" "$(finding MEDIUM m.py)"; newpr 9 m.py "m = 9"; opus 9 medium concord:reviewer-opus55 "$T/e1.txt"; R1=$?; st 9
[ $R1 -eq 0 ] && has "REVIEWED at" && ! has "UNREVIEWED" && ! has "FINDINGS OPEN" \
  && ok "E.1 a full review holding only a MEDIUM leaves the head REVIEWED" \
  || { bad "E.1 MEDIUM held the gate (rc=$RC)"; tail -2 "$T/out.txt"; }
newpr 7 a.py "x = 2"; answer "$T/e2a.txt" "$(finding HIGH a.py)"
opus 7 medium concord:reviewer-opus55 "$T/e2a.txt"; st 7; has "FINDINGS OPEN" || { bad "E.2 setup: the HIGH is not open"; cat "$T/out.txt"; }
pushpr 7 a.py "x = 3"
printf 'REVIEW-JSON\n{"findings": [], "clauses": [], "tests": [], "verdict": "CLEAN", "resolutions": [{"finding": "F1", "fixed": "yes", "evidence": "a.py:1 it is 3 now"}], "hunks": [{"hunk": "H1", "explained_by": "F1"}]}\nEND-REVIEW-JSON\n' > "$T/e2b.txt"
opus 7 medium concord:reviewer-opus55 "$T/e2b.txt" --delta; st 7
has "REVIEWED at" && ! has "UNREVIEWED" && ! has "FINDINGS OPEN" \
  && ok "E.2 a HIGH at head 1, a fix commit and a delta that resolves it and explains its hunk leave head 2 REVIEWED" \
  || { bad "E.2 delta flow"; tail -3 "$T/out.txt"; }
fi

if sel F; then echo "== F. acceptance files come from the Test plan and the repo's Cases file"
printf '# repo: binding facts\nCases: cases.md\n' > "$T/concord/repo-notes/repo.md"
newrepo; tplan a.py
run 'echo "# r" >> a.py; echo "# t" >> tests/test_b.py'
RID=$(rid); python3 -I -c "import json,sys; g=json.load(open(sys.argv[1]))['grading_files']; sys.exit(0 if g and 'tests/test_b.py' not in g else 1)" "$R/.git/concord/$RID/meta.json" \
  && ok "F.3 a test an acceptance command names but the Test plan does not list is no grading file" \
  || bad "F.3: grading files of $RID"
newrepo; tplan 'a.py, tests/test_a.py'
run 'echo "# t" >> tests/test_a.py'
! has "REJECTED" && ok "F.4 a Home file that the phase's Files: lists is no grading file: editing it is in scope" \
  || bad "F.4: $(grep -F "REJECTED" "$T/out.txt" | head -2)"
newrepo; tplan 'a.py, cases.md'
run 'echo "case 2" >> cases.md'
line "REJECTED (not graded)" "cases.md" \
  && ok "F.5 the repository's Cases file stays a grading file when Files: lists it: an edit rejects the run" \
  || { bad "F.5 not rejected"; head -3 "$T/out.txt"; }
newrepo; tplan a.py 'mode full\|edit'
run 'echo "# r" >> a.py; echo "# t" >> tests/test_a.py'
line "REJECTED (not graded)" "tests/test_a.py" \
  && ok "F.6 an edit of a Test plan Home file is outside the write scope (the run is rejected), and an escaped pipe in a cell leaves the Home column in place" \
  || { bad "F.6 not rejected"; head -3 "$T/out.txt"; }
fi

finish
