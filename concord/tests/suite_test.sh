#!/bin/bash
# The old-test check (--suite): the base revision's tests run on the base code and on the candidate code (the checkout's
# files with every test file put back to its base state), and the check lists each old test that passed on the base and
# fails, is skipped or is missing on the candidate, each result file keeping its own tests; a later check of the same base
# runs the base again only when the base results the first kept list a broken test or lack a failing one (S). A check that cannot run
# exits 2 (E). --lint names a Test plan row without a Source (L). --route records a route and the model that implemented
# the ticket, refuses a needs-decision route that ends delivered, and --report lists the ticket's routes, with those
# recorded under its name or a label linked to its plan (R). No network: a fake test runner.
# Run: bash ~/.claude/concord/tests/suite_test.sh   (exit 0 = every check passed)
. "$(dirname "$0")/lib.sh"; sections "S E L R" "$@"; fixture

# The repository's test runner: it imports each tests/test_*.py, runs its test_ functions and writes one JUnit XML file
# into $CONCORD_SUITE_RESULTS, exiting 1 when a test failed. A module that does not import is one errored case named
# after the module.
cat > "$T/runner.py" <<'PY'
import glob, importlib.util, os, sys
from xml.sax.saxutils import quoteattr
sys.path.insert(0, os.getcwd())
cases = []
for path in sorted(glob.glob("tests/test_*.py")):
    mod = path[:-3].replace("/", ".")
    spec = importlib.util.spec_from_file_location(mod, path)
    m = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(m)
    except Exception:
        cases.append(("", mod, '<error message="collection failure"/>'))
        continue
    for name in sorted(n for n in dir(m) if n.startswith("test_")):
        try:
            getattr(m, name)()
            cases.append((mod, name, ""))
        except Exception:
            cases.append((mod, name, "<failure/>"))
body = "".join("<testcase classname=%s name=%s>%s</testcase>" % (quoteattr(c), quoteattr(n), x) for c, n, x in cases)
with open(os.path.join(os.environ["CONCORD_SUITE_RESULTS"], "junit.xml"), "w") as fh:
    fh.write("<testsuites><testsuite name='t'>" + body + "</testsuite></testsuites>")
sys.exit(1 if any(x for _c, _n, x in cases) else 0)
PY
# The base: calc.py and its tests. test_zero fails on the base and passes once add() adds one; test_old fails everywhere.
BASE_FILES='cp "$T/runner.py" runner.py; mkdir tests
printf "VERSION = 1\ndef add(a, b):\n    return a + b\ndef mul(a, b):\n    return a * b\ndef neg(a):\n    return -a\n" > calc.py
printf "import calc\ndef test_add():\n    assert calc.add(1, 2) == 3\ndef test_mul():\n    assert calc.mul(2, 3) == 6\n" > tests/test_calc.py
printf "def test_zero():\n    assert calc.add(0, 0) == 1\ndef test_old():\n    assert calc.mul(0, 1) == 5\n" >> tests/test_calc.py
printf "from calc import neg\ndef test_neg():\n    assert neg(1) == -1\n" > tests/test_neg.py'
SUITE_LINE='Suite: `python3 runner.py` (tests: tests/**)'
notes(){ printf '# %s: binding facts\n%s\n' "$1" "$2" > "$T/concord/repo-notes/$1.md"; }
# mkrepo: a fresh repository with the base files, and the Suite line in its notes
mkrepo(){ rm -rf "$R"; gitrepo "$R" "$BASE_FILES"; notes repo "$SUITE_LINE"; }
suite(){ $DP --suite --base HEAD --repo "$R" > "$T/out.txt" 2>&1; RC=$?; }
show(){ bad "$1 (rc $RC)"; sed 's/^/    /' "$T/out.txt" | head -20; }

if sel S; then
echo "== S. the check lists each old test that passed on the base and fails or is missing on the candidate"
mkrepo
printf 'VERSION = 2\ndef add(a, b):\n    return a + b + 1\ndef mul(a, b):\n    return a * b\n' > "$R/calc.py"   # add() adds one, neg() is gone
sed -i.bak 's/== 3/== 4/' "$R/tests/test_calc.py" && rm "$R/tests/test_calc.py.bak"        # the candidate rewrites test_add
printf 'def test_new():\n    assert False\n' > "$R/tests/test_new.py"                       # and adds a failing test of its own
state(){ git -C "$R" status --porcelain; cat "$R/calc.py" "$R/tests/test_calc.py"; git -C "$R" worktree list | wc -l; }
BEFORE=$(state); suite
[ $RC -eq 1 ] && line "OLD TESTS: 2 of the 3 old tests that passed on the base" "broke or went missing" \
  && line "  REGRESSION tests.test_calc::test_add" "passed on the base, fails on the candidate" \
  && line "  LOST tests.test_neg::test_neg" "passed on the base, is missing on the candidate" \
  && ok "S.1 the base's test_add, put back over the candidate's rewrite, fails, and test_neg no longer imports: both listed (exit 1)" \
  || show "S.1"
has "1 regression, 1 lost, 1 pre-existing, 1 fixed, 0 skipped, 1 kept" \
  && ! has "test_zero" && ! has "test_old" && ! has "test_mul" && ! has "test_new" \
  && ok "S.2 a fix, a pre-existing failure, a kept test and the candidate's own new test are only counted" || show "S.2"
[ "$BEFORE" = "$(state)" ] && ok "S.3 the checkout and its worktrees are left as they were" || show "S.3"
git -C "$R" checkout -q -- . && git -C "$R" clean -qfd; suite
[ $RC -eq 0 ] && line "OLD TESTS: none of the 3 old tests" "" && has "0 regression, 0 lost, 2 pre-existing, 0 fixed, 0 skipped, 3 kept" \
  && ok "S.4 an unchanged checkout: none listed (exit 0)" || show "S.4"
# One result file per name in REPORTS_BASE (on the base's code, VERSION 1) or REPORTS_CAND (on the candidate's), each
# with one passing test whose parameter prints as an object: its name holds a memory address that differs in every run
cat > "$T/reports.py" <<'PY'
import os, sys
sys.path.insert(0, os.getcwd())
import calc
for name in os.environ["REPORTS_BASE" if calc.VERSION == 1 else "REPORTS_CAND"].split():
    with open(os.path.join(os.environ["CONCORD_SUITE_RESULTS"], name), "w") as fh:
        fh.write('<testsuites><testsuite name="t"><testcase classname="tests.test_obj" '
                 'name="test_obj[&lt;Obj at 0x%x&gt;]"/></testsuite></testsuites>' % id(fh))
PY
notes repo "Suite: \`python3 $T/reports.py\` (tests: tests/**)"
sed -i.bak 's/VERSION = 1/VERSION = 2/' "$R/calc.py" && rm "$R/calc.py.bak"
REPORTS_BASE="sqlite.xml pg.xml" REPORTS_CAND="sqlite.xml" suite
[ $RC -eq 1 ] && line "  LOST tests.test_obj::test_obj\[<Obj at 0x?>\] \[pg.xml\]" "passed on the base, is missing on the candidate" \
  && has "0 regression, 1 lost, 0 pre-existing, 0 fixed, 0 skipped, 1 kept" \
  && ok "S.5 each result file keeps its own tests (one run per backend), named across runs without the memory address" || show "S.5"
# One passing test named after the folder it runs in, on the base's code only; every run adds a line to $T/runs
cat > "$T/cwd.py" <<'PY'
import os, sys
from xml.sax.saxutils import quoteattr
sys.path.insert(0, os.getcwd())
import calc
case = '<testcase classname="tests.test_dir" name=%s/>' % quoteattr(f"test_dir[{os.getcwd()}]")
with open(os.path.join(os.environ["CONCORD_SUITE_RESULTS"], "junit.xml"), "w") as fh:
    fh.write('<testsuites><testsuite name="t">' + (case if calc.VERSION == 1 else "") + "</testsuite></testsuites>")
PY
mkrepo; notes repo "Suite: \`echo run >> $T/runs; python3 $T/cwd.py\` (tests: tests/**)"; rm -f "$T/runs"
suite; suite
[ $RC -eq 0 ] && [ "$(wc -l < "$T/runs")" -eq 3 ] && line "OLD TESTS: none of the 1 old tests" "its results kept from an earlier check" \
  && ok "S.6 a second check of the same base runs only the candidate against the base results the first kept, and a test named after the folder it runs in keeps its name" \
  || show "S.6"
sed -i.bak 's/VERSION = 1/VERSION = 2/' "$R/calc.py" && rm "$R/calc.py.bak"; suite
[ $RC -eq 1 ] && [ "$(wc -l < "$T/runs")" -eq 5 ] && ! has "kept from an earlier check" \
  && line "  LOST tests.test_dir::test_dir\[<copy>\]" "passed on the base, is missing on the candidate" \
  && ok "S.7 a test missing on the candidate against the kept base results is reported after a new run of the base" || show "S.7"
# test_dir passes everywhere; test_late runs only once $T/late exists, and passes on the base's code only
cat > "$T/late.py" <<'PY'
import os, sys
sys.path.insert(0, os.getcwd())
import calc
late = '<testcase classname="t" name="test_late">%s</testcase>' % ("" if calc.VERSION == 1 else "<failure/>")
with open(os.path.join(os.environ["CONCORD_SUITE_RESULTS"], "junit.xml"), "w") as fh:
    fh.write('<testsuites><testsuite name="t"><testcase classname="t" name="test_dir"/>'
             + (late if os.path.exists(sys.argv[1]) else "") + "</testsuite></testsuites>")
PY
mkrepo; notes repo "Suite: \`python3 $T/late.py $T/late\` (tests: tests/**)"; suite
touch "$T/late"; sed -i.bak 's/VERSION = 1/VERSION = 2/' "$R/calc.py" && rm "$R/calc.py.bak"; suite
[ $RC -eq 1 ] && ! has "kept from an earlier check" && line "  REGRESSION t::test_late" "passed on the base, fails on the candidate" \
  && ok "S.8 a test that fails on the candidate and is not in the kept base results makes the check run the base again" || show "S.8"
fi

if sel E; then
echo "== E. a check that cannot run exits 2"
mkrepo; rm -f "$T/concord/repo-notes/repo.md"; suite
[ $RC -eq 2 ] && has 'Suite: `<command>` (tests: <globs>)' && ok "E.1 no Suite: line in the repo notes: exit 2, naming the line to add" || show "E.1"
notes repo "$SUITE_LINE"; $DP --suite --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 2 ] && has "--suite needs --base" && ok "E.2 no --base: exit 2, since the check would compare committed work with itself" || show "E.2"
cat > "$T/abort.py" <<'PY'
import os
with open(os.path.join(os.environ["CONCORD_SUITE_RESULTS"], "junit.xml"), "w") as fh:
    fh.write('<testsuites><testsuite name="t"><testcase classname="" name="tests.test_calc">'
             '<error message="collection failure"/></testcase></testsuite></testsuites>')
PY
notes repo "Suite: \`python3 $T/abort.py\` (tests: tests/**)"; suite
[ $RC -eq 2 ] && has "no test passed on the base" \
  && ok "E.3 a base run in which no test passes (a runner that stops at a collection error): exit 2, not an empty report" || show "E.3"
notes repo 'Suite: `echo no-xml > "$CONCORD_SUITE_RESULTS/junit.xml"` (tests: tests/**)'; suite
[ $RC -eq 2 ] && has "junit.xml, written by the Suite command, is no XML" \
  && ok "E.4 a result file that is no XML: exit 2, not a crash whose exit 1 reads as a broken test" || show "E.4"
fi

if sel L; then
echo "== L. --lint names a Test plan row that is not KEEP and names no Source"
mkrepo
cat > "$R/PLAN_T.md" <<'P'
# Plan
## Test plan
| Behavior | Existing tests | Action | Home | Source |
|---|---|---|---|---|
| mul | test_mul | KEEP | tests/test_calc.py | |
| add | test_add | REPLACE | tests/test_calc.py | - |
| div | test_div | DELETE | tests/test_calc.py | <the ticket, an owner decision, a public interface, a real caller or an existing test> |
| sub | none | ADD | tests/test_sub.py | ticket line 2 |

## Phase 1 - sub
Executor: planner
Files: calc.py
Acceptance:
- `grep -q sub calc.py`
P
$DP --lint 1 --plan PLAN_T.md --repo "$R" > "$T/out.txt" 2>&1
line "PLAN LINT" 'Test plan row "add" (REPLACE) names no Source' && line "PLAN LINT" 'Test plan row "div" (DELETE) names no Source' \
  && ! line "PLAN LINT" 'row "mul"' && ! line "PLAN LINT" 'row "sub"' \
  && ok "L.1 a row that is not KEEP whose Source is a dash or the template's placeholder is linted; a KEEP row and a sourced row are not" \
  || show "L.1"
fi

if sel R; then
echo "== R. --route records a route; --report lists the ticket's routes"
mkrepo
cat > "$R/PLAN_T.md" <<'P'
# Plan
## Ticket
```text
add() counts from one: add(a, b) returns a + b + 1.
```
## Test plan
| Behavior | Existing tests | Action | Home | Source |
|---|---|---|---|---|
| add counts from one | `test_add` | REPLACE | tests/test_calc.py | ticket |

## Phase 1 - add counts from one
Executor: planner
Files: calc.py
Acceptance:
- `grep -q "b + 1" calc.py`
P
approve PLAN_T.md "$R"
last(){ tail -1 "$RUNS/routes.jsonl" | python3 -I -c 'import json, sys; m = json.load(sys.stdin); print(eval(sys.argv[1]))' "$1"; }
$DP --route direct --label T --note "one file, a clear outcome" --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && [ "$(last '(m["route"], m["ticket"], m["reason"], m["outcome"])')" = "('direct', 'T', 'one file, a clear outcome', None)" ] \
  && ok "R.1 --route direct --label --note appends the route, its ticket and its reason to routes.jsonl" || show "R.1"
$DP --route ask --label T-1 --note "the unit the owner names" --repo "$R" > "$T/out.txt" 2>&1 || setup_failed "--route ask" "$T/out.txt"
$DP --route ask --label T-2 --note "which unit the owner wants" --repo "$R" > "$T/out.txt" 2>&1 || setup_failed "--route ask" "$T/out.txt"
$DP --route plan --label T-1 --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 2 ] && has "--note" && ok "R.2 a route without its reason (--note): exit 2" || show "R.2"
$DP --route direct --note x --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 2 ] && has "--label" && ok "R.3 a route that names no ticket (--plan or --label): exit 2" || show "R.3"
$DP --route plan --plan PLAN_T.md --label T-1 --note "the schema change before its readers" --outcome delivered --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && [ "$(last 'm["plan"], m["label"], m["outcome"], len(m["ticket"]) > 8')" = "('PLAN_T.md', 'T-1', 'delivered', True)" ] \
  && ok "R.4 a route with --plan records the plan's ticket id, the label it links to the plan, and the outcome" || show "R.4"
$DP --report --plan PLAN_T.md --repo "$R" > "$T/out.txt" 2>&1; RC=$?; REPORT=$(sed -n 's/^report: //p' "$T/out.txt")
ROUTES=$([ -f "$REPORT" ] && awk '/^## /{p = ($0 == "## Routes")} p && /^- /' "$REPORT")
[ $RC -eq 0 ] && [ "$ROUTES" = "$(printf -- '- direct: one file, a clear outcome\n- ask: the unit the owner names\n- plan: the schema change before its readers (outcome: delivered)')" ] \
  && ok "R.5 the report lists, in order, the ticket's routes and those of its name (PLAN_T.md: T) and of a linked label" \
  || { show "R.5"; [ -f "$REPORT" ] && cat "$REPORT"; }
N0=$(wc -l < "$RUNS/routes.jsonl")
$DP --route needs-decision --label T-3 --note "two outcomes, no source" --outcome delivered --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 2 ] && has "needs-decision cannot end delivered" && [ "$(wc -l < "$RUNS/routes.jsonl")" = "$N0" ] \
  && ok "R.6 a needs-decision route that ends delivered: exit 2, nothing recorded" || show "R.6"
$DP --route direct --label T-4 --note "one file" --outcome delivered --model opencode-go/qwen --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && [ "$(last 'm["model"]')" = "opencode-go/qwen" ] && has "implemented by opencode-go/qwen" \
  && ok "R.7 --route --model records the model that implemented the ticket" || show "R.7"
fi

finish
