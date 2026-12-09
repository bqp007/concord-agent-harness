#!/bin/bash
# concord.py on C++ phases, and a few plan and argument checks: the template's git diff --quiet example carries the
# (characterization) marker (4); --repo takes a directory (8); --restore leaves restored sources newer than the build (2).
# Section 2 builds a small CMake project (SKIP without cmake, ctest, c++). No network: fake qwen executor and reviewer.
# Run: bash ~/.claude/concord/tests/cpptools_test.sh [SECTION ...]   (default all; exit 0 = every selected check passed)
. "$(dirname "$0")/lib.sh"; sections "4 8 2" "$@"; fixture
mtime(){ python3 -I -c 'import os,sys; print(os.stat(sys.argv[1]).st_mtime_ns)' "$1"; }
# newrepo PLAN_BODY: a.py, tests/test_a.py (passes) and PLAN_T.md whose phase 1 text is PLAN_BODY (printf format)
newrepo(){ rm -rf "$R"; gitrepo "$R" 'mkdir tests; printf "x = 1\n" > a.py; printf "assert True\n" > tests/test_a.py'
  printf "# Plan\n## Phase 1 - change a\nExecutor: deepseek-flash\n$1" > "$R/PLAN_T.md"; approve PLAN_T.md "$R"; }
run(){ FAKE_ACTIONS="$1" $DP 1 --plan PLAN_T.md --via qwen --model fake/m --repo "$R" > "$T/out.txt" 2>&1; }
if sel 4; then
echo "== 4 the template's git diff --quiet example carries the (characterization) marker"
# the form passes before any change, so without the marker a phase copied from the template gets a BASELINE WARNING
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

if sel 2; then
echo "== 2 a C++ phase in a CMake-shaped repo"
if ! command -v cmake > /dev/null 2>&1 || ! command -v ctest > /dev/null 2>&1 || ! command -v c++ > /dev/null 2>&1; then
  echo "  SKIP cmake, ctest or c++ not on PATH: section 2 did not run"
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

finish
