#!/bin/bash
# concord.py on C++ phases, and a few plan and argument checks: the lint of the word characterization without its marker
# and of git inside $( ) (4); --repo takes a directory (8); --mutate runs C/C++ and listed mutants in an isolated copy (3;
# 3b: C/C++ files in build trees, nothing to mutate); --restore leaves restored sources newer than the build (2).
# Sections 2 and 3 build a small CMake project (SKIP without cmake, ctest, c++). No network: fake qwen executor and reviewer.
# Run: bash ~/.claude/concord/tests/cpptools_test.sh [SECTION ...]   (default all; exit 0 = every selected check passed)
. "$(dirname "$0")/lib.sh"; sections "4 8 3 3b 2" "$@"; fixture
mkdir "$T/tmp"
lint(){ sed -n 's/^ACCEPTANCE LINT: //p' "$T/out.txt"; }
mtime(){ python3 -I -c 'import os,sys; print(os.stat(sys.argv[1]).st_mtime_ns)' "$1"; }
# newrepo PLAN_BODY: a.py, tests/test_a.py (passes) and PLAN_T.md whose phase 1 text is PLAN_BODY (printf format)
newrepo(){ rm -rf "$R"; gitrepo "$R" 'mkdir tests; printf "x = 1\n" > a.py; printf "assert True\n" > tests/test_a.py'
  printf "# Plan\n## Phase 1 - change a\nExecutor: deepseek-flash\n$1" > "$R/PLAN_T.md"; approve PLAN_T.md "$R"; }
run(){ FAKE_ACTIONS="$1" $DP 1 --plan PLAN_T.md --via qwen --model fake/m --repo "$R" > "$T/out.txt" 2>&1; }
# mut FILE [ARGS]: --mutate run $MR with the mutants listed in FILE; the isolated copy goes under $T/tmp
mut(){ TMPDIR="$T/tmp" $DP --mutate "$MR" --mutants "$1" "${@:2}" --repo "$R" > "$T/out.txt" 2>&1; }
leftover(){ ls -A "$T/tmp" | grep -v "^xcrun_db"; }
# refused FILE...: --mutate refuses each --mutants file with a message of its own (exit 2) and makes no copy; M is the last one
refused(){ for M in "$@"; do mut "$M"; RC=$?; [ $RC -eq 2 ] && grep -qE -- '--mutants(\[0\])?:' "$T/out.txt" && [ -z "$(leftover)" ] || return 1; done; }
# PLAN_L.md: phases for --lint with a Claude executor (dry runs: no model call)
lintplan(){ cat > "$R/PLAN_L.md" <<'P'
# Plan
## Phase 1 - git inside a command substitution
Executor: concord:implementer-opus48
Risk: medium
Files: a.py
Acceptance:
- `test -z "$(git diff --name-only HEAD -- include)"`
- `git diff --quiet HEAD -- include`
## Phase 2 - characterization markers
Executor: concord:implementer-opus48
Risk: medium
Files: a.py
Acceptance:
- `python3 tests/test_a.py` characterization of the old output
- `true` (characterization: the P4 list)
- `ls`
  (characterization)
P
}

if sel 4; then
echo "== 4 --lint: the word characterization without its marker; git inside \$( )"
newrepo ''; lintplan
$DP --lint 2 --plan PLAN_L.md --dry-run --via qwen --model fake/m --repo "$R" > "$T/out.txt" 2>&1; RC=$?
N=$(lint | grep -ci characterization); L=$(lint | grep -i characterization)
[ $RC -eq 0 ] && [ "$N" = 1 ] && case "$L" in *"python3 tests/test_a.py"*"(characterization)"*|*"(characterization)"*"python3 tests/test_a.py"*) true;; *) false;; esac \
  && ok "--lint: one ACCEPTANCE LINT line for the word characterization without a marker, none for the marked variants" \
  || { bad "near-miss lint rc=$RC n=$N"; lint; }
$DP --lint 1 --plan PLAN_L.md --dry-run --via qwen --model fake/m --repo "$R" > "$T/out.txt" 2>&1; RC=$?
N=$(lint | grep -cF 'git diff --quiet HEAD --'); L=$(lint | grep -F 'git diff --quiet HEAD --')
[ $RC -eq 0 ] && [ "$N" = 1 ] && case "$L" in *'test -z "$(git diff'*) true;; *) false;; esac \
  && ok "one ACCEPTANCE LINT line for test -z \"\$(git diff ...)\", suggesting git diff --quiet HEAD --; none for that form itself" \
  || { bad "git lint rc=$RC n=$N"; lint; }
# the form passes before any change, so without the marker a phase copied from the template is refused (exit 6)
unit "PLAN_TEMPLATE.md's git diff --quiet example carries the (characterization) marker" "$SRC/PLAN_TEMPLATE.md" <<'PY'
import sys
from concordlib.plan import extract_phase, parse_acceptance_marked
got = parse_acceptance_marked(extract_phase(open(sys.argv[1]).read(), 2))
assert [marked for cmd, marked in got if cmd.startswith("git diff --quiet")] == [True], got
PY
fi

if sel 8; then
echo "== 8 --repo takes a directory"
I=0; for r in no-such-checkout "$(python3 -I -c 'print("a" * 300)')"; do
  ( cd "$T" && $DP --show last --repo "$r" ) > "$T/out.txt" 2>&1; [ $? -eq 2 ] && has "--repo" && I=$((I+1)); done
( cd "$T" && $DP --lint 1 --plan PLAN_T.md --dry-run --repo no-such-checkout ) > "$T/out.txt" 2>&1; RC=$?
[ $I = 2 ] && [ $RC -eq 2 ] && has "--repo" && ok "--repo with a name that is not a directory or is too long to look up: exit 2, naming --repo" \
  || { bad "--repo names refused $I/2, --lint rc=$RC"; tail -2 "$T/out.txt"; }
fi

if sel 3; then
echo "== 3 --mutants and the isolated copy without cmake: bytes, occurrences, paths, in-source builds, meta, timing, operators"
newrepo 'Files: a.py\nAcceptance:\n- `grep -q y a.py`\n'
( cd "$R" && printf 'const char *s = "caf\351"; int k=1;\n' > s.c && printf 'f(1, 1, 1, 1);\n' > f.c && git add s.c f.c \
  && git commit -qm src && mkdir -p .claude && printf 'int v = 1;\n' > .claude/x.c )
run 'echo y >> a.py'; MR=$(rid); MRUN="$R/.git/concord/$MR"
[ -n "$MR" ] && [ -f "$MRUN/meta.json" ] || { echo "setup failed: no run for the --mutants checks"; tail -5 "$T/out.txt"; exit 1; }
cat > "$T/stamp.py" <<'P'
import sys, time
with open(sys.argv[1], "a") as fh:
    fh.write(f"{sys.argv[2]} {time.time():.3f}\n")
P
cat > "$T/touchmeta.py" <<'P'
import json, sys
m = json.load(open(sys.argv[1])); m["probe_verdict"] = "PASS"; m.setdefault("reviews", []).append({"reviewer": "probe"})
open(sys.argv[1], "w").write(json.dumps(m))
P

python3 -I -c 'import sys; d = open(sys.argv[1], "rb").read(); open(sys.argv[2], "wb").write(d.replace(b"k=1", b"k=2"))' "$R/s.c" "$T/s_want.c"
printf 'f(1, 1, 9, 9);\n' > "$T/f_want.c"
cat > "$T/m_bytes.json" <<J
[{"id": "B1", "file": "s.c", "old": "k=1", "new": "k=2", "check": "! cmp -s s.c '$T/s_want.c'", "what": "only the old text changes"},
 {"id": "O2", "file": "f.c", "old": "1, 1", "new": "9, 9", "occ": 2, "check": "! cmp -s f.c '$T/f_want.c'", "what": "the 2nd of 2 occurrences"}]
J
mut "$T/m_bytes.json"; RC=$?
GOT=$(mj "$MRUN/meta.json" '[s["result"] for s in m["mutation"]["sampled"]]')
[ $RC -eq 0 ] && has "killed 2, survived 0" && [ -z "$(leftover)" ] && [ "$GOT" = "['killed', 'killed']" ] \
  && ok "3 a listed mutant changes only its old text (a non-UTF-8 byte elsewhere is kept) and occ counts non-overlapping occurrences; meta records each as killed" \
  || { bad "3 listed bytes/occ rc=$RC results=$GOT"; head -6 "$T/out.txt"; }

cat > "$T/m_timeout.json" <<'J'
[{"id": "X1", "file": "f.c", "old": "f(", "new": "g(", "check": "if grep -q 'g(' f.c; then exit 124; fi"}]
J
mut "$T/m_timeout.json"; RC=$?
GOT=$(mj "$MRUN/meta.json" '[s["result"] for s in m["mutation"]["sampled"]]')
[ $RC -eq 0 ] && has "killed 1, survived 0" && [ "$GOT" = "['timeout']" ] \
  && ok "3 a mutant whose every failing check exits 124 (the timeout code) counts as killed and meta records it as timeout" \
  || { bad "3 timeout result rc=$RC results=$GOT"; head -4 "$T/out.txt"; }

mkdir -p "$T/outside" && printf 'int v = 1;\n' > "$T/outside/x.c" && ln -s "$T/outside" "$R/vendor"
printf '[{"id": "L1", "file": "vendor/x.c", "old": "v = 1", "new": "v = 2"}]' > "$T/m_link.json"
refused "$T/m_link.json" && grep -qx 'int v = 1;' "$T/outside/x.c" \
  && ok "3 a listed file whose path resolves outside the checkout (a symlinked directory): exit 2 before any copy, the target untouched" \
  || { bad "3 symlinked path rc=$RC"; head -4 "$T/out.txt"; }
rm -f "$R/vendor"

mkdir -p "$R/bld" && : > "$R/bld/CMakeCache.txt" && printf 'int v = 1;\n' > "$R/bld/gen.c"
I=0; for p in .claude/x.c .Claude/x.c bld/gen.c; do I=$((I+1)); printf '[{"id": "C1", "file": "%s", "old": "v = 1", "new": "v = 2"}]' "$p" > "$T/left$I.json"; done
refused "$T"/left?.json \
  && ok "3 a listed file the copy leaves out (.claude, also as .Claude on a case-insensitive filesystem; a directory holding CMakeCache.txt): exit 2 before any copy" \
  || bad "3 left-out path ${M##*/} rc=$RC: $(tail -1 "$T/out.txt")"
rm -rf "$R/bld"

python3 -I - "$T" <<'P'
import json, sys
one = lambda **kw: json.dumps([{"id": "X", "file": "f.c", "old": "f(", "new": "g(", **kw}])
for name, text in {
        "deep": "[" * 100000 + "]" * 100000, "object": '{"id": "X"}', "occ0": one(occ=0), "outside": one(file="../outside.cpp"),
        "nul-file": one(file="f\0.c"), "nul-old": one(old="f(\0"), "nul-check": one(check="true\0x"), "surrogate": one(old="\ud800"),
        "long-dir": one(file="a" * 300 + "/x.c"), "long-file": one(file="a" * 300 + ".c")}.items():
    open(f"{sys.argv[1]}/bad-{name}.json", "w").write(text)
P
refused "$T"/bad-*.json \
  && ok "3 a --mutants file nested too deep or no list, an occ of 0, a NUL or a lone surrogate in a string, a path outside the checkout or with a part the filesystem cannot hold: exit 2 before any copy" \
  || { bad "3 ${M##*/} rc=$RC"; tail -2 "$T/out.txt"; }

: > "$R/CMakeCache.txt"
printf '[{"id": "I1", "file": "f.c", "old": "f(", "new": "g("}]' > "$T/m_in.json"
mut "$T/m_in.json"; RC=$?
[ $RC -eq 2 ] && has "CMakeCache.txt" && [ -z "$(leftover)" ] \
  && ok "3 an in-source CMake build (CMakeCache.txt at the repository root): exit 2 before any copy, named in the message" \
  || { bad "3 in-source build rc=$RC"; head -4 "$T/out.txt"; }
rm -f "$R/CMakeCache.txt"

cat > "$T/m_meta.json" <<J
[{"id": "V1", "file": "f.c", "old": "f(", "new": "g(", "check": "python3 -I '$T/touchmeta.py' '$MRUN/meta.json'"}]
J
mut "$T/m_meta.json"; RC=$?
[ $RC -eq 0 ] && [ "$(mj "$MRUN/meta.json" '(m.get("probe_verdict"), len(m.get("reviews") or []) > 0, m["mutation"]["mode"])')" = "('PASS', True, 'isolated')" ] \
  && ok "3 meta.json keeps what other commands recorded during an isolated --mutate (a verdict, a review) and gains mutation" \
  || { bad "3 meta merge rc=$RC: $(mj "$MRUN/meta.json" 'sorted(m)')"; head -4 "$T/out.txt"; }

: > "$T/ev.txt"
cat > "$T/m_wait.json" <<J
[{"id": "W1", "file": "f.c", "old": "f(", "new": "g(", "check": "python3 -I '$T/stamp.py' '$T/ev.txt' C"},
 {"id": "W2", "file": "f.c", "old": "1);", "new": "2);", "check": "python3 -I '$T/stamp.py' '$T/ev.txt' C"},
 {"id": "W3", "file": "s.c", "old": "k=1", "new": "k=3", "check": "python3 -I '$T/stamp.py' '$T/ev.txt' C"}]
J
mut "$T/m_wait.json" --build "python3 -I '$T/stamp.py' '$T/ev.txt' B"; RC=$?
python3 -I - "$T/ev.txt" <<'EOF'
import sys
ev = [line.split() for line in open(sys.argv[1]) if line.strip()]
kinds = "".join(e[0] for e in ev)
late = [f"{ev[i - 1]} -> {ev[i]}" for i in range(1, len(ev)) if ev[i][0] == "B" and int(float(ev[i][1])) <= int(float(ev[i - 1][1]))]
sys.exit(0 if kinds == "BCBCBCBC" and not late else (print(f"    events {kinds}; same-second builds: {late}") or 1))
EOF
[ $? -eq 0 ] && [ $RC -eq 0 ] \
  && ok "3 each mutant's build starts in a later wall-clock second than the last command in the copy ended (make compares mtimes to the second)" \
  || { bad "3 build timing rc=$RC"; head -3 "$T/out.txt"; }

# a concurrent record_verdict()/record_review() truncates meta.json, then writes it (write_text): a read in between
# sees an empty file. The writer below keeps it empty for 1.5 s; --mutate must not replace meta.json with only its key.
cat > "$T/tornmeta.py" <<'P'
import json, sys, time
p = sys.argv[1]
m = json.load(open(p)); m["probe_torn"] = "kept"
open(p, "w").close()
open(sys.argv[3], "w").close()            # tell the check the file is empty now
time.sleep(float(sys.argv[2]))
with open(p, "w") as fh:
    fh.write(json.dumps(m))
open(sys.argv[4], "w").close()            # tell the test the writer is done
P
cat > "$T/m_torn.json" <<J
[{"id": "T1", "file": "f.c", "old": "f(", "new": "g(", "check": "if grep -q 'g(' f.c; then python3 -I '$T/tornmeta.py' '$MRUN/meta.json' 1.5 '$T/torn.ready' '$T/torn.done' > /dev/null 2>&1 & i=0; while [ ! -f '$T/torn.ready' ] && [ \$i -lt 200 ]; do sleep 0.05; i=\$((i+1)); done; fi"}]
J
# drop the mutation key the checks above recorded, so only this --mutate can supply it
python3 -I -c 'import json, sys; m = json.load(open(sys.argv[1])); m.pop("mutation", None); open(sys.argv[1], "w").write(json.dumps(m))' "$MRUN/meta.json"
rm -f "$T/torn.ready" "$T/torn.done"; mut "$T/m_torn.json"; RC=$?
# read meta.json once the writer has written it back (a --mutate that does not wait for it returns before that)
i=0; while [ ! -f "$T/torn.done" ] && [ $i -lt 200 ]; do sleep 0.05; i=$((i+1)); done
[ -f "$T/torn.done" ] || echo "    the meta.json writer did not finish within 10 s"
[ $RC -eq 0 ] && [ "$(mj "$MRUN/meta.json" '(m.get("probe_torn"), "acceptance" in m, (m.get("mutation") or {}).get("mode"))')" = "('kept', True, 'isolated')" ] \
  && ok "3 meta.json read while another command rewrites it (empty for a moment): --mutate waits for it and keeps what that command wrote" \
  || { bad "3 torn meta rc=$RC: $(mj "$MRUN/meta.json" 'sorted(m)')"; head -4 "$T/out.txt"; }

unit "3 operators: delete reads the code part before //; drop-arg passes over calls with fewer than two arguments and counts commas after a nested call; a && at column 0 is swapped" <<'EOF'
import sys
from concordlib.mutation import c_mutation_candidates
def ops(src):
    return [(c["operator"], c["source"]) for c in c_mutation_candidates(src, [(1, 1)])]
p = []
got = ops("  total += x;  // accumulate")
if ("delete", "") not in got:
    p.append(f"a statement with a trailing // comment gets no delete candidate: {got}")
got = ops("  int y = f(a,  // first arg;")
if any(op == "delete" for op, _ in got):
    p.append(f"a line whose comment (not its code) ends with ; gets a delete candidate: {got}")
got = ops("  x = f(a) + g(b, c);")
if ("drop-arg", "  x = f(a) + g(b);") not in got:
    p.append(f"drop-arg stops at a one-argument call: {got}")
got = ops("  r = f(g(a, b));")
if ("drop-arg", "  r = f(g(a));") not in got:
    p.append(f"drop-arg stops at the outer one-argument call: {got}")
got = ops("  y = h(f(a), b);")
if ("drop-arg", "  y = h(f(a));") not in got:
    p.append(f"drop-arg miscounts the top-level commas after a nested call: {got}")
got = ops("&& ready)")
if ("boolop", "|| ready)") not in got:
    p.append(f"a && at the very start of the line gets no boolop candidate: {got}")
assert not p, "; ".join(p)
EOF
fi

if sel 3b; then
echo "== 3b --mutate: a C/C++ file inside a build tree the copy leaves out, nothing to mutate"
# generated mode: the run adds a line to f.c (2 candidates: drop-arg, delete; the hunks' context lines are comments,
# so a.py and f.c add none) and creates a C file in a build tree
newrepo 'Files: a.py, f.c, bld/\nAcceptance:\n- `grep -q y a.py`\n'
( cd "$R" && printf '// f\n' > f.c && printf '# a\n' > a.py && git add -A && git commit -qm src )
run 'echo y >> a.py; printf "int t = f(1, 2);\n" >> f.c; mkdir -p bld && : > bld/CMakeCache.txt && printf "int v = 1;\n" > bld/gen.c'; MR=$(rid)
[ -n "$MR" ] || { echo "setup failed: no run for the generated-mode check"; tail -5 "$T/out.txt"; exit 1; }
TMPDIR="$T/tmp" $DP --mutate "$MR" --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && [ "$(mj "$R/.git/concord/$MR/meta.json" 'm["mutation"]["candidates"]')" = 2 ] \
  && grep -qx 'int v = 1;' "$R/bld/gen.c" && [ -z "$(leftover)" ] \
  && ok "3b generated mode takes no candidate from a created C/C++ file inside a directory holding CMakeCache.txt (the copy leaves it out)" \
  || { bad "3b generated mode, left-out created file rc=$RC"; tail -3 "$T/out.txt"; }

# generated mode with nothing to mutate: the run's C change is a comment line, so the run is isolated and has no candidate
newrepo 'Files: a.py, f.c\nAcceptance:\n- `grep -q y a.py`\n'
( cd "$R" && printf '// f\n' > f.c && printf '# a\n' > a.py && git add -A && git commit -qm src )
run 'echo y >> a.py; printf "// g\n" >> f.c'; MR=$(rid)
[ -n "$MR" ] || { echo "setup failed: no run for the no-candidate check"; tail -5 "$T/out.txt"; exit 1; }
TMPDIR="$T/tmp" $DP --mutate "$MR" --repo "$R" > "$T/out.txt" 2>&1; RC=$?
GOT=$(mj "$R/.git/concord/$MR/meta.json" '(m["mutation"]["mode"], m["mutation"]["candidates"])')
[ $RC -eq 0 ] && [ "$GOT" = "('isolated', 0)" ] && [ -z "$(leftover)" ] \
  && ok "3b generated mode whose C/C++ change has nothing to mutate (a comment line): exit 0, meta records an isolated run with 0 candidates" \
  || { bad "3b isolated run without candidates rc=$RC meta=$GOT"; tail -3 "$T/out.txt"; }

fi

if sel 2 || sel 3; then
echo "== 2 3 a C++ phase in a CMake-shaped repo"
if ! command -v cmake > /dev/null 2>&1 || ! command -v ctest > /dev/null 2>&1 || ! command -v c++ > /dev/null 2>&1; then
  echo "  SKIP cmake, ctest or c++ not on PATH: section 2 and the C++ part of section 3 did not run"
else
C="$T/cxx"; git init -q "$C"
( cd "$C" && mkdir -p src tests cmake
cat > CMakeLists.txt <<'X'
cmake_minimum_required(VERSION 3.10)
project(calc CXX)
include(cmake/flags.cmake)
enable_testing()
add_library(calc STATIC src/calc.cpp)
target_include_directories(calc PUBLIC src)
add_executable(calc_test tests/calc_test.cpp)
target_link_libraries(calc_test calc)
add_test(NAME calc_test COMMAND calc_test)
add_executable(calc_print tests/calc_print.cpp)
target_link_libraries(calc_print calc)
X
printf 'set(CMAKE_CXX_STANDARD 11)\n' > cmake/flags.cmake
printf 'int clamp_add(int a, int b);\n' > src/calc.h
printf '#include "calc.h"\nint clamp_add(int a, int b) { return -1; }\n' > src/calc.cpp
cat > tests/calc_test.cpp <<'X'
#include "calc.h"
#include <cstdio>
int main() {
  int bad = 0;
  if (clamp_add(2, 3) != 5) { std::printf("FAIL: 2+3 is 5\n"); bad = 1; }
  if (clamp_add(9, 9) != 10) { std::printf("FAIL: 9+9 clamps to 10\n"); bad = 1; }
  return bad;
}
X
cat > tests/calc_print.cpp <<'X'
#include "calc.h"
#include <cstdio>
int main() { std::printf("%d\n", clamp_add(2, 3)); return 0; }
X
printf 'build/\n.claude/\n' > .gitignore
git add -A && git commit -qm init
mkdir -p build/gen && for i in $(seq -w 0 599); do echo "$i" > "build/gen/f$i.txt"; done )
cat > "$T/calc_impl.cpp" <<'X'
#include "calc.h"
int clamp_add(int a, int b) {
  if (a + b > 10) return 10;
  return a + b;
}
X
cat > "$C/PLAN_C.md" <<'P'
# Plan
## Phase 1 - clamp_add
Executor: deepseek-flash
Risk: low
Files: src/calc.cpp
Acceptance:
- `cmake -S . -B build -DBUILD_TESTING=ON > /dev/null && cmake --build build -j4 > /dev/null && ctest --test-dir build -R '^calc_test$'`
## Phase 2 - a session run that holds the checkout lock
Executor: deepseek-flash
Risk: low
Files: src/calc.h
Acceptance:
- `true`
P
approve PLAN_C.md "$C"
# Like a real executor, the fake one builds after its edit (the red run built in a grading copy, not here); the touch
# stands for build files of a test target.
FAKE_ACTIONS="cp '$T/calc_impl.cpp' src/calc.cpp && cmake -S . -B build -DBUILD_TESTING=ON > /dev/null 2>&1 && cmake --build build -j4 > /dev/null 2>&1; touch build/CMakeFiles/calc_test.dir/flags.make" \
  $DP 1 --plan PLAN_C.md --via qwen --model fake/m --repo "$C" > "$T/out.txt" 2>&1; RC=$?
CR=$(rid); RUN="$C/.git/concord/$CR"
[ -n "$CR" ] && [ -f "$RUN/meta.json" ] && [ -x "$C/build/calc_print" ] || { echo "setup failed: C++ run rc=$RC"; tail -5 "$T/out.txt"; exit 1; }

if sel 3; then
H0=$(sha "$C/src/calc.cpp"); M0=$(mtime "$C/src/calc.cpp"); B0=$(sha "$C/build/calc_print")
$DP --begin 2 --label implementer --plan PLAN_C.md --no-baseline --repo "$C" > "$T/out.txt" 2>&1; HB=$(bid)
[ -n "$HB" ] || { echo "setup failed: --begin"; tail -3 "$T/out.txt"; exit 1; }
TMPDIR="$T/tmp" $DP --mutate "$CR" --max 20 --build "cmake -S . -B build -DBUILD_TESTING=ON > /dev/null && cmake --build build -j4" --repo "$C" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && has "MUTATION $CR:" && has "killed 1, survived 1, stillborn 1" && grep -q "^SURVIVED src/calc.cpp:L3: compare: " "$T/out.txt" \
  && [ "$(mj "$RUN/meta.json" '(m["mutation"]["mode"], m["mutation"]["stillborn"])')" = "('isolated', 1)" ] \
  && ok "3 generated C++ mutants in an isolated copy: one killed, the untested boundary survives, a mutant that does not build is stillborn" \
  || { bad "3 C++ mutate rc=$RC"; head -12 "$T/out.txt"; }
[ $RC -eq 0 ] && [ "$(sha "$C/src/calc.cpp")" = "$H0" ] && [ "$(mtime "$C/src/calc.cpp")" = "$M0" ] && [ "$(sha "$C/build/calc_print")" = "$B0" ] \
  && [ -z "$(leftover)" ] && ok "3 the live checkout and its build are untouched while another run holds the lock; the copy is removed" \
  || { bad "3 live checkout touched or copy left"; leftover | head -3; }
cat > "$T/mutants.json" <<'J'
[{"id": "M1", "file": "src/calc.cpp", "old": "return 10;", "new": "return 11;", "what": "clamp value off by one"},
 {"id": "M2", "file": "src/calc.cpp", "old": "a + b", "new": "a - b", "what": "ambiguous: the text occurs twice"},
 {"id": "M4", "file": "src/calc.cpp", "old": "return 10;", "new": "return 10", "what": "does not compile"}]
J
TMPDIR="$T/tmp" $DP --mutate "$CR" --mutants "$T/mutants.json" --build "cmake -S . -B build -DBUILD_TESTING=ON > /dev/null && cmake --build build -j4" --repo "$C" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && has "killed 1, survived 0, stillborn 1" && grep "^SKIP M2: " "$T/out.txt" | grep -q "occurs 2 times" \
  && [ "$(sha "$C/src/calc.cpp")" = "$H0" ] && [ -z "$(leftover)" ] \
  && ok "3 listed mutants: one killed by the acceptance after its build, one stillborn, the ambiguous one skipped" \
  || { bad "3 listed mutants rc=$RC"; head -12 "$T/out.txt"; }
$DP --abort "$HB" --repo "$C" > /dev/null 2>&1
fi

if sel 2; then
cmake --build "$C/build" -j4 > /dev/null 2>&1; [ "$("$C/build/calc_print")" = 5 ] || setup_failed "the live build does not run the executor's code"
# a changed file dated in the future (clock skew): the restored source must still come out newer than it
touch -t 203001010000 "$C/src/calc.cpp" "$T/ref2030"
$DP --restore "$CR" --repo "$C" > "$T/out.txt" 2>&1
cmake --build "$C/build" -j4 > /dev/null 2>&1; OUT=$("$C/build/calc_print")
has "restored src/calc.cpp" && [ "$OUT" = "-1" ] \
  && ok "2 after --restore the rebuilt binary runs the restored source" || bad "2 restore: calc_print printed $OUT (5 = the executor's stale object)"
[ "$(mtime "$C/src/calc.cpp")" -ge "$(( $(mtime "$T/ref2030") + 1000000000 ))" ] \
  && ok "2b the restored source is dated at least 1 s after the newest file the run changed" \
  || bad "2b restored mtime $(mtime "$C/src/calc.cpp") < $(mtime "$T/ref2030") + 1 s"
fi
fi
fi

finish
