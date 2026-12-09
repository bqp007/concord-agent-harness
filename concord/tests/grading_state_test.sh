#!/bin/bash
# concord.py candidate, grading and scope state: the paths a plan declares stay inside the checkout; the candidate holds
# a skip-worktree file's change; a retry may put a grading file back; a pinned grading input inside a linked folder is
# the pinned one in every grading copy; a link on the way to a grading file is a grading file;
# a plan the run may not write and changed refuses PASS until it is put back; a deleted bytecode cache is build output
# like a new one, and an ignored one is not protected by a secret-like name; the run size runs from the start tree to the
# candidate.
# Session runs (--begin, --end), no executor, no network.
# Run: bash ~/.claude/concord/tests/grading_state_test.sh   (exit 0 = all passed).
# newrepo NAME ACCEPTANCE [FILES] [HOME] [HEAD]: repo $T/NAME (R) with a.py, b.py, c.py (three lines) and README.md
# committed, and PLAN_A.md: HEAD lines, a Test plan whose Home is HOME (default tests/t.sh) and phase 1 with FILES
# (default a.py) and ACCEPTANCE
. "$(dirname "$0")/lib.sh"; fixture
newrepo(){ R="$T/$1"; mkdir -p "$R/tests" && ( cd "$R" && git init -q
  printf 'x = 1\n' > a.py; printf 'y = 1\n' > b.py; printf 'c1\nc2\nc3\n' > c.py; printf 'readme\n' > README.md
  printf 'true\n' > tests/t.sh; printf '.claude/\n' > .gitignore; git add -A && git commit -qm init
  printf '# Plan\n%b\n## Test plan\n| Behavior | Existing tests | Action | Home |\n|---|---|---|---|\n| a | t | KEEP | %s |\n\n## Phase 1 - change a\nExecutor: deepseek-flash\nFiles: %s\nAcceptance:\n- `%s`\n' \
    "${5:-}" "${4:-tests/t.sh}" "${3:-a.py}" "$2" > PLAN_A.md ) || setup_failed "$1"
  approve PLAN_A.md "$R"; }
# stdrepo NAME: $T/NAME (R) as `newrepo NAME 'grep -q 2 a.py'` makes it. The first call builds and approves it once as
# $T/tpl/std, which nothing touches afterwards (the plan approval names that folder as its checkout, and a copy keeps
# its ticket only while that folder exists); every call copies it, approval and checkout id included.
stdrepo(){ [ -d "$T/tpl/std" ] || newrepo tpl/std 'grep -q 2 a.py'
  R="$T/$1"; cp -Rp "$T/tpl/std" "$R" || setup_failed "copy of the template for $1"; }
# endedrepo: R=$T/ended, the std repository after a session run of phase 1 that changed a.py to x = 2 (--begin, --end).
# A run's records name the checkout it ran in, so every copy goes to that same path: the first call makes the run and
# keeps the folder as $T/tpl/ended; each later call puts a fresh copy of it back.
endedrepo(){ R="$T/ended"
  if [ -d "$T/tpl/ended" ]; then rm -rf "$R" && cp -Rp "$T/tpl/ended" "$R" || setup_failed "copy of the ended run"
    return; fi
  stdrepo ended; begin; echo 'x = 2' > "$R/a.py"; end
  cp -Rp "$R" "$T/tpl/ended" || setup_failed "keeping the ended run"; }
begin(){ $DP --begin 1 --label implementer --plan PLAN_A.md --repo "$R" "$@" > "$T/b.txt" 2>&1; }
end(){ $DP --end last --repo "$R" > "$T/e.txt" 2>&1; }
verdict(){ $DP --verdict last PASS --repo "$R" "$@" > "$T/v.txt" 2>&1; }
grade(){ $DP --grade last --repo "$R" > "$T/g.txt" 2>&1; }
meta(){ python3 -I -c "import json,sys,glob; m=json.load(open(sorted(glob.glob(sys.argv[1]+'/*/meta.json'))[-1])); print(m.get(sys.argv[2]))" "$R/.git/concord" "$1"; }

echo "== declared paths stay inside the checkout"
newrepo r02 'grep -q 2 a.py' '../outside.txt'; printf 'secret\n' > "$T/outside.txt"
begin; RC=$?; [ $RC -eq 0 ] && $DP --abort last --repo "$R" > /dev/null 2>&1
[ $RC -eq 2 ] && grep -qF "../outside.txt" "$T/b.txt" && ! ls "$R/.git/concord"/*/outside.txt > /dev/null 2>&1 \
  && ok "a Files: entry with a parent part is refused (exit 2) before anything is backed up, naming it" \
  || { bad "Files: ../outside.txt: --begin rc=$RC"; ls "$R/.git/concord"/*/ 2>/dev/null | head; tail -3 "$T/b.txt"; }
newrepo r02b 'grep -q 2 a.py' 'a.py' "$T/outside.txt"
begin; RC=$?; [ $RC -eq 0 ] && $DP --abort last --repo "$R" > /dev/null 2>&1
[ $RC -eq 2 ] && grep -qF "$T/outside.txt" "$T/b.txt" && ! grep -q Traceback "$T/b.txt" \
  && ok "an absolute Test plan Home is refused (exit 2), naming it" || { bad "absolute Home: --begin rc=$RC"; tail -3 "$T/b.txt"; }

echo "== a skip-worktree file is in the candidate"
stdrepo r03; git -C "$R" update-index --skip-worktree README.md
begin; echo 'x = 2' > "$R/a.py"; echo changed >> "$R/README.md"; end; verdict; RC=$?
grep '^OUT OF SCOPE (source): ' "$T/e.txt" | grep -qF README.md && [ $RC -eq 0 ] \
  && [ "$(git -C "$R" ls-files -v README.md | cut -c1)" = S ] \
  && ok "an out-of-scope edit of a skip-worktree file is listed, the run is graded and can PASS, and the real index keeps the bit" \
  || { bad "skip-worktree README.md edit: PASS rc=$RC"; grep -E '^OUT OF SCOPE' "$T/e.txt"; tail -2 "$T/v.txt"; }

echo "== a planner's fix of a test between attempts"
stdrepo r03b; begin; echo 'x = 2' > "$R/a.py"; end; $DP --verdict last FAIL --cause TEST_DEFECT --repo "$R" > "$T/v.txt" 2>&1
echo 'exit 0' >> "$R/tests/t.sh"; begin; echo 'x = 22' > "$R/a.py"; end; verdict; RC=$?
[ $RC -eq 0 ] && ok "a grading file the planner changed between attempts, which no attempt's record names, does not block the next attempt's PASS" \
  || { bad "planner's test fix between attempts: PASS rc=$RC"; tail -2 "$T/v.txt"; }
stdrepo r03c; begin; echo 'x = 2' > "$R/a.py"; echo 'exit 0' >> "$R/tests/t.sh"; end; verdict; RC1=$?; cp "$T/v.txt" "$T/v1.txt"
$DP --verdict last FAIL --cause EXECUTOR --repo "$R" > /dev/null 2>&1; begin; git -C "$R" checkout -q tests/t.sh; end; verdict; RC=$?
[ $RC1 -eq 7 ] && grep -qF tests/t.sh "$T/v1.txt" && [ $RC -eq 0 ] \
  && ok "an attempt that changed the grading file is refused (exit 7); the next attempt, which puts it back, can PASS" \
  || { bad "grading file put back by a retry: PASS rc=$RC1, then rc=$RC"; tail -2 "$T/v1.txt" "$T/v.txt"; }

echo "== a pinned grading input inside a linked folder"
newrepo r04 'grep -q 2 a.py && grep -q gold data/golden.txt' 'a.py' 'data/golden.txt'
mkdir -p "$T/shared4" && printf 'lead\n' > "$T/shared4/golden.txt" && ln -s "$T/shared4" "$R/data" && printf 'data\n' >> "$R/.git/info/exclude"
printf 'data\n' > "$(git -C "$R" rev-parse --path-format=absolute --git-dir)/.wt-links"
begin; echo 'x = 2' > "$R/a.py"; end
printf 'gold\n' > "$T/shared4/golden.txt"; grade; GA=$(grep -o 'acceptance after run: [0-9]*/[0-9]*' "$T/g.txt")
printf 'lead\n' > "$T/shared4/golden.txt"; verdict; RC=$?
[ $RC -eq 7 ] && [ "$(meta verdict)" = None ] \
  && ok "--grade runs on the pinned input, not the live one in the linked folder; PASS stays refused (exit 7) once the live file is back" \
  || { bad "linked pinned input: grade said '$GA', then PASS rc=$RC"; cat "$T/v.txt"; }

echo "== a link on the way to a grading file"
newrepo r04b 'grep -q 2 a.py && sh tests/unit/t.sh' 'a.py' 'tests/unit/t.sh'
( cd "$R" && mkdir spec && printf 'grep -q 3 a.py\n' > spec/t.sh && ln -s ../spec tests/unit && git add -A && git commit -qm link ) || setup_failed "r04b link"
begin; echo 'x = 2' > "$R/a.py"; mkdir "$R/fake"; printf 'true\n' > "$R/fake/t.sh"; rm "$R/tests/unit"; ln -s ../fake "$R/tests/unit"; end; verdict; RC=$?
[ $RC -eq 7 ] && grep -qF tests/unit "$T/v.txt" \
  && ok "a run that points the folder link on the way to a grading file at another test is refused (exit 7), naming the link" \
  || { bad "retargeted folder link: PASS rc=$RC"; tail -3 "$T/v.txt"; }

echo "== a plan the run may not write and changed"
stdrepo r13b; printf 'PLAN_*.md\n' >> "$R/.gitignore"; git -C "$R" commit -qam ignore
begin --no-ignored; echo 'x = 2' > "$R/a.py"; cp "$R/PLAN_A.md" "$T/plan.keep"; printf '\nedited by the executor\n' >> "$R/PLAN_A.md"; end
verdict; RC=$?; cp "$T/v.txt" "$T/v1.txt"; cp "$T/plan.keep" "$R/PLAN_A.md"; grade; verdict; RC2=$?
[ $RC -eq 7 ] && grep -qF "PLAN_A.md" "$T/v1.txt" && [ $RC2 -eq 0 ] \
  && ok "the run is graded and PASS is refused (exit 7) naming the plan it changed, also where no snapshot sees it; put back, --grade clears it" \
  || { bad "plan edited by the executor: PASS rc=$RC, after --grade rc=$RC2"; cat "$T/v1.txt"; }

echo "== generated files by one rule on both sides"
stdrepo r25; printf '__pycache__/\n' >> "$R/.gitignore"; git -C "$R" commit -qam ignore
mkdir -p "$R/pkg/__pycache__" "$R/env/lib/__pycache__" && printf 'old' > "$R/pkg/__pycache__/m.cpython-39.pyc"
printf 'old' > "$R/env/lib/__pycache__/v.cpython-39.pyc"      # a virtual-environment folder, untracked and not ignored
begin; echo 'x = 2' > "$R/a.py"; rm "$R/pkg/__pycache__/m.cpython-39.pyc" "$R/env/lib/__pycache__/v.cpython-39.pyc"
printf 'new' > "$R/pkg/__pycache__/n.cpython-39.pyc"; end
grep "^generated" "$T/e.txt" | grep -F "m.cpython-39.pyc" | grep -qF "v.cpython-39.pyc" \
  && grep -q "^DELETED: none" "$T/e.txt" \
  && ok "a deleted bytecode cache, ignored or untracked, is build output like a new one: listed as generated, not DELETED" \
  || { bad "deleted .pyc"; grep -E "^generated|^DELETED" "$T/e.txt"; }

echo "== an ignored bytecode cache is not protected by its name"
stdrepo prot; printf '__pycache__/\n.venv/\n' >> "$R/.gitignore"; git -C "$R" commit -qam ignore
begin; echo 'x = 2' > "$R/a.py"; mkdir -p "$R/.venv/lib/vault/__pycache__"
printf 'c' > "$R/.venv/lib/vault/__pycache__/secret_box.cpython-39.pyc"; end
grep "^generated" "$T/e.txt" | grep -qF "secret_box.cpython-39.pyc" \
  && [ "$(meta acceptance_after_rc)" = "[0]" ] \
  && ok "an ignored .pyc whose module name contains 'secret' is generated output; the run is graded" \
  || { bad "ignored secret-named .pyc: after=$(meta acceptance_after_rc)"; grep -E "^generated|OUT OF SCOPE" "$T/e.txt"; }

echo "== run size"
newrepo r38 'grep -q z a.py' 'a.py, c.py'; echo 'w = 0' >> "$R/a.py"
begin; echo 'z = 2' >> "$R/a.py"; rm "$R/c.py"; end
grep -q "^diff size: 4 lines (+1 -3)" "$T/e.txt" && ok "the run size runs from the start tree to the candidate: an earlier edit is left out, a deletion counts" \
  || { bad "run size"; grep "^diff size" "$T/e.txt"; }

finish
