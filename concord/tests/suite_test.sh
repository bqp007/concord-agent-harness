#!/bin/bash
# The old-test check (--suite): the base revision's tests run on the base code and on the candidate code (the checkout's
# files with every test file put back to its base state), each side at its own commit, and each test is decided by its
# two results in each result file: a regression, lost coverage, a pre-existing failure, a fix or kept behaviour, also for
# a test reported more than once or in an XML namespace (S). A regression or a lost test counts as declared only when
# the newest approved revision of the ticket's Test plan names it in a REPLACE or DELETE row with a Source, by its id,
# its exact test file or a name no other test has (D). A suspect makes both sides run
# again: one that the other run keeps is flaky and counts for nothing, also a failure first seen on the second run; one
# the other run does not report, or only skips, stays; no run reuses another run's bytecode (F). A check without the
# ticket's start commit (--base) or that cannot run, a base run whose exit status does not match its results (0: every
# test passed, 1: a test failed), a test the candidate fails that the base did not report, a run that imports the code
# under test from outside its grading copy (also a module the candidate removed), a result file of Python tests from a
# process that did not run the check's probe, and a result file that is no JUnit XML report exit 2 (E).
# --lint names a Test plan row without a Source (L). --route records a route and the model that implemented the ticket,
# refuses a needs-decision route that ends delivered, and --report lists the ticket's routes (with those recorded under
# its name or a label linked to its plan) and its newest old-test result (R). With a `Suite:` line in the repo notes,
# the PR gate withholds REVIEWED until this version of the check ran on the committed head under that line and every
# failing old test is declared by a row that the newest approved Test plan of a ticket whose runs produced the PR still
# holds, and the test report and --suite --plan apply the same rule (G). No network: a fake test runner and a fake gh.
# Run: bash ~/.claude/concord/tests/suite_test.sh   (exit 0 = every check passed)
. "$(dirname "$0")/lib.sh"; sections "S D F E L R G" "$@"; fixture

# The repository's test runner: it imports each tests/test_*.py, runs its test_ functions and writes one JUnit XML file
# into $CONCORD_SUITE_RESULTS, exiting 1 when a test failed. A module that does not import is one errored case named
# after the module. A module with
# PATH_ID = True names its tests after the folder they run in (as pytest parameters built from file paths do), and one
# with PID_ID = True after the runner's process id (a name that changes in every run).
cat > "$T/runner.py" <<'PY'
import glob, importlib.util, os, sys, unittest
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
    tag = ("[%s]" % os.getcwd() if getattr(m, "PATH_ID", False) else
           "[%d]" % os.getpid() if getattr(m, "PID_ID", False) else "")
    for name in sorted(n for n in dir(m) if n.startswith("test_")):
        try:
            getattr(m, name)()
            cases.append((mod, name + tag, ""))
        except unittest.SkipTest:
            cases.append((mod, name + tag, "<skipped/>"))
        except Exception:
            cases.append((mod, name + tag, "<failure/>"))
body = "".join("<testcase classname=%s name=%s>%s</testcase>" % (quoteattr(c), quoteattr(n), x) for c, n, x in cases)
with open(os.path.join(os.environ["CONCORD_SUITE_RESULTS"], "junit.xml"), "w") as fh:
    fh.write("<testsuites><testsuite name='t'>" + body + "</testsuite></testsuites>")
sys.exit(1 if any(x and x != "<skipped/>" for _c, _n, x in cases) else 0)
PY
# The base: calc.py and its tests. test_zero fails on the base and passes once add() adds one; test_old fails everywhere.
BASE_FILES='cp "$T/runner.py" runner.py; mkdir tests
printf "VERSION = 1\ndef add(a, b):\n    return a + b\ndef mul(a, b):\n    return a * b\ndef neg(a):\n    return -a\n" > calc.py
printf "import calc\ndef test_add():\n    assert calc.add(1, 2) == 3\ndef test_mul():\n    assert calc.mul(2, 3) == 6\n" > tests/test_calc.py
printf "def test_zero():\n    assert calc.add(0, 0) == 1\ndef test_old():\n    assert calc.mul(0, 1) == 5\n" >> tests/test_calc.py
printf "from calc import neg\ndef test_neg():\n    assert neg(1) == -1\n" > tests/test_neg.py'
# The candidate of most checks: add() adds one, neg() is gone.
printf 'VERSION = 2\ndef add(a, b):\n    return a + b + 1\ndef mul(a, b):\n    return a * b\n' > "$T/calc_add1.py"
SUITE_LINE='Suite: `python3 runner.py` (tests: tests/**)'
notes(){ printf '# %s: binding facts\n%s\n' "$1" "$2" > "$T/concord/repo-notes/$1.md"; }
# mkrepo [CMD]: a fresh repository with the base files and what CMD makes, and the Suite line in its notes
mkrepo(){ rm -rf "$R"; gitrepo "$R" "$BASE_FILES; ${1:-}"; notes repo "$SUITE_LINE"; }
suite(){ $DP --suite --base HEAD "$@" --repo "$R" > "$T/out.txt" 2>&1; RC=$?; }    # a later --base wins
show(){ bad "$1 (rc $RC)"; sed 's/^/    /' "$T/out.txt" | head -20; }
# plan ACTION SOURCE [EXISTING]: PLAN_T.md, whose Test plan row names the EXISTING tests (default `test_add`) with
# ACTION and SOURCE
plan(){ cat > "$R/PLAN_T.md" <<P
# Plan
## Ticket
\`\`\`text
add() counts from one: add(a, b) returns a + b + 1.
\`\`\`
## Test plan
| Behavior | Existing tests | Action | Home | Source |
|---|---|---|---|---|
| add counts from one | ${3:-\`test_add\`} | $1 | tests/test_calc.py | $2 |

## Phase 1 - add counts from one
Executor: planner
Files: calc.py
Acceptance:
- \`grep -q "b + 1" calc.py\`
P
}

if sel S; then
echo "== S. each old test is decided by its result on the base and on the candidate"
mkrepo
cp "$T/calc_add1.py" "$R/calc.py"
sed -i.bak 's/== 3/== 4/' "$R/tests/test_calc.py" && rm "$R/tests/test_calc.py.bak"        # the candidate rewrites test_add
printf 'def test_new():\n    assert False\n' > "$R/tests/test_new.py"                       # and adds a failing test of its own
state(){ git -C "$R" status --porcelain; cat "$R/calc.py" "$R/tests/test_calc.py"; git -C "$R" worktree list | wc -l; }
BEFORE=$(state); TREE=$(pkg "$R" <<'PY'
from concordlib.tree import capture_tree
print(capture_tree(sys.argv[1]))
PY
); suite
[ $RC -eq 1 ] && line "OLD TESTS: UNDECLARED" "5 old tests" && has "regression 1, lost 1, pre-existing 1, fixed 1, kept 1" \
  && ok "S.1 an undeclared regression: OLD TESTS: UNDECLARED with the count of each decision (exit 1)" || show "S.1"
line "  REGRESSION tests.test_calc::test_add" "passed on the base, fails on the candidate; not declared" \
  && ok "S.2 the candidate's rewrite of test_add is undone: the base's test_add fails on the candidate's code" || show "S.2"
line "  LOST tests.test_neg::test_neg" "missing on the candidate; not declared" \
  && ok "S.3 a test whose module no longer imports is lost coverage" || show "S.3"
line "  FIXED tests.test_calc::test_zero" "failed on the base, passes on the candidate" \
  && ok "S.4 a test that failed on the base and passes on the candidate is reported fixed" || show "S.4"
! has "test_old" && ! has "test_mul" && ! has "test_new" \
  && ok "S.5 pre-existing failures and kept tests are only counted, and the candidate's own new test is not listed" || show "S.5"
[ "$BEFORE" = "$(state)" ] && ok "S.6 the checkout and its worktrees are left as they were" || show "S.6"
HEAD0=$(git -C "$R" rev-parse HEAD); REC=$(ls "$RUNS"/suite/*-"$HEAD0".json 2>/dev/null | head -1); CM=$(mj "$REC" 'm["commit"]')
[ "$REC" = "$RUNS/suite/$CM-$HEAD0.json" ] && [ "$(mj "$REC" 'm["verdict"]')" = UNDECLARED ] && line "record: $REC" "" \
  && [ "$(git -C "$R" rev-parse "$CM^{tree}")" = "$TREE" ] && [ "$(git -C "$R" rev-parse "$CM^")" = "$HEAD0" ] \
  && has "note: the checkout holds changes that are not committed" \
  && ok "S.7 the record is keyed by the candidate commit, here a commit of the uncommitted files on HEAD, and the base commit" \
  || show "S.7 no record $REC"
CHECKED=$(mj "$REC" 'm["checked"]')
[ -z "$(git -C "$R" ls-tree --name-only "$CHECKED" tests/test_new.py)" ] \
  && [ "$(git -C "$R" show "$CHECKED:tests/test_calc.py")" = "$(git -C "$R" show HEAD:tests/test_calc.py)" ] \
  && [ "$(git -C "$R" show "$CHECKED:calc.py")" = "$(cat "$T/calc_add1.py")" ] \
  && ok "S.9 the checked tree is the candidate's code with the base's test files: its rewrite undone, its new test file left out" \
  || show "S.9"
git -C "$R" checkout -q -- . && git -C "$R" clean -qfd; suite
[ $RC -eq 0 ] && line "OLD TESTS: CLEAN" "pre-existing 2, kept 3" && ok "S.8 an unchanged checkout: OLD TESTS: CLEAN (exit 0)" || show "S.8"
# The reports of one test whose parameters print as objects, so that its names differ only in a memory address:
# REPORTS_BASE on the base's code (VERSION 1), REPORTS_CAND on the candidate's, each `<file>:<results>` space-separated,
# one p (pass), s (skip) or f (fail) per report
cat > "$T/reports.py" <<'PY'
import os, sys
sys.path.insert(0, os.getcwd())
import calc
parts = os.environ["REPORTS_BASE" if calc.VERSION == 1 else "REPORTS_CAND"].split()
for n, part in enumerate(parts):
    name, results = part.split(":")
    body = "".join('<testcase classname="tests.test_obj" name="test_obj[&lt;Obj at 0x7f00aa%d%d&gt;]">%s</testcase>'
                   % (n, i, {"p": "", "s": "<skipped/>"}.get(r, "<failure/>")) for i, r in enumerate(results))
    with open(os.path.join(os.environ["CONCORD_SUITE_RESULTS"], name), "w") as fh:
        fh.write("<testsuites><testsuite name='t'>" + body + "</testsuite></testsuites>")
sys.exit(1 if any("f" in part.split(":")[1] for part in parts) else 0)
PY
notes repo "Suite: \`python3 $T/reports.py\` (tests: tests/**)"
export REPORTS_BASE="junit.xml:pf" REPORTS_CAND="junit.xml:ff"; suite; RC0=$RC; cp "$T/out.txt" "$T/dup0.txt"
sed -i.bak 's/VERSION = 1/VERSION = 2/' "$R/calc.py" && rm "$R/calc.py.bak"; suite
[ $RC0 -eq 0 ] && line "OLD TESTS: CLEAN" "kept 1" "$T/dup0.txt" && [ $RC -eq 1 ] && has "regression 1" \
  && line "  REGRESSION tests.test_obj::test_obj" "passed 1 of 2 reports on the base, 0 of 2 on the candidate; not declared" \
  && ok "S.10 a test reported twice whose passing report fails on the candidate is a regression; unchanged, it is kept" \
  || { show "S.10"; cat "$T/dup0.txt"; }
REPORTS_BASE="junit.xml:p" REPORTS_CAND="junit.xml:fp" suite
[ $RC -eq 1 ] && line "  REGRESSION tests.test_obj::test_obj" "passed 1 of 1 reports on the base, 1 of 2 on the candidate" \
  && ok "S.11 a failing report on the candidate is a regression even when a new report of the same id passes" || show "S.11"
REPORTS_BASE="sqlite.xml:p pg.xml:f" REPORTS_CAND="sqlite.xml:f pg.xml:p" suite
[ $RC -eq 1 ] && line "  REGRESSION tests.test_obj::test_obj\[<Obj at 0x?>\] \[sqlite.xml\]" "fails on the candidate" \
  && line "  FIXED tests.test_obj::test_obj\[<Obj at 0x?>\] \[pg.xml\]" "passes on the candidate" \
  && ok "S.12 a test reported from two files (one run per backend) is one test per file: a swap of results shows" || show "S.12"
REPORTS_BASE="sqlite.xml:p" REPORTS_CAND="sqlite.xml:p mysql.xml:p" suite
[ $RC -eq 0 ] && line "OLD TESTS: CLEAN" "kept 1" \
  && ok "S.13 a backend the candidate adds, whose run passes, keeps the test the base reported from one file" || show "S.13"
REPORTS_BASE="sqlite.xml:p pg.xml:p" REPORTS_CAND="sqlite.xml:p" suite
[ $RC -eq 1 ] && line "  LOST tests.test_obj::test_obj\[<Obj at 0x?>\] \[pg.xml\]" "is missing on the candidate" && has "lost 1, kept 1" \
  && ok "S.14 a result file the candidate's run no longer writes loses only that file's tests" || show "S.14"
REPORTS_BASE="sqlite.xml:p" REPORTS_CAND="sqlite.xml:s mysql.xml:p" suite
[ $RC -eq 1 ] && line "  LOST tests.test_obj::test_obj" "passed on the base, is skipped on the candidate" && has "lost 1)" \
  && ok "S.17 each backend keeps its own result: the base's backend skipped on the candidate is lost, though a backend the candidate adds passes" \
  || show "S.17"
unset REPORTS_BASE REPORTS_CAND
unit "S.15 only an address in an object's repr is blanked: distinct hex parameters stay distinct tests" <<'PY'
from concordlib.suite import ADDRESS
assert ADDRESS.sub("0x?", "t[<Obj at 0x7f00aa12>]") == "t[<Obj at 0x?>]"
assert ADDRESS.sub("0x?", "test_color[0xff0000]") == "test_color[0xff0000]"
PY
# A test that reads the version file of the commit it runs at (git show HEAD:VERSION); the candidate changes the file
cat > "$T/test_version.py" <<'PY'
import subprocess, calc
def test_version():
    assert int(subprocess.check_output(["git", "show", "HEAD:VERSION"])) == calc.VERSION
PY
mkrepo 'cp "$T/test_version.py" tests/; printf "1\n" > VERSION'; B0=$(git -C "$R" rev-parse HEAD)
printf '2\n' > "$R/VERSION"; suite; RC0=$RC; cp "$T/out.txt" "$T/ver0.txt"
git -C "$R" commit -qam "VERSION 2"; suite --base "$B0"
[ $RC0 -eq 1 ] && line "  REGRESSION tests.test_version::test_version" "passed on the base, fails on the candidate" "$T/ver0.txt" \
  && [ $RC -eq 1 ] && line "  REGRESSION tests.test_version::test_version" "passed on the base, fails on the candidate" \
  && [ -f "$RUNS/suite/$(git -C "$R" rev-parse HEAD)-$B0.json" ] && [ "$(ls "$RUNS"/suite/*-"$B0".json | wc -l | tr -d ' ')" = 2 ] \
  && ! has "not committed" \
  && ok "S.16 each side runs at its own commit: a test of git show HEAD:VERSION catches the change before and after it is committed, each record under its own candidate commit" \
  || { show "S.16 (before the commit: rc $RC0)"; cat "$T/ver0.txt"; }
# Two result files: smoke.xml, and integration.xml in an XML namespace, whose test_add fails on the candidate
cat > "$T/ns.py" <<'PY'
import os, sys
sys.path.insert(0, os.getcwd())
import calc
out, ok = os.environ["CONCORD_SUITE_RESULTS"], calc.add(1, 2) == 3
with open(os.path.join(out, "smoke.xml"), "w") as fh:
    fh.write('<testsuites><testsuite name="smoke"><testcase classname="tests.smoke" name="test_mul"/></testsuite></testsuites>')
with open(os.path.join(out, "integration.xml"), "w") as fh:
    fh.write('<testsuites xmlns="urn:example:junit"><testsuite name="integration" tests="1"><testcase classname="tests.int"'
             ' name="test_add">%s</testcase></testsuite></testsuites>' % ("" if ok else "<failure/>"))
sys.exit(0 if ok else 1)
PY
mkrepo; notes repo "Suite: \`python3 $T/ns.py\` (tests: tests/**)"; cp "$T/calc_add1.py" "$R/calc.py"; suite
[ $RC -eq 1 ] && line "  REGRESSION tests.int::test_add" "passed on the base, fails on the candidate" && has "regression 1, kept 1)" \
  && ok "S.18 a report in an XML namespace counts: its regression is not left out" || show "S.18"
fi

if sel D; then
echo "== D. a changed expectation is declared only by the approved Test plan, in a REPLACE or DELETE row with a Source"
mkrepo; plan REPLACE 'ticket: "returns a + b + 1"'; approve PLAN_T.md "$R"
cp "$T/calc_add1.py" "$R/calc.py"; printf 'def neg(a):\n    return -a\n' >> "$R/calc.py"   # add() adds one; neg() stays
suite --plan PLAN_T.md
[ $RC -eq 0 ] && line "OLD TESTS: DECLARED" "" \
  && line "  REGRESSION tests.test_calc::test_add" 'declared by the Test plan (REPLACE, Source: ticket: "returns a + b + 1")' \
  && ok "D.1 an approved REPLACE row with a Source declares the change: OLD TESTS: DECLARED (exit 0)" || show "D.1"
suite
[ $RC -eq 1 ] && line "OLD TESTS: UNDECLARED" "" && ok "D.2 without --plan nothing is declared" || show "D.2"
mkrepo; plan REPLACE ''; approve PLAN_T.md "$R"
cp "$T/calc_add1.py" "$R/calc.py"; printf 'def neg(a):\n    return -a\n' >> "$R/calc.py"
suite --plan PLAN_T.md
[ $RC -eq 1 ] && line "  REGRESSION tests.test_calc::test_add" 'not declared: the Test plan row "add counts from one" (REPLACE) names it without a Source' \
  && ok "D.3 a row with no Source declares nothing, and the line says why" || show "D.3"
plan REPLACE 'ticket'; suite --plan PLAN_T.md
[ $RC -eq 1 ] && line "OLD TESTS: UNDECLARED" "" && ok "D.4 a Source written into the plan after its approval declares nothing" || show "D.4"
mkrepo; plan EXTEND 'ticket'; approve PLAN_T.md "$R"
cp "$T/calc_add1.py" "$R/calc.py"; printf 'def neg(a):\n    return -a\n' >> "$R/calc.py"
suite --plan PLAN_T.md
[ $RC -eq 1 ] && line "  REGRESSION tests.test_calc::test_add" "not declared" \
  && ok "D.5 an EXTEND row keeps every old assertion: it declares no failing old test" || show "D.5"
unit "D.6 a cell names a test by its id, by its test file, or by a name no other old test has" <<'PY'
from concordlib.suite import names_test
t = "tests.test_calc.TestAdd::test_add[1-2]"
tests = [t, "tests.test_calc.TestAdd::test_add[3-4]", "tests.test_vec::test_add", "tests.test_calc::test_mul",
         "com.x.CalcTest::testAdd()", "calc > adds one::adds one", "tests.test_hex::test_parse_0x1f"]
files = {"tests/test_calc.py", "tests/test_vec.py", "tests/test_hex.py"}
n = lambda cell, test=t: names_test(cell, test, tests, files)
# a name only this test has (its parameters ignored), qualified as far as it needs
assert n("TestAdd.test_add") and n("tests/test_calc.py::TestAdd::test_add") and n("test_calc.py::TestAdd")
# a test file names every test in it
assert n("tests/test_calc.py") and n("test_mul, tests/test_calc.py")
# a name two tests share names neither, and a folder names no test
assert not n("`test_add`") and not n("test_add", "tests.test_vec::test_add") and not n("tests/") and not n("tests")
# the id as --suite prints it, in backticks, names any test
assert n("`calc > adds one::adds one`", "calc > adds one::adds one") and n("`tests.test_vec::test_add`", "tests.test_vec::test_add")
# an argument list is ignored, and a short hex number is part of a name
assert n("testAdd()", "com.x.CalcTest::testAdd()") and n("CalcTest.testAdd", "com.x.CalcTest::testAdd()")
assert n("test_parse_0x1f", "tests.test_hex::test_parse_0x1f")
assert not n("test_ad") and not n("TestMul.test_add") and not n("none") and not n("test_calc")
PY
unit "D.7 an id in backticks with parameters names only that test; a name without parameters covers all of them" <<'PY'
from concordlib.suite import names_test
tests, files = ["tests.test_calc::test_add[1-2]", "tests.test_calc::test_add[3-4]"], {"tests/test_calc.py"}
assert names_test("`tests.test_calc::test_add[1-2]`", tests[0], tests, files)
assert not names_test("`tests.test_calc::test_add[1-2]`", tests[1], tests, files)
assert names_test("test_add", tests[1], tests, files)
PY
VEC='printf "import calc\ndef test_add():\n    assert calc.add(2, 2) == 4\n" > tests/test_vec.py'
mkrepo "$VEC"; plan REPLACE 'ticket'; approve PLAN_T.md "$R"
cp "$T/calc_add1.py" "$R/calc.py"; printf 'def neg(a):\n    return -a\n' >> "$R/calc.py"
suite --plan PLAN_T.md
[ $RC -eq 1 ] && line "  REGRESSION tests.test_calc::test_add" "not declared" && line "  REGRESSION tests.test_vec::test_add" "not declared" \
  && ok "D.7 a bare name that two old tests share declares neither" || show "D.7"
mkrepo "$VEC"; plan REPLACE 'ticket' '`tests/test_calc.py::test_add`'; approve PLAN_T.md "$R"
cp "$T/calc_add1.py" "$R/calc.py"; printf 'def neg(a):\n    return -a\n' >> "$R/calc.py"
suite --plan PLAN_T.md
[ $RC -eq 1 ] && line "  REGRESSION tests.test_calc::test_add" "declared by the Test plan (REPLACE, Source: ticket)" \
  && line "  REGRESSION tests.test_vec::test_add" "not declared" \
  && ok "D.8 a qualified name declares its own test only" || show "D.8"
mkrepo; plan DELETE 'ticket' '`tests/test_neg.py`'; approve PLAN_T.md "$R"
printf 'VERSION = 1\ndef add(a, b):\n    return a + b\ndef mul(a, b):\n    return a * b\n' > "$R/calc.py"     # neg() is gone
suite --plan PLAN_T.md
[ $RC -eq 0 ] && line "OLD TESTS: DECLARED" "lost 1" && line "  LOST tests.test_neg::test_neg" "declared by the Test plan (DELETE, Source: ticket)" \
  && ok "D.9 an approved DELETE row with a Source declares the lost tests of the file it names" || show "D.9"
# The base adds api.py, tests/test_api.py and, in the folder of the same name beside it, tests/test_api/test_admin.py;
# a runner that also collects the test files in folders under tests/ runs them all.
sed 's|glob.glob("tests/test_\*\.py")|glob.glob("tests/**/test_*.py", recursive=True)|' "$T/runner.py" > "$T/deep.py"
mkrepo 'printf "def get():\n    return 1\n" > api.py; mkdir tests/test_api
printf "import api\ndef test_get():\n    assert api.get() == 1\n" > tests/test_api.py
printf "import api\ndef test_admin():\n    assert api.get() == 1\n" > tests/test_api/test_admin.py'
notes repo "Suite: \`python3 $T/deep.py\` (tests: tests/**)"
plan DELETE 'ticket' '`tests/test_api.py`'; approve PLAN_T.md "$R"
printf 'def get():\n    return 2\n' > "$R/api.py"; suite --plan PLAN_T.md
[ $RC -eq 1 ] && line "OLD TESTS: UNDECLARED" "regression 2" \
  && line "  REGRESSION tests.test_api::test_get" "declared by the Test plan (DELETE, Source: ticket)" \
  && line "  REGRESSION tests.test_api.test_admin::test_admin" "not declared" \
  && ok "D.10 a test file declares the tests of that one base file: tests/test_api.py none of tests/test_api/ (exit 1)" \
  || show "D.10"
unit "D.11 a test file is the base file of a path, or of a file name no other base file has; it names the tests its module path holds" <<'PY'
from concordlib.suite import names_test
files = {"api.py", "tests/test_api.py", "tests/test_api/test_admin.py"}
tests = ["tests.test_api::test_get", "tests.test_api::test_admin", "tests.test_api.TestUsers::test_list",
         "tests.test_api.test_admin::test_admin"]
n = lambda cell, test: names_test(cell, test, tests, files)
# the path names every test of that file, its test function test_admin included, and none in the folder beside it
assert n("tests/test_api.py", tests[0]) and n("tests/test_api.py", tests[1]) and n("tests/test_api.py", tests[2])
assert not n("tests/test_api.py", tests[3]) and n("`tests/test_api/test_admin.py`", tests[3])
assert not n("tests/test_api/test_admin.py", tests[1])
# with ::, the tests of that file under the class or name it gives
assert n("test_api.py::TestUsers", tests[2]) and not n("test_api.py::TestUsers", tests[0])
assert n("tests/test_api.py::test_admin", tests[1]) and not n("tests/test_api.py::test_admin", tests[3])
# a path the base does not hold whole names nothing
assert not n("test_api/test_admin.py", tests[3]) and not n("tests/test_gone.py", tests[0])
# a test whose id maps to no base file (a runner run in tests/ names it test_api::test_get) is named by its id or name only
sub = ["test_api::test_get"]
assert not names_test("test_api.py", sub[0], sub, files)
assert names_test("`test_api::test_get`", sub[0], sub, files) and names_test("test_get", sub[0], sub, files)
PY
unit "D.12 a file name that two base files share names the tests of neither; the path of each names its own" <<'PY'
from concordlib.suite import names_test
files = {"tests/unit/test_calc.py", "tests/e2e/test_calc.py"}
tests = ["tests.unit.test_calc::test_add", "tests.e2e.test_calc::test_add"]
assert not any(names_test(cell, t, tests, files) for t in tests for cell in ("test_calc.py", "test_calc.py::test_add"))
assert names_test("tests/unit/test_calc.py", tests[0], tests, files)
assert not names_test("tests/unit/test_calc.py", tests[1], tests, files)
PY
fi

if sel F; then
echo "== F. a suspect that passes on a second run of both sides is flaky"
cat > "$T/test_flaky.py" <<'PY'
import os, calc
def test_flaky():
    mark = os.path.join(os.environ["FLAKY_DIR"], "ran")
    if calc.VERSION == 2 and not os.path.exists(mark):
        open(mark, "w").close()
        assert False
PY
mkrepo 'cp "$T/test_flaky.py" tests/'; mkdir -p "$T/flaky"
sed -i.bak 's/VERSION = 1/VERSION = 2/' "$R/calc.py" && rm "$R/calc.py.bak"
FLAKY_DIR="$T/flaky" suite
[ $RC -eq 0 ] && line "OLD TESTS: CLEAN" "flaky 1" && line "  FLAKY tests.test_flaky::test_flaky" "second run" && [ -f "$T/flaky/ran" ] \
  && ok "F.1 a test that failed once on the candidate and passed on the second run is flaky and blocks nothing" || show "F.1"
printf 'import calc\nPATH_ID = True\ndef test_version():\n    assert calc.VERSION == 1\n' > "$T/test_path.py"
mkrepo 'cp "$T/test_path.py" tests/'
sed -i.bak 's/VERSION = 1/VERSION = 2/' "$R/calc.py" && rm "$R/calc.py.bak"
suite
[ $RC -eq 1 ] && line "OLD TESTS: UNDECLARED" "regression 1" && line "  REGRESSION tests.test_path::test_version" "fails on the candidate" \
  && ok "F.2 a test named after the folder it runs in has one name in every run: its regression counts (exit 1)" || show "F.2"
printf 'PID_ID = True\ndef test_pid():\n    pass\n' > "$T/test_pid.py"
mkrepo 'cp "$T/test_pid.py" tests/'; suite
[ $RC -eq 1 ] && line "  LOST tests.test_pid::test_pid" "is missing on the candidate; not declared" \
  && ok "F.3 a test whose name changes in every run is lost, not flaky: a second run that does not report a test cannot clear it" \
  || show "F.3"
# A bytecode cache keyed by the source file's path, as a shared PYTHONPYCACHEPREFIX is: what one run compiled is reused.
cat > "$T/test_a_cache.py" <<'PY'
import importlib.util, os, py_compile
src = os.path.join(os.getcwd(), "calc.py")
pyc = importlib.util.cache_from_source(src)
if not os.path.exists(pyc):
    py_compile.compile(src, cfile=pyc, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
import calc
def test_version():
    assert calc.VERSION == 1
PY
mkrepo 'cp "$T/test_a_cache.py" tests/'
sed -i.bak 's/VERSION = 1/VERSION = 2/' "$R/calc.py" && rm "$R/calc.py.bak"
PYTHONPYCACHEPREFIX="$T/pyc" suite
[ $RC -eq 1 ] && line "  REGRESSION tests.test_a_cache::test_version" "fails on the candidate" \
  && ok "F.4 each run has a bytecode cache of its own: the candidate never runs bytecode compiled from the base's files" \
  || show "F.4"
cat > "$T/test_env.py" <<'PY'
import os, unittest, calc
def test_env():
    mark = os.path.join(os.environ["SKIP_DIR"], "base-ran")
    if calc.VERSION == 2:
        assert False
    if os.path.exists(mark):
        raise unittest.SkipTest("an environment the second base run lacks")
    open(mark, "w").close()
PY
mkrepo 'cp "$T/test_env.py" tests/'; mkdir -p "$T/skip"
sed -i.bak 's/VERSION = 1/VERSION = 2/' "$R/calc.py" && rm "$R/calc.py.bak"
SKIP_DIR="$T/skip" suite
[ $RC -eq 1 ] && line "  REGRESSION tests.test_env::test_env" "fails on the candidate" \
  && ok "F.5 a suspect that the second base run only skips stays: a skip is no evidence that the candidate keeps it" || show "F.5"
# test_a fails on the first candidate run only, test_b on the second only
cat > "$T/test_ab.py" <<'PY'
import os, calc
def mark(name):
    return os.path.join(os.environ["AB_DIR"], name)
def test_a():
    if calc.VERSION == 2 and not os.path.exists(mark("a")):
        open(mark("a"), "w").close()
        assert False
def test_b():
    if calc.VERSION == 2:
        if os.path.exists(mark("b")):
            assert False
        open(mark("b"), "w").close()
PY
mkrepo 'cp "$T/test_ab.py" tests/'; mkdir -p "$T/ab"
sed -i.bak 's/VERSION = 1/VERSION = 2/' "$R/calc.py" && rm "$R/calc.py.bak"
AB_DIR="$T/ab" suite
[ $RC -eq 0 ] && has "flaky 2" && line "  FLAKY tests.test_ab::test_a" "fails on the candidate; a second run of both sides: passed on the base, passes" \
  && line "  FLAKY tests.test_ab::test_b" "passes on the candidate; a second run of both sides: passed on the base, fails on the candidate" \
  && ok "F.6 a failure first seen on the second run counts too: each test that failed in one candidate run is listed flaky" \
  || show "F.6"
fi

if sel E; then
echo "== E. a check that cannot run exits 2"
mkrepo; rm -f "$T/concord/repo-notes/repo.md"; suite
[ $RC -eq 2 ] && has 'Suite: `<command>` (tests: <globs>)' && ok "E.1 no Suite: line in the repo notes: exit 2, naming the line to add" || show "E.1"
notes repo 'Suite: `python3 runner.py`'; suite
[ $RC -eq 2 ] && has "(tests: <globs>)" && ok "E.2 a Suite: line without its test files: exit 2" || show "E.2"
notes repo 'Suite: `true` (tests: tests/**)'; suite
[ $RC -eq 2 ] && has "no test passed on the base" && [ ! -e "$RUNS/suite" ] \
  && ok "E.3 a command that reports no test on the base: exit 2, no record" || show "E.3"
notes repo "$SUITE_LINE"; suite --base no-such-rev
[ $RC -eq 2 ] && has "no-such-rev" && ok "E.4 a --base that names no commit: exit 2" || show "E.4"
notes repo 'Suite: `python3 runner.py` (tests: test/**)'; suite
[ $RC -eq 2 ] && has "match no file of the base" && [ ! -e "$RUNS/suite" ] \
  && ok "E.5 test globs that match no file of the base: exit 2, since the candidate's own tests would run" || show "E.5"
cat > "$T/abort.py" <<'PY'
import os
with open(os.path.join(os.environ["CONCORD_SUITE_RESULTS"], "junit.xml"), "w") as fh:
    fh.write('<testsuites><testsuite name="t"><testcase classname="" name="tests.test_calc">'
             '<error message="collection failure"/></testcase></testsuite></testsuites>')
PY
notes repo "Suite: \`python3 $T/abort.py\` (tests: tests/**)"; suite
[ $RC -eq 2 ] && has "no test passed on the base" && has "1 reported" && [ ! -e "$RUNS/suite" ] \
  && ok "E.6 a base run whose only result is an error (a runner that stops at a collection error): exit 2, no record" || show "E.6"
notes repo "$(printf '%4500s' '' | tr ' ' x)
$SUITE_LINE"; suite
[ $RC -eq 0 ] && line "OLD TESTS: CLEAN" "" \
  && ok "E.7 a Suite: line past the 4000 characters of notes that executors read still counts" || show "E.7"
# A run that stops with an error after its first result, which passes: on the candidate, or with PARTIAL_ALWAYS on both
cat > "$T/partial.py" <<'PY'
import os, sys
sys.path.insert(0, os.getcwd())
import calc
with open(os.path.join(os.environ["CONCORD_SUITE_RESULTS"], "junit.xml"), "w") as fh:
    fh.write('<testsuites><testsuite name="t"><testcase classname="tests.test_calc" name="test_add"/></testsuite></testsuites>')
sys.exit(int(os.environ.get("PARTIAL_RC", "3")) if calc.VERSION == 2 or os.environ.get("PARTIAL_ALWAYS") else 0)
PY
mkrepo; notes repo "Suite: \`python3 $T/partial.py\` (tests: tests/**)"; PARTIAL_ALWAYS=1 suite
[ $RC -eq 2 ] && has "exited 3 on the base" && has "a run that did not finish" && [ ! -e "$RUNS/suite" ] \
  && ok "E.8 a base run that exits other than 0 or 1 (a crash or an interruption): exit 2, no record" || show "E.8"
PARTIAL_ALWAYS=1 PARTIAL_RC=1 suite
[ $RC -eq 2 ] && has "exited 1 on the base but reported no failing test" && [ ! -e "$RUNS/suite" ] \
  && ok "E.11 a base run that exits 1 with no failing test (a coverage threshold, say): exit 2, no record" || show "E.11"
sed -i.bak 's/VERSION = 1/VERSION = 2/' "$R/calc.py" && rm "$R/calc.py.bak"; suite
[ $RC -eq 0 ] && line "OLD TESTS: CLEAN" "kept 1" \
  && ok "E.9 a candidate run's exit status is no evidence: one that exits 3 but passes every old test keeps them" || show "E.9"
# A runner that imports the code under test from the checkout ($CHECKOUT first on its path), as an editable install of
# the checkout or a PYTHONPATH that points at it does: both sides would run the checkout's code.
cat > "$T/leak.py" <<'PY'
import os, sys
sys.path.insert(0, os.environ["CHECKOUT"])
import calc
cases = [("test_mul", calc.mul(2, 3) == 6), ("test_add", calc.add(1, 2) == 3)]
body = "".join('<testcase classname="tests.test_calc" name="%s">%s</testcase>' % (n, "" if ok else "<failure/>")
               for n, ok in cases)
with open(os.path.join(os.environ["CONCORD_SUITE_RESULTS"], "junit.xml"), "w") as fh:
    fh.write("<testsuites><testsuite name='t'>" + body + "</testsuite></testsuites>")
PY
mkrepo; notes repo "Suite: \`python3 $T/leak.py\` (tests: tests/**)"; cp "$T/calc_add1.py" "$R/calc.py"
CHECKOUT="$R" suite
[ $RC -eq 2 ] && has "imported the tree's code from outside its grading copy (calc from " && has "/calc.py)" \
  && [ ! -e "$RUNS/suite" ] \
  && ok "E.10 a run that imports the code under test from the checkout, not its grading copy: exit 2, no record" || show "E.10"
notes repo "Suite: \`PYTHONDONTWRITEBYTECODE=1 python3 -B $T/leak.py\` (tests: tests/**)"; CHECKOUT="$R" suite
[ $RC -eq 2 ] && has "imported the tree's code from outside its grading copy (calc from " \
  && ok "E.12 the import check needs no bytecode: a run under python -B that imports from the checkout exits 2" || show "E.12"
mkdir -p "$T/installed"; git -C "$R" show HEAD:calc.py > "$T/installed/calc.py"
notes repo "Suite: \`python3 $T/leak.py\` (tests: tests/**)"; CHECKOUT="$T/installed" suite
[ $RC -eq 2 ] && has "installed/calc.py)" \
  && ok "E.13 a run that imports the code under test from any other folder (an installed copy, the main checkout) exits 2" \
  || show "E.13"
mkrepo; notes repo 'Suite: `python3 -I runner.py` (tests: tests/**)'; suite
[ $RC -eq 2 ] && has "no Python process of it ran the check's import probe" && [ ! -e "$RUNS/suite" ] \
  && ok "E.14 a run that reports Python tests without running the import probe (python -I): exit 2, no record" || show "E.14"
mkdir -p "$T/site"; printf 'open(%s, "w").close()\n' "'$T/site/ran'" > "$T/site/sitecustomize.py"
notes repo "$(printf 'Suite: `PYTHONPATH=$PYTHONPATH:%s python3 runner.py` (tests: tests/**)' "$T/site")"; suite
[ $RC -eq 0 ] && line "OLD TESTS: CLEAN" "pre-existing 2" && [ -f "$T/site/ran" ] \
  && ok "E.15 the import probe runs the sitecustomize it shadows" || show "E.15"
mkrepo; notes repo 'Suite: `python3 runner.py; true` (tests: tests/**)'; suite
[ $RC -eq 2 ] && has "exited 0 on the base although a test failed" && [ ! -e "$RUNS/suite" ] \
  && ok "E.16 a base run that exits 0 although a test failed (a masked exit status): exit 2, no record" || show "E.16"
# A run that stops with a crash after a pre-existing failure, on the base only, before it reports test_add
cat > "$T/crash.py" <<'PY'
import os, sys
sys.path.insert(0, os.getcwd())
import calc
cases = [("test_mul", calc.mul(2, 3) == 6), ("test_old", False)] + ([("test_add", calc.add(1, 2) == 3)] if calc.VERSION == 2 else [])
body = "".join('<testcase classname="tests.test_calc" name="%s">%s</testcase>' % (n, "" if ok else "<failure/>") for n, ok in cases)
with open(os.path.join(os.environ["CONCORD_SUITE_RESULTS"], "junit.xml"), "w") as fh:
    fh.write("<testsuites><testsuite name='t'>" + body + "</testsuite></testsuites>")
sys.exit(134 if calc.VERSION == 1 else 1)
PY
mkrepo; notes repo "Suite: \`python3 $T/crash.py\` (tests: tests/**)"; cp "$T/calc_add1.py" "$R/calc.py"; suite
[ $RC -eq 2 ] && has "exited 134 on the base" && [ ! -e "$RUNS/suite" ] \
  && ok "E.17 a pre-existing failure does not hide a base run that crashed (exit 134): exit 2, no record" || show "E.17"
# Two steps, `a; b`: on the base, step a crashes before it reports test_add and step b exits 0
cat > "$T/step.py" <<'PY'
import os, sys
sys.path.insert(0, os.getcwd())
import calc
step = sys.argv[1]
if step == "a" and calc.VERSION == 1:
    sys.exit(3)
name, ok = ("test_add", calc.add(1, 2) == 3) if step == "a" else ("test_mul", calc.mul(2, 3) == 6)
with open(os.path.join(os.environ["CONCORD_SUITE_RESULTS"], step + ".xml"), "w") as fh:
    fh.write('<testsuites><testsuite name="t"><testcase classname="tests.test_calc" name="%s">%s</testcase>'
             '</testsuite></testsuites>' % (name, "" if ok else "<failure/>"))
sys.exit(0 if ok else 1)
PY
notes repo "Suite: \`python3 $T/step.py a; python3 $T/step.py b\` (tests: tests/**)"; suite
[ $RC -eq 2 ] && has "the candidate fails tests that the base run did not report (tests.test_calc::test_add)" \
  && [ ! -e "$RUNS/suite" ] \
  && ok "E.18 a test the candidate fails that the base run did not report (a step that crashed on the base): exit 2" \
  || show "E.18"
mkrepo 'printf "X = 1\n" > calendar.py'
notes repo "$(printf 'Suite: `python3 -c "import sys; sys.path.remove(%s); import calendar"; python3 runner.py` (tests: tests/**)' "''")"
suite
[ $RC -eq 0 ] && line "OLD TESTS: CLEAN" "" \
  && ok "E.19 the standard library's module of a name the tree also has (calendar) is no import from outside the copy" \
  || show "E.19"
mkrepo; S0=$(git -C "$R" rev-parse HEAD); cp "$T/calc_add1.py" "$R/calc.py"; git -C "$R" commit -qam "the work, committed"
$DP --suite --repo "$R" > "$T/out.txt" 2>&1; RC0=$?; cp "$T/out.txt" "$T/nobase.txt"; suite --base "$S0"
[ $RC0 -eq 2 ] && grep -qF -- "--suite needs --base <commit>" "$T/nobase.txt" && [ $RC -eq 1 ] && has "regression 1, lost 1" \
  && ok "E.20 --suite needs the ticket's start commit (exit 2 without --base); given it, work committed since keeps its comparison" \
  || { show "E.20 (without --base: rc $RC0)"; cat "$T/nobase.txt"; }
mkrepo; rm "$R/calc.py"; mkdir -p "$T/inst"; git -C "$R" show HEAD:calc.py > "$T/inst/calc.py"
notes repo "$(printf 'Suite: `PYTHONPATH=$PYTHONPATH:%s python3 runner.py` (tests: tests/**)' "$T/inst")"; suite
[ $RC -eq 2 ] && has "the candidate run imported the tree's code from outside its grading copy (calc from " && has "inst/calc.py)" \
  && ok "E.21 a module the candidate removes stays watched: a candidate run that imports an installed copy of it exits 2" \
  || show "E.21"
printf 'import subprocess, sys\nsys.exit(subprocess.call([sys.executable, "-I", "runner.py"]))\n' > "$T/launch.py"
mkrepo; notes repo "Suite: \`python3 $T/launch.py\` (tests: tests/**)"; suite
[ $RC -eq 2 ] && has "result file junit.xml came from a process that did not run the check's import probe" && [ ! -e "$RUNS/suite" ] \
  && ok "E.22 a result file that an isolated worker wrote exits 2, though the launcher that started it ran the probe" || show "E.22"
JS='<testsuites><testsuite name="js"><testcase classname="Button" name="renders"/></testsuite></testsuites>'
notes repo "Suite: \`printf '%s' '$JS' > \"\$CONCORD_SUITE_RESULTS/js.xml\"; python3 runner.py\` (tests: tests/**)"; suite
[ $RC -eq 0 ] && line "OLD TESTS: CLEAN" "kept 4" \
  && ok "E.23 a result file of tests from no Python test file needs no probe: another program may write it" || show "E.23"
mkrepo; notes repo "Suite: \`printf '<report/>' > \"\$CONCORD_SUITE_RESULTS/junk.xml\"; python3 runner.py\` (tests: tests/**)"; suite; RC0=$RC
cp "$T/out.txt" "$T/junk.txt"
notes repo "Suite: \`printf '<testsuite tests=\"2\"><test name=\"x\"/></testsuite>' > \"\$CONCORD_SUITE_RESULTS/other.xml\"; python3 runner.py\` (tests: tests/**)"
suite
[ $RC0 -eq 2 ] && grep -qF "junk.xml, written by the Suite command, is no JUnit XML report (its root element is <report>)" "$T/junk.txt" \
  && [ $RC -eq 2 ] && has "other.xml, written by the Suite command, says it holds tests, but the check reads no <testcase>" \
  && [ ! -e "$RUNS/suite" ] \
  && ok "E.24 a result file whose results cannot be accounted for (another XML format) exits 2, no record" \
  || { show "E.24 (the <report> file: rc $RC0)"; cat "$T/junk.txt"; }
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
| sub | none | ADD | tests/test_sub.py | ticket line 2 |

## Phase 1 - sub
Executor: planner
Files: calc.py
Acceptance:
- `grep -q sub calc.py`
P
$DP --lint 1 --plan PLAN_T.md --repo "$R" > "$T/out.txt" 2>&1
line "PLAN LINT" 'Test plan row "add" (REPLACE) names no Source' && ! line "PLAN LINT" 'row "mul"' && ! line "PLAN LINT" 'row "sub"' \
  && ok "L.1 a REPLACE row with a '-' Source is linted; a KEEP row and a sourced ADD row are not" || show "L.1"
sed -i.bak -e 's/ Source |$/ |/; s/|---|---|---|---|---|/|---|---|---|---|/; s/ | ticket line 2 |$/ |/; s/ | - |$/ |/; s/ | |$/ |/' "$R/PLAN_T.md"
$DP --lint 1 --plan PLAN_T.md --repo "$R" > "$T/out.txt" 2>&1
line "PLAN LINT" 'Test plan row "sub" (ADD) names no Source' && ! line "PLAN LINT" 'row "mul"' \
  && ok "L.2 a table without a Source column: every row that is not KEEP is linted" || show "L.2"
cat > "$R/PLAN_T.md" <<'P'
# Plan
## Test plan
| Behavior | Existing tests | Action | Home | Source |
|---|---|---|---|---|
| div | test_div | REPLACE | tests/test_calc.py | n/a |
| pow | test_pow | DELETE | tests/test_calc.py | — |
| mod | test_mod | EXTEND | tests/test_calc.py | <the ticket, an owner decision, a public interface, a real caller or an existing test> |

## Phase 1 - div
Executor: planner
Files: calc.py
Acceptance:
- `grep -q div calc.py`
P
$DP --lint 1 --plan PLAN_T.md --repo "$R" > "$T/out.txt" 2>&1
line "PLAN LINT" 'row "div" (REPLACE) names no Source' && line "PLAN LINT" 'row "pow" (DELETE) names no Source' \
  && line "PLAN LINT" 'row "mod" (EXTEND) names no Source' \
  && ok "L.3 a placeholder (n/a, a dash, the template's text) is no Source" || show "L.3"
fi

if sel R; then
echo "== R. --route records a route; --report lists the ticket's routes and its newest old-test result"
mkrepo; plan REPLACE 'ticket'; approve PLAN_T.md "$R"
cp "$T/calc_add1.py" "$R/calc.py"; printf 'def neg(a):\n    return -a\n' >> "$R/calc.py"
suite --plan PLAN_T.md; [ $RC -eq 0 ] || setup_failed "--suite --plan" "$T/out.txt"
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
$DP --route sideways --label T-1 --note x --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 2 ] && ok "R.4 an unknown route: exit 2" || show "R.4"
$DP --route plan --plan PLAN_T.md --label T-1 --note "the schema change before its readers" --outcome delivered --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && [ "$(last 'm["plan"], m["label"], m["outcome"], len(m["ticket"]) > 8')" = "('PLAN_T.md', 'T-1', 'delivered', True)" ] \
  && ok "R.5 a route with --plan records the plan's ticket id, the label it links to the plan, and the outcome" || show "R.5"
$DP --report --plan PLAN_T.md --repo "$R" > "$T/out.txt" 2>&1; RC=$?; REPORT=$(sed -n 's/^report: //p' "$T/out.txt")
ROUTES=$([ -f "$REPORT" ] && awk '/^## /{p = ($0 == "## Routes")} p && /^- /' "$REPORT")
[ $RC -eq 0 ] && [ "$ROUTES" = "$(printf -- '- direct: one file, a clear outcome\n- ask: the unit the owner names\n- plan: the schema change before its readers (outcome: delivered)')" ] \
  && grep -q '^## Old tests' "$REPORT" && grep -q '^OLD TESTS: DECLARED' "$REPORT" \
  && grep -qF -- '- REGRESSION tests.test_calc::test_add: passed on the base, fails on the candidate; declared by the Test plan (REPLACE, Source: ticket)' "$REPORT" \
  && ok "R.6 the report lists, in order, the ticket's routes and those of its name (PLAN_T.md: T) and of a linked label, and its newest old-test result" \
  || { show "R.6"; [ -f "$REPORT" ] && cat "$REPORT"; }
N0=$(wc -l < "$RUNS/routes.jsonl")
$DP --route needs-decision --label T-3 --note "two outcomes, no source" --outcome delivered --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 2 ] && has "needs-decision cannot end delivered" && [ "$(wc -l < "$RUNS/routes.jsonl")" = "$N0" ] \
  && ok "R.7 a needs-decision route that ends delivered: exit 2, nothing recorded" || show "R.7"
$DP --route direct --label T-4 --note "one file" --outcome delivered --model opencode-go/qwen --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && [ "$(last 'm["model"]')" = "opencode-go/qwen" ] && has "implemented by opencode-go/qwen" \
  && ok "R.8 --route --model records the model that implemented the ticket" || show "R.8"
fi

if sel G; then
echo "== G. with a Suite: line, the PR gate withholds REVIEWED until the old-test check passed on the head"
. "$SRC/tests/lib_pr.sh"; origin "$BASE_FILES"
VERDICT=PASS runpr 71 low calc.py 'echo "# kept" >> calc.py'
FAKE_JSON="$T/clean.txt" flash 71 fake/m --tier low || setup_failed "review of PR 71" "$T/out.txt"
st 71; RC0=$RC; cp "$T/out.txt" "$T/st0.txt"
notes clone "$SUITE_LINE"; st 71
[ $RC0 -eq 0 ] && grep -q "REVIEWED at low" "$T/st0.txt" && ! grep -q "OLD TESTS" "$T/st0.txt" \
  && [ $RC -eq 1 ] && line "CURRENT HEAD" "OLD TESTS OPEN (not run on this head)" \
  && has "OLD TESTS: NOT RUN" && has "concord.py --suite --base $(git -C "$C" rev-parse main | cut -c1-12)" \
  && ok "G.1 a reviewed head with no old-test result: OLD TESTS OPEN, naming the --suite command (exit 1); without the Suite line, REVIEWED" \
  || { show "G.1 (without the Suite line: rc $RC0)"; cat "$T/st0.txt"; }
check_head(){ git -C "$C" checkout -q --detach "$(hd "$1")" && $DP --suite --base main "${@:2}" --repo "$C" > "$T/suite.txt" 2>&1
  SRC_RC=$?; git -C "$C" checkout -q main; }                                    # N [ARGS of --suite]
check_head 71; st 71
[ $SRC_RC -eq 0 ] && [ $RC -eq 0 ] && line "CURRENT HEAD" "REVIEWED at low" && has "OLD TESTS: CLEAN" \
  && ok "G.2 after a clean old-test check of the head: REVIEWED, with the OLD TESTS line (exit 0)" || show "G.2 (suite rc $SRC_RC)"
VERDICT=PASS runpr 72 low calc.py 'cp "$T/calc_add1.py" calc.py; printf "def neg(a):\n    return -a\n" >> calc.py'
FAKE_JSON="$T/clean.txt" flash 72 fake/m --tier low || setup_failed "review of PR 72" "$T/out.txt"
check_head 72; st 72
[ $SRC_RC -eq 1 ] && [ $RC -eq 1 ] && line "CURRENT HEAD" "OLD TESTS OPEN (undeclared: tests.test_calc::test_add)" \
  && has "OLD TESTS: UNDECLARED" && ok "G.3 an undeclared regression on the head: OLD TESTS OPEN naming the test (exit 1)" || show "G.3 (suite rc $SRC_RC)"
VERDICT=PASS runpr 73 low calc.py 'echo "# other" >> calc.py'; st 73
[ $RC -eq 1 ] && line "CURRENT HEAD" "UNREVIEWED" && ! line "CURRENT HEAD" "OLD TESTS OPEN" && has "OLD TESTS: NOT RUN" \
  && ok "G.4 an unreviewed file comes first: UNREVIEWED, and the OLD TESTS line still says the check is open" || show "G.4"
notes clone 'Suite: `python3 runner.py` (tests: tests/**, runner.py)'; st 71
[ $RC -eq 1 ] && line "CURRENT HEAD" "OLD TESTS OPEN (run under another Suite line)" && has "concord.py --suite --base" \
  && ok "G.5 a record made under another Suite line is no evidence for the current one: OLD TESTS OPEN (exit 1)" || show "G.5"
notes clone "$SUITE_LINE"
# plan72 ACTION: PR 72's own plan (its run's ticket) with a Test plan row for test_add with ACTION
cp "$C/.claude/PLAN_72.md" "$T/plan72.md"
plan72(){ cp "$T/plan72.md" "$C/.claude/PLAN_72.md"
  printf '\n## Test plan\n| Behavior | Existing tests | Action | Home | Source |\n|---|---|---|---|---|\n| add counts from one | `test_add` | %s | tests/test_calc.py | ticket |\n' \
    "$1" >> "$C/.claude/PLAN_72.md"; }
plan72 REPLACE; approve .claude/PLAN_72.md "$C"; check_head 72 --plan .claude/PLAN_72.md; st 72; RC0=$RC; cp "$T/out.txt" "$T/st0.txt"
plan72 KEEP; approve .claude/PLAN_72.md "$C"; plan72 REPLACE; st 72              # the earlier approved text, put back
[ $SRC_RC -eq 0 ] && [ $RC0 -eq 0 ] && line "CURRENT HEAD" "REVIEWED at low" "$T/st0.txt" \
  && [ $RC -eq 1 ] && line "CURRENT HEAD" "OLD TESTS OPEN (undeclared: tests.test_calc::test_add)" && has "OLD TESTS: UNDECLARED" \
  && line "  REGRESSION tests.test_calc::test_add" "revision 2 of .claude/PLAN_72.md declared it, but the newest approved revision 3 no longer holds the row" \
  && has "To declare a test again" \
  && ok "G.6 a declaration counts while the newest approved revision of its ticket's Test plan holds its row, whatever the plan file holds" \
  || { show "G.6 (suite rc $SRC_RC, first gate rc $RC0)"; cat "$T/st0.txt"; }
plan REPLACE 'ticket'; approve PLAN_T.md "$C"; check_head 72 --plan PLAN_T.md; st 72
[ $SRC_RC -eq 0 ] && [ $RC -eq 1 ] && line "CURRENT HEAD" "OLD TESTS OPEN (undeclared: tests.test_calc::test_add)" \
  && line "  REGRESSION tests.test_calc::test_add" "belongs to a ticket with no run in this pull request" \
  && ok "G.7 a declaration by the plan of a ticket that has no run in the pull request does not count" || show "G.7 (suite rc $SRC_RC)"
for f in "$RUNS"/suite/*.json; do
  python3 -I -c 'import json, sys; m = json.load(open(sys.argv[1])); m["v"] = 1; json.dump(m, open(sys.argv[1], "w"))' "$f"; done
st 71
[ $RC -eq 1 ] && line "CURRENT HEAD" "OLD TESTS OPEN (run by an earlier version of the check)" \
  && ok "G.8 a record made by an earlier version of the check does not count" || show "G.8"
# Ticket 72 now holds revision 2 (REPLACE) and revision 3 (KEEP). An approval of a text approved before adds no
# revision; the revision of the text approved last is the newest approved one.
rev_of(){ sed -n 's/^plan verdict APPROVE recorded: \(revision [0-9]*\) .*/\1/p' "$T/approve.out"; }   # of the last approve
plan72 DELETE; approve .claude/PLAN_72.md "$C"; A1=$(rev_of); check_head 72 --plan .claude/PLAN_72.md; st 72; RC0=$RC
cp "$T/out.txt" "$T/st0.txt"; plan72 KEEP; approve .claude/PLAN_72.md "$C"; A2=$(rev_of); st 72
[ "$A1" = "revision 4" ] && [ $SRC_RC -eq 0 ] && [ $RC0 -eq 0 ] && line "CURRENT HEAD" "REVIEWED at low" "$T/st0.txt" \
  && [ "$A2" = "revision 3" ] && [ $RC -eq 1 ] && line "CURRENT HEAD" "OLD TESTS OPEN (undeclared: tests.test_calc::test_add)" \
  && line "  REGRESSION tests.test_calc::test_add" "revision 4 of .claude/PLAN_72.md declared it, but the newest approved revision 3 no longer holds the row" \
  && ok "G.9 the KEEP text approved again withdraws the declaration of the newer revision 4, though it adds no revision" \
  || { show "G.9 ($A1, then $A2; suite rc $SRC_RC, first gate rc $RC0)"; cat "$T/st0.txt"; }
plan72 REPLACE; approve .claude/PLAN_72.md "$C"; A1=$(rev_of); check_head 72 --plan .claude/PLAN_72.md; st 72
[ "$A1" = "revision 2" ] && [ $SRC_RC -eq 0 ] && [ $RC -eq 0 ] && line "CURRENT HEAD" "REVIEWED at low" \
  && has "declared by the Test plan (REPLACE, Source: ticket)" \
  && ok "G.10 the REPLACE text approved again declares again, though the newer revisions 3 and 4 do not hold its row" \
  || show "G.10 ($A1; suite rc $SRC_RC)"
# PR 74 comes from a ticket in its own worktree, which declares test_add; /concord:run removes the worktree after the
# push (wt.py done). Its calc.py differs from PR 72's, so no run of ticket 72 counts for it.
W="$C/.claude/worktrees/T74"; git -C "$C" worktree add -q -b pr74 "$W" main || setup_failed "worktree T74"
mkdir -p "$W/.claude"
printf '# Plan\n## Phase 1 - run 74\nExecutor: deepseek-flash\nRisk: low\nPurpose: PLAN-MARK-74\nFiles: calc.py\nAcceptance:\n- `true`\n' > "$W/.claude/PLAN_74.md"
printf '\n## Test plan\n| Behavior | Existing tests | Action | Home | Source |\n|---|---|---|---|---|\n| add counts from one | `test_add` | REPLACE | tests/test_calc.py | ticket |\n' \
  >> "$W/.claude/PLAN_74.md"
cp "$W/.claude/PLAN_74.md" "$T/plan74.md"; approve .claude/PLAN_74.md "$W"
FAKE_ACTIONS='cp "$T/calc_add1.py" calc.py; printf "def neg(a):\n    return -a\n# 74\n" >> calc.py' \
  $DP 1 --plan .claude/PLAN_74.md --via qwen --model fake/m --no-baseline --repo "$W" > "$T/out.txt" 2>&1
RUNID=$(rid); [ -n "$RUNID" ] || setup_failed "run for PR 74" "$T/out.txt"
$DP --verdict "$RUNID" PASS --repo "$W" > "$T/v.txt" 2>&1 || setup_failed "PASS of the run for PR 74" "$T/v.txt"
( cd "$W" && git add -A && git commit -qm "run 74" && git push -qf origin "HEAD:refs/pull/74/head" ) || setup_failed "push of PR 74"
prjson 74; FAKE_JSON="$T/clean.txt" flash 74 fake/m --tier low || setup_failed "review of PR 74" "$T/out.txt"
$DP --suite --base main --plan .claude/PLAN_74.md --repo "$W" > "$T/suite.txt" 2>&1; SRC_RC=$?; st 74; RC0=$RC
git -C "$C" worktree remove --force "$W" || setup_failed "removal of worktree T74"
printf '# Plan\n## Phase 1 - other\nExecutor: planner\nFiles: other.py\nAcceptance:\n- `true`\n' > "$C/.claude/PLAN_other.md"
approve .claude/PLAN_other.md "$C"; st 74                                       # another ticket's approval writes drift.json
[ $SRC_RC -eq 0 ] && [ $RC0 -eq 0 ] && [ $RC -eq 0 ] && line "CURRENT HEAD" "REVIEWED at low" \
  && has "declared by the Test plan (REPLACE, Source: ticket)" \
  && ok "G.11 a ticket keeps its approvals when its worktree is removed: its declaration still counts after another ticket's approval" \
  || show "G.11 (suite rc $SRC_RC, gate rc before the removal $RC0)"
W2="$C/.claude/worktrees/T74b"; git -C "$C" worktree add -q --detach "$W2" "$(hd 74)" || setup_failed "worktree T74b"
mkdir -p "$W2/.claude"; cp "$T/plan74.md" "$W2/.claude/PLAN_74.md"; approve .claude/PLAN_74.md "$W2"
$DP --suite --base main --plan .claude/PLAN_74.md --repo "$W2" > "$T/suite.txt" 2>&1; SRC_RC=$?; st 74
[ $SRC_RC -eq 0 ] && [ $RC -eq 0 ] && line "CURRENT HEAD" "REVIEWED at low" \
  && has "declared by the Test plan (REPLACE, Source: ticket)" \
  && ok "G.12 a check in a new checkout of the head (another ticket) counts while the newest approved Test plan of the PR's ticket holds its row" \
  || show "G.12 (suite rc $SRC_RC)"
# Ticket 72's REPLACE text (revision 2) is the one approved last (G.10). The KEEP text approved again withdraws its
# declaration; the REPLACE text put back on disk without an approval declares nothing to --suite --plan either.
plan72 KEEP; approve .claude/PLAN_72.md "$C"; A1=$(rev_of); plan72 REPLACE; check_head 72 --plan .claude/PLAN_72.md; st 72
[ "$A1" = "revision 3" ] && [ $SRC_RC -eq 1 ] && line "OLD TESTS: UNDECLARED" "" "$T/suite.txt" \
  && line "  REGRESSION tests.test_calc::test_add" "not declared" "$T/suite.txt" \
  && grep -qF "note: the check reads revision 3 of .claude/PLAN_72.md, the newest approved one" "$T/suite.txt" \
  && [ $RC -eq 1 ] && line "CURRENT HEAD" "OLD TESTS OPEN (undeclared: tests.test_calc::test_add)" \
  && ok "G.13 --suite --plan reads the newest approved revision: a withdrawn text put back on disk unapproved declares nothing (exit 1)" \
  || { show "G.13 ($A1; suite rc $SRC_RC)"; sed 's/^/    /' "$T/suite.txt"; }
# The REPLACE text approved again declares test_add; the KEEP text approved after the check withdraws the declaration
# in the test report as at the PR gate.
plan72 REPLACE; approve .claude/PLAN_72.md "$C"; A1=$(rev_of); check_head 72 --plan .claude/PLAN_72.md; RC0=$SRC_RC
cp "$T/suite.txt" "$T/suite0.txt"; plan72 KEEP; approve .claude/PLAN_72.md "$C"; A2=$(rev_of)
$DP --report --plan .claude/PLAN_72.md --repo "$C" > "$T/out.txt" 2>&1; REP_RC=$?; REPORT=$(sed -n 's/^report: //p' "$T/out.txt")
OLD=$([ -f "$REPORT" ] && awk '/^## /{p = ($0 == "## Old tests")} p' "$REPORT"); cp "$T/out.txt" "$T/report.txt"; st 72
VOID="revision 2 of .claude/PLAN_72.md declared it, but the newest approved revision 3 no longer holds the row"
[ "$A1" = "revision 2" ] && [ $RC0 -eq 0 ] && line "OLD TESTS: DECLARED" "" "$T/suite0.txt" && [ "$A2" = "revision 3" ] \
  && [ $REP_RC -eq 0 ] && printf '%s\n' "$OLD" | grep -q "^OLD TESTS: UNDECLARED" \
  && printf '%s\n' "$OLD" | grep -qF -- "- REGRESSION tests.test_calc::test_add: passed on the base, fails on the candidate; not declared: $VOID" \
  && [ $RC -eq 1 ] && line "CURRENT HEAD" "OLD TESTS OPEN (undeclared: tests.test_calc::test_add)" \
  && line "  REGRESSION tests.test_calc::test_add" "$VOID" \
  && ok "G.14 a declaration withdrawn after the check: the test report shows the test undeclared now (UNDECLARED), as the PR gate does" \
  || { show "G.14 ($A1, then $A2; suite rc $RC0, report rc $REP_RC)"; sed 's/^/    /' "$T/report.txt"; printf '%s\n' "$OLD"; }
rm -f "$C/PLAN_T.md"; VERDICT=PASS runpr 75 low calc.py 'echo "# 75" >> calc.py'       # G.7's plan stays out of PR 75
FAKE_JSON="$T/clean.txt" flash 75 fake/m --tier low || setup_failed "review of PR 75" "$T/out.txt"
git -C "$C" show "$(hd 75):calc.py" > "$C/calc.py"                                 # the head's files, not committed
$DP --suite --base main --repo "$C" > "$T/suite.txt" 2>&1; SRC_RC=$?; git -C "$C" checkout -q -- calc.py; st 75
[ $SRC_RC -eq 0 ] && grep -q "not committed" "$T/suite.txt" && [ $RC -eq 1 ] \
  && line "CURRENT HEAD" "OLD TESTS OPEN (not run on this head)" \
  && ok "G.15 a check of the head's files before they were committed is no check of the head: OLD TESTS OPEN (exit 1)" \
  || { show "G.15 (suite rc $SRC_RC)"; cat "$T/suite.txt"; }
fi

finish
