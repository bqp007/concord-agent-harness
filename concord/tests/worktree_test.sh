#!/bin/bash
# Worktree regression (no network, fake qwen executor). Sections, each one runnable alone by its key (each builds its own
# worktrees):
#   N  wt.py new, list and done, locks per set of files, "last", the main snapshot, the plan archive (T1-T11)
#   F  fork and join of a ticket's uncommitted work; committed, staged and ignored work of the fork (T8)
#   G  join of a fork graded by a PASS run (TJ)
#   O  done and join do not over-refuse; user symlinks; the branch, permission bits, literal names (repositories r5-r14)
#   C  a closed plan is closed for its ticket checkout and its forks; a fork runs under its origin's approval
#   B  wt.py new: the base it cuts from, branch names, nothing left behind by a failed add, no .git/config write
#   L  done and join against the run locks
# Run: bash concord/tests/worktree_test.sh [N|F|G|O|C|B|L]...   (no key = every section; exit 0 = all passed)
. "$(dirname "$0")/lib.sh"; sections "N F G O C B L" "$@"; fixture
M="$T/mainrepo"; mkdir -p "$M"
gd(){ git -C "$1" rev-parse --path-format=absolute --git-dir; }
(
  cd "$M" && git init -q
  printf 'x = 1\n' > a.py; printf '.claude/\nbuild/\nresults/\n' > .gitignore
  git add -A && git commit -qm init
  mkdir -p data bench && dd if=/dev/zero of=data/blob bs=1k count=64 2>/dev/null && printf 'b\n' > bench/b.json
  echo "data/" >> .git/info/exclude                       # data = ignored folder (like .venv); bench = untracked (??)
  mkdir -p .claude && printf -- '---\nname: t\nenabled: true\nevent: bash\npattern: never-matches-xyz\n---\nx\n' > .claude/hookify.t.local.md
  printf '{"permissions": {"allow": []}}\n' > .claude/settings.local.json
)
plan(){ cat > "$1/PLAN_T.md" <<'EOF'
# Plan
## Phase 1 - change a
Executor: deepseek-flash
Files: a.py
Acceptance:
- `grep -q y a.py`
EOF
}
mstat(){ git -C "$M" status --porcelain -uall --ignored | grep -v "^!! .claude/worktrees/"; }
if sel N; then
MAIN_BEFORE=$(mstat)
echo "== wt.py new (links + copies)"
$WT new T1 --repo "$M" --no-fetch --base main --link data --link bench > "$T/n1.txt" 2>&1; sed 's/^/     /' "$T/n1.txt"
W1="$M/.claude/worktrees/T1"
[ -L "$W1/data" ] && [ "$(readlink "$W1/data")" = "$M/data" ] && [ -L "$W1/bench" ] && ok "data + bench linked to main checkout" || bad "links"
[ -f "$W1/.claude/hookify.t.local.md" ] && [ ! -L "$W1/.claude/hookify.t.local.md" ] && [ -f "$W1/.claude/settings.local.json" ] && [ ! -L "$W1/.claude/settings.local.json" ] \
  && ok "hookify rule and settings.local.json copied (not linked)" || { bad "copies"; ls -la "$W1/.claude"; }
[ "$(git -C "$W1" branch --show-current)" = "feature/T1" ] && ok "branch feature/T1" || bad "branch name"
[ -z "$(git -C "$W1" status --porcelain)" ] && ok "worktree status clean (links hidden)" || bad "worktree status: $(git -C "$W1" status --porcelain | tr '\n' ' ')"
[ "$(mstat)" = "$MAIN_BEFORE" ] && ok "main checkout status unchanged apart from the worktree (bench ??, data !!)" \
  || { bad "main status changed"; echo "before: $MAIN_BEFORE" | tr '\n' ' '; echo; echo "after:  $(mstat | tr '\n' ' ')"; }
$WT new T2 --repo "$M" --no-fetch --base main --link data --link bench > /dev/null 2>&1; W2="$M/.claude/worktrees/T2"
[ "$(grep -c '^/bench$' "$M/.git/info/exclude")" = 1 ] && ok "exclude patterns added once" || bad "duplicate patterns: $(tr '\n' ' ' < "$M/.git/info/exclude")"
plan "$W1"; plan "$W2"; plan "$M"; mkdir -p "$T/orig"; plan "$T/orig"; approve PLAN_T.md "$M"
echo "== sibling worktrees holding a plan of the same name are separate tickets"
# One approval per ticket: the plan text is the same everywhere, so only the ticket tells the checkouts apart.
$DP --begin 1 --label implementer --plan PLAN_T.md --repo "$W1" > "$T/s1.txt" 2>&1; RS1=$?; [ $RS1 -eq 0 ] && $DP --abort last --repo "$W1" > /dev/null 2>&1
approve PLAN_T.md "$W1"
$DP --begin 1 --label implementer --plan PLAN_T.md --repo "$W2" > "$T/s2.txt" 2>&1; RS2=$?; [ $RS2 -eq 0 ] && $DP --abort last --repo "$W2" > /dev/null 2>&1
$DP --begin 1 --label implementer --plan PLAN_T.md --repo "$W1" > "$T/s3.txt" 2>&1; RS3=$?; [ $RS3 -eq 0 ] && $DP --abort last --repo "$W1" > /dev/null 2>&1
[ $RS1 -eq 11 ] && [ $RS2 -eq 11 ] && [ $RS3 -eq 0 ] \
  && ok "an approval in the main checkout, then in T1, opens neither the other worktree's same-named plan (exit 11) nor anything but its own" \
  || { bad "sibling tickets: T1 before its approval rc=$RS1, T2 after T1's approval rc=$RS2, T1 after its own approval rc=$RS3"; tail -2 "$T/s2.txt"; }
approve PLAN_T.md "$W2"
echo "== parallel runs: T1 and T2 at once, main too"
# T1 holds its lock until $T/release exists (at most 2 min), so the same-checkout block does not depend on runner speed.
FAKE_ACTIONS="i=0; while [ ! -e '$T/release' ] && [ \$i -lt 1200 ]; do sleep 0.1; i=\$((i+1)); done; echo y >> a.py" \
  $DP 1 --plan PLAN_T.md --via qwen --model fake/m --no-baseline --repo "$W1" > "$T/r1.txt" 2>&1 & P1=$!
L1="$(git -C "$W1" rev-parse --path-format=absolute --git-dir)/concord.lock"
i=0; until [ -e "$L1" ] || [ $i -ge 600 ]; do sleep 0.1; i=$((i+1)); done
FAKE_ACTIONS='echo y >> a.py' $DP 1 --plan PLAN_T.md --via qwen --model fake/m --no-baseline --repo "$W2" > "$T/r2.txt" 2>&1; R2=$?
FAKE_ACTIONS='echo y >> a.py' $DP 1 --plan PLAN_T.md --via qwen --model fake/m --no-baseline --repo "$M" > "$T/r3.txt" 2>&1; R3=$?
FAKE_ACTIONS='true' $DP 1 --plan PLAN_T.md --via qwen --model fake/m --no-baseline --repo "$W1" > "$T/r4.txt" 2>&1; R4=$?
touch "$T/release"; wait $P1; R1=$?
[ "$R1 $R2 $R3" = "0 0 0" ] && ok "T2 and the main checkout ran while T1 was running, and T1's run completed" || { bad "parallel runs rc=$R1/$R2/$R3"; tail -3 "$T"/r[123].txt; }
# locked FILE RUN NAME: the run that wrote FILE was refused for the live RUN, and the refusal names NAME
locked(){ [ -n "$2" ] && grep -F -- "$2" "$1" | grep -qF -- "$3"; }
[ $R4 -eq 2 ] && locked "$T/r4.txt" "$(rid "$T/r1.txt")" a.py \
  && ok "second run in T1 blocked (same checkout), naming the live run and the shared file" || { bad "same-checkout block rc=$R4"; tail -3 "$T/r4.txt"; }
grep "OUT OF SCOPE" "$T/r3.txt" | grep -qv ": none" && bad "main run flagged out-of-scope files: $(grep -i 'out of scope' "$T/r3.txt")" || ok "main run saw no worktree files"
echo "== lock per set of files: disjoint runs share a checkout (2026-11-15, kit-flow)"
printf '# Plan\n## Test plan\n| Behavior | Existing tests | Action | Home |\n|---|---|---|---|\n| b | none | ADD | b.py |\n| c | none | ADD | c.py |\n\n## Phase 1 - change a\nExecutor: deepseek-flash\nFiles: a.py\nFollow-through: docs/**\nAcceptance:\n- `grep -q y a.py b.py c.py`\n\n## Phase 2 - make b\nExecutor: deepseek-flash\nFiles: b.py, z.py, c.py\nAcceptance:\n- `grep -q y b.py`\n\n## Phase 3 - no Files\nExecutor: deepseek-flash\nAcceptance:\n- `true`\n\n## Phase 4 - document d\nExecutor: deepseek-flash\nFiles: d.py\nFollow-through: docs/a.md\nAcceptance:\n- `grep -q y d.py`\n' > "$W1/PLAN_F.md"; printf 'c\n' > "$W1/c.py"
approve PLAN_F.md "$W1"
FAKE_ACTIONS="i=0; while [ ! -e '$T/release2' ] && [ \$i -lt 1200 ]; do sleep 0.1; i=\$((i+1)); done; echo y >> a.py" \
  $DP 1 --plan PLAN_F.md --via qwen --model fake/m --no-baseline --repo "$W1" > "$T/f1.txt" 2>&1 & PF=$!
i=0; until [ -e "$L1" ] || [ $i -ge 600 ]; do sleep 0.1; i=$((i+1)); done
printf 'z\n' > "$W1/z.py"; FAKE_ACTIONS='echo y > b.py; rm z.py; echo y >> c.py' $DP 2 --plan PLAN_F.md --via qwen --model fake/m --no-baseline --repo "$W1" > "$T/f2.txt" 2>&1; F2=$?
FAKE_ACTIONS='true' $DP 3 --plan PLAN_F.md --via qwen --model fake/m --no-baseline --repo "$W1" > "$T/f3.txt" 2>&1; F3=$?
FAKE_ACTIONS='true' $DP 4 --plan PLAN_F.md --via qwen --model fake/m --no-baseline --repo "$W1" > "$T/f5.txt" 2>&1; F5=$?
touch "$T/release2"; wait $PF; F1=$?
[ $F2 -eq 0 ] && grep -q "b.py" "$T/f2.txt" && ok "a run with disjoint Files ran in the same checkout while another ran" \
  || { bad "disjoint run rc=$F2"; tail -3 "$T/f2.txt"; }
[ $F3 -eq 2 ] && locked "$T/f3.txt" "$(rid "$T/f1.txt")" "" \
  && ok "a run with no Files is refused while another runs (exit 2)" || { bad "no-Files run rc=$F3"; tail -3 "$T/f3.txt"; }
[ $F5 -eq 2 ] && locked "$T/f5.txt" "$(rid "$T/f1.txt")" "docs/**" \
  && ok "a run whose Follow-through overlaps the live run's Follow-through is refused, naming the shared pattern (exit 2)" \
  || { bad "follow-through lock rc=$F5"; tail -3 "$T/f5.txt"; }
[ $F1 -eq 0 ] && ! grep -E "^(OUT OF SCOPE|DELETED)" "$T/f1.txt" | grep -qE "b.py|z.py" && grep -q "^diff size: 1 lines (+1 -0)" "$T/f1.txt" \
  && ! grep -q "^REJECTED" "$T/f1.txt" \
  && ok "the long run leaves the concurrent run's b.py, c.py and deleted z.py out of OUT OF SCOPE, DELETED, its diff size and its rejection" \
  || { bad "concurrent scope rc=$F1"; grep -iE "scope|deleted|acceptance|diff size" "$T/f1.txt"; }
RF1=$(rid "$T/f1.txt"); printf 'z\n' > "$W1/z.py"
$DP --verdict "$RF1" PASS --repo "$W1" > "$T/fv.txt" 2>&1; RV=$?
[ $RV -eq 0 ] && ok "a later change to a file of the run that ran beside it (z.py) leaves the long run's PASS alone" \
  || { bad "concurrent PASS rc=$RV"; cat "$T/fv.txt"; }
rm -f "$W1/z.py"
[ ! -e "$L1" ] && ok "the lock file is gone once both runs ended" || bad "lock file left: $(cat "$L1" 2>&1)"
printf '{"pid": %s, "child": null, "run": "old-run", "manual": false, "repo": "%s"}\n' "$(sh -c 'echo $$')" "$W1" > "$L1"      # one holder (a dead pid), no files: written before 2026-11-15
FAKE_ACTIONS='true' $DP 3 --plan PLAN_F.md --via qwen --model fake/m --no-baseline --repo "$W1" > "$T/f4.txt" 2>&1; F4=$?
[ $F4 -ne 0 ] && grep -qF "$L1" "$T/f4.txt" && grep -q '"old-run"' "$L1" \
  && ok "a concord.lock in the single-holder format (before 2026-11-15) is refused, named and left in place" || { bad "single-holder lock rc=$F4"; tail -3 "$T/f4.txt"; }
rm -f "$L1"
rm -f "$W1/b.py" "$W1/c.py" "$W1/PLAN_F.md"
echo "== 'last' is per checkout"
L1=$($DP --show last --repo "$W1" 2>&1 | grep -m1 "^DELEGATE RESULT"); L2=$($DP --show last --repo "$W2" 2>&1 | grep -m1 "^DELEGATE RESULT")
[ -n "$L1" ] && [ "$L1" != "$L2" ] && ok "--show last differs per worktree" || { bad "last isolation: [$L1] [$L2]"; $DP --show last --repo "$W1" 2>&1 | head -3; }
printf -- '- a binding note\n' > "$T/concord/repo-notes/mainrepo.md"
$DP 1 --plan PLAN_T.md --via qwen --model fake/m --dry-run --repo "$W1" > "$T/out.txt" 2>&1
line "repo notes:" "$T/concord/repo-notes/mainrepo.md" && ok "from inside a worktree the dry run names the notes of the repository, not of the worktree's folder" \
  || { bad "notes line"; grep "repo notes" "$T/out.txt"; }
unit "main snapshot ignores files created inside a worktree" "$M" "$W1/new_root_file.txt" <<'EOF'
import sys
from pathlib import Path
from concordlib.tree import compare, snapshot
main, new = Path(sys.argv[1]), Path(sys.argv[2])
pre = snapshot(main)
new.write_text("x")                                   # another session's executor creates a file in its worktree
post = snapshot(main)
new.unlink()
assert compare(pre, post, main) == ([], [], []), compare(pre, post, main)
EOF
echo "== wt.py list: overlap between worktrees, drift of the base"
printf 't\n' > "$W1/t1_only.py"
mkdir -p "$W1/newdir" "$W2/newdir"; printf '1\n' > "$W1/newdir/one.py"; printf '2\n' > "$W2/newdir/two.py"
$WT list --repo "$M" > "$T/l1.txt" 2>&1; sed 's/^/     /' "$T/l1.txt"
rm -rf "$W1/newdir" "$W2/newdir"
[ "$(grep '^OVERLAP' "$T/l1.txt")" = "OVERLAP a.py: T1, T2" ] \
  && ok "one OVERLAP line, for a.py: not for a file of one worktree, new files in a same-named new folder or the plans" || { bad "OVERLAP lines"; grep '^OVERLAP' "$T/l1.txt"; }
git -C "$M" commit -qm "main moves" a.py
$WT list --repo "$M" > "$T/l2.txt" 2>&1; sed 's/^/     /' "$T/l2.txt"
! grep -q "^DRIFT" "$T/l1.txt" && grep -q "^DRIFT T1: .*1 commit.*a\.py" "$T/l2.txt" \
  && ok "no DRIFT line until the base moves; then T1's line names a.py, which the base changed too" || { bad "DRIFT lines"; grep '^DRIFT' "$T/l1.txt" "$T/l2.txt"; }
echo "== wt.py done refuses while dirty, touches nothing"
$WT done T1 --repo "$M" > "$T/d1.txt" 2>&1; D1=$?
[ $D1 -ne 0 ] && grep -q "a.py" "$T/d1.txt" && ! grep -q "PLAN_T.md" "$T/d1.txt" && [ -L "$W1/data" ] && [ -f "$W1/.claude/hookify.t.local.md" ] && [ -f "$W1/PLAN_T.md" ] \
  && ok "done refused (dirty): names a.py and not the plan; links, rules and plan intact" || { bad "dirty done rc=$D1"; cat "$T/d1.txt"; }
git -C "$W1" add a.py t1_only.py && git -C "$W1" commit -qm "t1 work"
$WT done T1 --repo "$M" > "$T/d2.txt" 2>&1; D2=$?
[ $D2 -eq 0 ] && [ ! -e "$W1" ] && [ -f "$M/data/blob" ] && [ -f "$M/bench/b.json" ] && git -C "$M" show-ref --verify --quiet refs/heads/feature/T1 \
  && ok "done removed T1 after the commit; the linked folders and the branch stay" || { bad "done rc=$D2"; cat "$T/d2.txt"; git -C "$W1" status --porcelain; }
cmp -s "$T/orig/PLAN_T.md" "$M/.git/concord/plans/T1/PLAN_T.md" && grep -q "^archived: .*plans/T1/PLAN_T.md" "$T/d2.txt" \
  && ok "plan archived to .git/concord/plans/T1 before removal" || { bad "plan archive"; cat "$T/d2.txt"; ls -R "$M/.git/concord/plans" 2>&1 | head; }
git -C "$W2" checkout -q -- a.py
echo "== done refuses to drop ignored data, refuses on protected files, never half-removes"
mkdir -p "$W2/build" "$W2/results" && printf 'o\n' > "$W2/build/out.o" && printf 'r\n' > "$W2/results/r.json"
$WT done T2 --repo "$M" > "$T/d3.txt" 2>&1; D3=$?
[ $D3 -ne 0 ] && grep -q "results/" "$T/d3.txt" && grep -q "build/" "$T/d3.txt" && [ -L "$W2/data" ] && [ -f "$W2/results/r.json" ] && [ -f "$W2/build/out.o" ] \
  && ok "refused: lists the ignored results/ and build/ (build output is no longer disposable), worktree intact" || { bad "ignored-data check rc=$D3"; cat "$T/d3.txt"; }
# chmod 444 stands in for the sandbox's write protection; the changed mode also makes the file an edited copy, which --force drops
rm -rf "$W2/results" "$W2/build"; chmod 444 "$W2/.claude/settings.local.json"
$WT done T2 --force --repo "$M" > "$T/d4.txt" 2>&1; D4=$?
[ $D4 -ne 0 ] && grep -q "settings.local.json" "$T/d4.txt" && [ -L "$W2/data" ] && [ -f "$W2/PLAN_T.md" ] && [ ! -e "$M/.git/concord/plans/T2/PLAN_T.md" ] \
  && ok "refused, also with --force: the protected file named, nothing touched, nothing archived" || { bad "protected check rc=$D4"; cat "$T/d4.txt"; }
chmod 644 "$W2/.claude/settings.local.json"
$WT done T2 --repo "$M" > "$T/d5.txt" 2>&1 && [ ! -e "$W2" ] && ok "T2 removed (its copies of .claude files unchanged, no ignored output left)" || { bad "T2 remove"; cat "$T/d5.txt"; }
# one worktree holds two kinds of user work: an untracked file (done's check of uncommitted work) and an edited copy of
# .claude/settings.local.json (its later check of ignored files)
$WT new T9 --repo "$M" --no-fetch --base main > /dev/null 2>&1; W9="$M/.claude/worktrees/T9"
printf '{"permissions": {"allow": ["Bash(ls)"]}}\n' > "$W9/.claude/settings.local.json"
git -C "$M" config status.showUntrackedFiles no; printf 'mine\n' > "$W9/notes9.txt"
$WT done T9 --repo "$M" > "$T/d9a.txt" 2>&1; D9A=$?; git -C "$M" config --unset status.showUntrackedFiles
[ $D9A -ne 0 ] && grep -q "notes9.txt" "$T/d9a.txt" && [ -f "$W9/notes9.txt" ] \
  && ok "an untracked file is user work even when status.showUntrackedFiles is no: done refuses and names it" || { bad "untracked under showUntrackedFiles=no rc=$D9A"; cat "$T/d9a.txt"; }
rm -f "$W9/notes9.txt"
$WT done T9 --repo "$M" > "$T/d9b.txt" 2>&1; D9B=$?
[ $D9B -ne 0 ] && grep -q "settings.local.json" "$T/d9b.txt" && [ -f "$W9/.claude/settings.local.json" ] && ok "an edited copy of .claude/settings.local.json is user work: done refuses and names it" || { bad "edited copy rc=$D9B"; cat "$T/d9b.txt"; }
$WT done T9 --repo "$M" --force > /dev/null 2>&1
echo "== done without a plan; done --force keeps the plan"
$WT new T3 --repo "$M" --no-fetch --base main > /dev/null 2>&1; W3="$M/.claude/worktrees/T3"
$WT done T3 --repo "$M" > "$T/d6.txt" 2>&1 && [ ! -e "$W3" ] && ! grep -q "^archived:" "$T/d6.txt" && [ -z "$(ls -A "$M/.git/concord/plans/T3" 2>/dev/null)" ] \
  && ok "worktree without a plan removed, nothing archived" || { bad "no-plan done"; cat "$T/d6.txt"; }
$WT new T4 --repo "$M" --no-fetch --base main > /dev/null 2>&1; W4="$M/.claude/worktrees/T4"; plan "$W4"; printf 'n\n' > "$W4/notes.txt"
printf 'my own notes\n' > "$W4/PLANNING.md"
$WT done T4 --repo "$M" > "$T/d7.txt" 2>&1; D7=$?
[ $D7 -ne 0 ] && grep -q "notes.txt" "$T/d7.txt" && grep -q "PLANNING.md" "$T/d7.txt" && ! grep -q "PLAN_T.md" "$T/d7.txt" && [ -f "$W4/PLAN_T.md" ] && [ -f "$W4/PLANNING.md" ] \
  && ok "refused: lists the uncommitted notes.txt and PLANNING.md (only PLAN_*.md is a plan), not the plan" || { bad "T4 refusal rc=$D7"; cat "$T/d7.txt"; }
$WT done T4 --repo "$M" --force > "$T/d8.txt" 2>&1 && [ ! -e "$W4" ] && cmp -s "$T/orig/PLAN_T.md" "$M/.git/concord/plans/T4/PLAN_T.md" && [ ! -e "$M/.git/concord/plans/T4/PLANNING.md" ] \
  && ok "--force removed T4 and still archived the plan, the plan alone" || { bad "T4 --force"; cat "$T/d8.txt"; ls "$M/.git/concord/plans/T4"; }
echo "== done never deletes a real folder that replaced a link"
$WT new T6 --repo "$M" --no-fetch --base main --link data > /dev/null 2>&1; W6="$M/.claude/worktrees/T6"
rm "$W6/data"; mkdir "$W6/data"; printf 'mine\n' > "$W6/data/work.csv"
$WT done T6 --repo "$M" > "$T/d9.txt" 2>&1; D9=$?
[ $D9 -ne 0 ] && grep -q "data" "$T/d9.txt" && [ -f "$W6/data/work.csv" ] && [ -f "$M/data/blob" ] \
  && ok "refused: real data/ folder inside the worktree listed, nothing deleted" || { bad "real-folder done rc=$D9"; cat "$T/d9.txt"; }
rm -rf "$W6/data"; $WT done T6 --repo "$M" > /dev/null 2>&1
echo "== failed removal leaves plan and links in place"
$WT new T7 --repo "$M" --no-fetch --base main --link bench > /dev/null 2>&1; W7="$M/.claude/worktrees/T7"; plan "$W7"
git -C "$M" worktree lock "$W7"
$WT done T7 --repo "$M" > "$T/d10.txt" 2>&1; D10=$?
[ $D10 -ne 0 ] && [ -f "$W7/PLAN_T.md" ] && [ -L "$W7/bench" ]; R7=$?
git -C "$M" worktree unlock "$W7"
$WT done T7 --repo "$M" > "$T/d11.txt" 2>&1 && [ ! -e "$W7" ] && [ $R7 -eq 0 ] && ok "locked worktree: removal refused, plan and link restored; once unlocked it is removed" \
  || { bad "locked done rc=$D10"; cat "$T/d10.txt" "$T/d11.txt"; }
echo "== archive never overwrites an earlier plan of the same ticket"
$WT new T1 --repo "$M" --no-fetch > /dev/null 2>&1; plan "$W1"; echo "# second round" >> "$W1/PLAN_T.md"
$WT done T1 --repo "$M" > "$T/d12.txt" 2>&1 || { bad "second T1 done"; cat "$T/d12.txt"; }
SECOND=$(ls "$M/.git/concord/plans/T1/" | grep -x 'PLAN_T\.[0-9]\{8\}-[0-9]\{6\}\.md' | head -1)
cmp -s "$T/orig/PLAN_T.md" "$M/.git/concord/plans/T1/PLAN_T.md" && [ -n "$SECOND" ] && grep -q "second round" "$M/.git/concord/plans/T1/$SECOND" \
  && ok "first archive intact, second plan saved beside it under its own name" || { bad "archive overwrite"; ls -la "$M/.git/concord/plans/T1/"; }
fi

if sel F; then
echo "== fork and join: a phase's own worktree holding the ticket's uncommitted work"
$WT new T8 --repo "$M" --no-fetch --base main --link data > /dev/null 2>&1; W8="$M/.claude/worktrees/T8"
printf 'x = 2\n' > "$W8/a.py"; printf 'n = 1\n' > "$W8/new.py"; printf '# Plan T8\n' > "$W8/PLAN_T8.md"
st8(){ git -C "$W8" status --porcelain -uall; git -C "$W8" rev-parse HEAD; git -C "$W8" ls-files -s; }
B8=$(st8)
$WT fork T8 2 --repo "$W8" > "$T/f1.txt" 2>&1; RF=$?; F8="$M/.claude/worktrees/T8-p2"
[ $RF -eq 0 ] && grep -qF "$F8" "$T/f1.txt" && [ "$(cat "$F8/a.py" 2>/dev/null)" = "x = 2" ] && [ -f "$F8/new.py" ] \
  && [ -f "$F8/PLAN_T8.md" ] && [ -L "$F8/data" ] && ok "fork holds the tracked edit, the untracked file, the plan and the links" \
  || { bad "fork rc=$RF"; cat "$T/f1.txt"; }
[ "$(st8)" = "$B8" ] && ok "fork leaves the ticket's HEAD, index and status alone" || bad "fork changed the ticket worktree"
$WT fork T8 2 --repo "$W8" > "$T/f2.txt" 2>&1; RF2=$?
[ $RF2 -eq 2 ] && grep -q "exists" "$T/f2.txt" && ok "a second fork of the same phase exits 2" || { bad "second fork rc=$RF2"; cat "$T/f2.txt"; }
printf 'x = 3\n' > "$F8/a.py"; printf 'm = 1\n' > "$F8/made.py"
$WT join T8 2 --repo "$W8" --ungraded > "$T/j1.txt" 2>&1; RJ=$?
[ $RJ -eq 0 ] && [ "$(cat "$W8/a.py")" = "x = 3" ] && [ "$(cat "$W8/made.py" 2>/dev/null)" = "m = 1" ] && [ "$(cat "$W8/new.py")" = "n = 1" ] \
  && [ ! -e "$F8" ] && [ -f "$M/data/blob" ] && grep -q ungraded "$T/j1.txt" && ok "join --ungraded applies the phase's changes, says they are ungraded and removes the fork (link target kept)" \
  || { bad "join rc=$RJ"; cat "$T/j1.txt"; }
$WT fork T8 3 --repo "$W8" > /dev/null 2>&1; F9="$M/.claude/worktrees/T8-p3"
[ -d "$F9" ] && printf 'x = 4\n' > "$F9/a.py"; printf 'x = 5\n' > "$W8/a.py"
$WT join T8 3 --repo "$W8" --ungraded > "$T/j2.txt" 2>&1; RJ2=$?
[ $RJ2 -eq 2 ] && [ -d "$F9" ] && [ "$(cat "$W8/a.py")" = "x = 5" ] && grep -q "a.py" "$T/j2.txt" \
  && ok "a conflicting ticket edit: join exits 2, names a.py, keeps the fork" || { bad "conflict join rc=$RJ2"; cat "$T/j2.txt"; }
mkdir -p "$W8/sub"; printf 's\n' > "$W8/sub/s.txt"; F10="$M/.claude/worktrees/T8-p4"
( cd "$W8/sub" && $WT fork T8 4 > /dev/null 2>&1 ); FA=$(cat "$F10/a.py" 2>/dev/null); [ -d "$F10" ] && printf 't\n' > "$F10/top2.txt"
( cd "$W8/sub" && $WT join T8 4 --ungraded > "$T/j3.txt" 2>&1 ); RJ3=$?
[ "$FA" = "x = 5" ] && [ -f "$W8/top2.txt" ] && [ ! -e "$F10" ] \
  && ok "fork and join from a subdirectory work on the whole checkout" || { bad "subdir join rc=$RJ3"; cat "$T/j3.txt"; }
fi

if sel G; then
echo "== join: a fork graded by a PASS run"
$WT new TJ --repo "$M" --no-fetch --base main > /dev/null 2>&1; WJ="$M/.claude/worktrees/TJ"; plan "$WJ"; mv "$WJ/PLAN_T.md" "$WJ/PLAN_J.md"; A0="$(cat "$WJ/a.py")"
# gradefork N ACTIONS [PLAN]: fork N of TJ, one run of PLAN (default PLAN_J.md) phase 1 in it with PASS recorded (ACTIONS is the fake executor); sets FJ and RJ.
# Every fork of TJ and TJ itself are one ticket (wt.py fork copies TJ's checkout id), so each plan text is approved once,
# by the first fork that runs it; GAPPROVED lists the plan texts approved so far (name and checksum).
GAPPROVED=""
gradefork(){ local gp=${3:-PLAN_J.md} key; $WT fork TJ "$1" --repo "$WJ" > /dev/null 2>&1; FJ="$M/.claude/worktrees/TJ-p$1"
  key="$gp:$(cksum < "$FJ/$gp" | tr -d ' \t')"
  case " $GAPPROVED " in *" $key "*) ;; *) approve "$gp" "$FJ"; GAPPROVED="$GAPPROVED $key";; esac
  FAKE_ACTIONS="$2" $DP 1 --plan "$gp" --via qwen --model fake/m --no-baseline --repo "$FJ" > "$T/gf.txt" 2>&1
  RJ=$(rid "$T/gf.txt")
  $DP --verdict "$RJ" PASS --repo "$FJ" > "$T/gv.txt" 2>&1 || { echo "setup failed: PASS of $RJ"; cat "$T/gf.txt" "$T/gv.txt"; exit 1; }; }
# fork 1 matches its PASS run's candidate and holds cache output beside it (left out of the graded tree)
gradefork 1 'echo y >> a.py'; mkdir -p "$FJ/__pycache__" && printf 'pyc' > "$FJ/__pycache__/m.cpython-312.pyc"
# an open run in the destination: join refuses, with or without --ungraded (TJ shares the forks' ticket: fork 1's
# approval of PLAN_J.md opens --begin there)
$DP --begin 1 --label implementer --plan PLAN_J.md --repo "$WJ" > "$T/jb2.txt" 2>&1
OD=$(bid "$T/jb2.txt")
$WT join TJ 1 --repo "$WJ" > "$T/jq.txt" 2>&1; RQ=$?; $WT join TJ 1 --repo "$WJ" --ungraded > "$T/jq2.txt" 2>&1; RQ2=$?
[ -n "$OD" ] && [ "$RQ $RQ2" = "2 2" ] && [ -d "$FJ" ] && [ "$(cat "$WJ/a.py")" = "$A0" ] && grep -qF "$OD" "$T/jq.txt" && grep -qF "$OD" "$T/jq2.txt" \
  && ok "an open run in the destination: join refuses (exit 2), with or without --ungraded, nothing applied, the fork kept, the run named" \
  || { bad "join into a destination with an open run rc=$RQ/$RQ2 run=$OD"; cat "$T/jb2.txt" "$T/jq.txt" "$T/jq2.txt"; }
$DP --abort "$OD" --repo "$WJ" > /dev/null 2>&1
$WT join TJ 1 --repo "$WJ" > "$T/jg.txt" 2>&1; RG=$?
CAND=$(python3 -I -c "import json,sys; print(json.load(open(sys.argv[1]))['verdict_candidate'])" "$M/.git/concord/$RJ/meta.json")
JT=$(cd "$WJ" && cp "$(git rev-parse --path-format=absolute --git-path index)" "$T/jidx" && GIT_INDEX_FILE="$T/jidx" git add -A && GIT_INDEX_FILE="$T/jidx" git rm --cached -q --ignore-unmatch -- 'PLAN_*.md' && GIT_INDEX_FILE="$T/jidx" git write-tree)
[ $RG -eq 0 ] && [ ! -e "$FJ" ] && [ "$(cat "$WJ/a.py")" != "$A0" ] && [ ! -e "$WJ/__pycache__/m.cpython-312.pyc" ] && [ "$JT" = "$CAND" ] && grep -qF "$RJ" "$T/jg.txt" \
  && ok "a fork that still matches its PASS run's candidate joins, the candidate's tree applied without the cache output beside it, and join names the run" \
  || { bad "graded join rc=$RG tree=$JT candidate=$CAND"; cat "$T/jg.txt"; }
rm -rf "$WJ/__pycache__"
$WT fork TJ 1 --repo "$WJ" > /dev/null 2>&1; $WT join TJ 1 --repo "$WJ" > "$T/jn.txt" 2>&1; RN=$?
[ $RN -ne 0 ] && [ -d "$FJ" ] && grep -qF "no Concord run graded this fork" "$T/jn.txt" && grep -qF -- "--ungraded" "$T/jn.txt" \
  && ok "a fork made again at a joined fork's path counts only its own runs (none here), not the old fork's PASS: refused and kept, naming --ungraded" \
  || { bad "re-made fork join rc=$RN"; cat "$T/jn.txt"; }
$WT join TJ 1 --repo "$WJ" --ungraded > /dev/null 2>&1
git -C "$WJ" checkout -q -- a.py
gradefork 2 'echo y >> a.py'; printf 'extra = 1\n' > "$FJ/extra.py"
$WT join TJ 2 --repo "$WJ" > "$T/jr.txt" 2>&1; RR=$?
[ $RR -ne 0 ] && [ -d "$FJ" ] && [ "$(cat "$WJ/a.py")" = "$A0" ] && [ ! -e "$WJ/extra.py" ] && grep -qF "extra.py" "$T/jr.txt" \
  && grep -qF "concord.py --grade $RJ" "$T/jr.txt" && grep -qF -- "--ungraded" "$T/jr.txt" \
  && ok "a fork whose files changed after its PASS: join refuses with nothing applied, the fork kept, naming the file, --grade and --ungraded" \
  || { bad "changed-fork join rc=$RR"; cat "$T/jr.txt"; }
$WT join TJ 2 --repo "$WJ" --force > "$T/jf.txt" 2>&1; RF=$?
[ $RF -ne 0 ] && [ -d "$FJ" ] && ok "--force drops join blockers only: it does not override the grading check" || { bad "--force overrode the grading check rc=$RF"; cat "$T/jf.txt"; }
$WT join TJ 2 --repo "$WJ" --ungraded > "$T/ju.txt" 2>&1; RU=$?
[ $RU -eq 0 ] && [ -f "$WJ/extra.py" ] && [ ! -e "$FJ" ] && grep -qF "ungraded" "$T/ju.txt" \
  && ok "join --ungraded joins the changed fork and prints that it did" || { bad "--ungraded join rc=$RU"; cat "$T/ju.txt"; }
rm -f "$WJ/extra.py"; git -C "$WJ" checkout -q -- a.py
# a fork with an open run is not joined, with or without --ungraded
$WT fork TJ 3 --repo "$WJ" > /dev/null 2>&1; FJ="$M/.claude/worktrees/TJ-p3"      # PLAN_J.md: approved by fork 1
$DP --begin 1 --label implementer --plan PLAN_J.md --repo "$FJ" > "$T/jb.txt" 2>&1
OB=$(bid "$T/jb.txt"); echo y >> "$FJ/a.py"
$WT join TJ 3 --repo "$WJ" > "$T/jo.txt" 2>&1; RO=$?; $WT join TJ 3 --repo "$WJ" --ungraded > "$T/jo2.txt" 2>&1; RO2=$?
[ -n "$OB" ] && [ "$RO $RO2" = "2 2" ] && [ -d "$FJ" ] && [ "$(cat "$WJ/a.py")" = "$A0" ] && grep -qF "$OB" "$T/jo.txt" && grep -qF "$OB" "$T/jo2.txt" \
  && ok "a fork with an open run: join refuses (exit 2), with or without --ungraded, nothing applied, the fork kept, the run named" \
  || { bad "open-run join rc=$RO/$RO2 run=$OB"; cat "$T/jb.txt" "$T/jo.txt" "$T/jo2.txt"; }
$DP --abort "$OB" --repo "$FJ" > /dev/null 2>&1; git -C "$FJ" checkout -q -- a.py; $WT join TJ 3 --repo "$WJ" --ungraded > /dev/null 2>&1
# the destination changed after the fork: the joined result is graded before the fork goes. One fork serves three joins:
# the destination breaks the run's acceptance (broken.flag); it changes while join grades the joined result (once
# $T/race.on exists, the acceptance command writes broken.flag into it); it changed elsewhere only (other.txt)
printf '# Plan\n## Phase 1 - change a\nExecutor: deepseek-flash\nFiles: a.py\nAcceptance:\n- `grep -q y a.py && [ ! -e broken.flag ] && { [ ! -e %s/race.on ] || touch %s/broken.flag; }`\n' "$T" "$WJ" > "$WJ/PLAN_K.md"
gradefork 5 'echo y >> a.py' PLAN_K.md; printf 'b\n' > "$WJ/broken.flag"
$WT join TJ 5 --repo "$WJ" > "$T/jd.txt" 2>&1; RD=$?
[ $RD -ne 0 ] && [ -d "$FJ" ] && [ "$(cat "$WJ/a.py")" = "$A0" ] \
  && ok "the destination changed after the fork and the joined result fails the run's acceptance: join refuses, nothing applied, the fork kept" \
  || { bad "join onto a breaking destination rc=$RD"; cat "$T/jd.txt"; }
rm -f "$WJ/broken.flag"; printf 'o\n' > "$WJ/other.txt"; touch "$T/race.on"
$WT join TJ 5 --repo "$WJ" > "$T/jl.txt" 2>&1; RL=$?
[ $RL -ne 0 ] && [ -d "$FJ" ] && [ "$(cat "$WJ/a.py")" = "$A0" ] && grep -qF "broken.flag" "$T/jl.txt" \
  && ok "the destination changes while join grades the joined result: join refuses, nothing applied, the fork kept, the change named" \
  || { bad "destination changed during the join's grading rc=$RL"; cat "$T/jl.txt"; }
rm -f "$T/race.on" "$WJ/broken.flag"
$WT join TJ 5 --repo "$WJ" > "$T/jd2.txt" 2>&1; RD2=$?
[ $RD2 -eq 0 ] && [ ! -e "$FJ" ] && [ "$(cat "$WJ/a.py")" != "$A0" ] && [ -f "$WJ/other.txt" ] \
  && ok "the destination changed elsewhere: the joined result passes the run's acceptance and join applies it" \
  || { bad "join onto a changed destination rc=$RD2"; cat "$T/jd2.txt"; }
rm -f "$WJ/other.txt" "$WJ/PLAN_K.md"; git -C "$WJ" checkout -q -- a.py
# a grading file the tree does not hold (a link to a file outside it) changes after the PASS: the trees still match, and
# join refuses to reuse the grade
mkdir -p "$T/shared" "$WJ/tests"; printf 'grep -q y a.py\n' > "$T/shared/check.sh"; ln -s "$T/shared/check.sh" "$WJ/tests/check.sh"
printf '# Plan\n## Test plan\n| Behavior | Existing tests | Action | Home |\n|---|---|---|---|\n| a | check | KEEP | tests/check.sh |\n## Phase 1 - change a\nExecutor: deepseek-flash\nFiles: a.py\nAcceptance:\n- `sh tests/check.sh`\n' > "$WJ/PLAN_P.md"
gradefork 8 'echo y >> a.py' PLAN_P.md; printf 'exit 1\n' > "$T/shared/check.sh"
$WT join TJ 8 --repo "$WJ" > "$T/jp.txt" 2>&1; RP=$?
[ $RP -ne 0 ] && [ -d "$FJ" ] && [ "$(cat "$WJ/a.py")" = "$A0" ] && grep -qF "tests/check.sh" "$T/jp.txt" \
  && ok "a pinned grading file changes after the PASS while the trees still match: join refuses to reuse the grade, nothing applied, the fork kept" \
  || { bad "join reused a grade whose pinned grading file changed rc=$RP"; cat "$T/jp.txt"; }
# the grading file put back, the same fork's join reaches the apply, and the destination changes right after it (a git
# that writes into it once the change is applied): join keeps the fork and says the change is applied but not graded
printf 'grep -q y a.py\n' > "$T/shared/check.sh"
mkdir -p "$T/gitwrap"; printf '#!/bin/sh\n"%s" "$@"; rc=$?\n[ "$3 $4" = "apply --binary" ] && touch "$2/late.txt"\nexit $rc\n' "$(command -v git)" > "$T/gitwrap/git"; chmod +x "$T/gitwrap/git"
PATH="$T/gitwrap:$PATH" $WT join TJ 8 --repo "$WJ" > "$T/jz.txt" 2>&1; RZ=$?
[ $RZ -ne 0 ] && [ -d "$FJ" ] && [ "$(cat "$WJ/a.py")" != "$A0" ] && grep -qF "late.txt" "$T/jz.txt" && grep -qxF "applied: a.py" "$T/jz.txt" \
  && ok "the destination changes right after the apply: join fails, keeps the fork and names the applied file and the late one" \
  || { bad "a change right after the apply rc=$RZ"; cat "$T/jz.txt"; }
rm -f "$WJ/late.txt"; git -C "$WJ" checkout -q -- a.py; $WT join TJ 8 --repo "$WJ" > /dev/null 2>&1
rm -f "$WJ/tests/check.sh" "$WJ/PLAN_P.md"; rmdir "$WJ/tests" 2>/dev/null; git -C "$WJ" checkout -q -- a.py
$WT done TJ --repo "$M" --force > /dev/null 2>&1
fi

if sel F; then
echo "== join: committed work, the checkout it runs in, staged and ignored work of the fork"
git -C "$M" worktree remove --force "$F9" > /dev/null 2>&1
printf 'x = 5\n' > "$W8/a.py"; $WT fork T8 5 --repo "$W8" > /dev/null 2>&1; F5="$M/.claude/worktrees/T8-p5"; [ -d "$F5" ] || setup_failed "fork 5"
printf 'x = 7\n' > "$F5/a.py"; printf 'k = 1\n' > "$F5/kept.py"; git -C "$F5" add -A; git -C "$F5" -c user.email=t@t -c user.name=t commit -qm "work in the fork"
$WT join T8 5 --repo "$W8" --ungraded > "$T/j5.txt" 2>&1; RJ5=$?
[ $RJ5 -eq 0 ] && [ "$(cat "$W8/a.py")" = "x = 7" ] && [ "$(cat "$W8/kept.py" 2>/dev/null)" = "k = 1" ] && [ ! -e "$F5" ] \
  && ok "join applies work committed in the fork (an edit and a new file)" || { bad "committed work lost rc=$RJ5 a.py='$(cat "$W8/a.py")'"; cat "$T/j5.txt"; }
$WT fork T8 6 --repo "$W8" > /dev/null 2>&1; F6="$M/.claude/worktrees/T8-p6"; [ -d "$F6" ] || setup_failed "fork 6"
printf 'o = 1\n' > "$F6/only6.py"
$WT join T8 6 --repo "$M" --ungraded > "$T/j6.txt" 2>&1; RJ6=$?
[ $RJ6 -ne 0 ] && [ -d "$F6" ] && [ ! -e "$M/only6.py" ] && ok "join from a checkout other than the fork's origin is refused, the fork kept, that checkout untouched" \
  || { bad "join from another checkout rc=$RJ6"; cat "$T/j6.txt"; }
$WT join T8 6 --repo "$W8" --ungraded > /dev/null 2>&1
printf 'x = 8\n' > "$W8/a.py"; $WT fork T8 7 --repo "$W8" > /dev/null 2>&1; F7="$M/.claude/worktrees/T8-p7"; [ -d "$F7" ] || setup_failed "fork 7"
printf 'x = 10\n' > "$F7/a.py"; git -C "$F7" add a.py; printf 'x = 11\n' > "$F7/a.py"
$WT join T8 7 --repo "$W8" --ungraded > "$T/j7.txt" 2>&1; RJ7=$?
[ $RJ7 -ne 0 ] && [ -d "$F7" ] && [ "$(cat "$W8/a.py")" = "x = 8" ] && ok "join with staged content that differs from the working file is refused, the fork kept" \
  || { bad "staged differs rc=$RJ7"; cat "$T/j7.txt"; }
git -C "$F7" reset -q a.py; git -C "$F7" rm -q --cached a.py      # a staged deletion; the working file stays, untracked
$WT join T8 7 --repo "$W8" --ungraded > "$T/j7b.txt" 2>&1; RJ7B=$?
[ $RJ7B -ne 0 ] && [ -d "$F7" ] && [ "$(cat "$W8/a.py")" = "x = 8" ] && grep -q 'a\.py' "$T/j7b.txt" \
  && ok "join with a staged deletion whose path exists again in the fork is refused, the fork kept, the path named" \
  || { bad "staged deletion of a recreated path rc=$RJ7B"; cat "$T/j7b.txt"; }
git -C "$F7" reset -q a.py; git -C "$F7" rm -q --cached a.py; git -C "$F7" -c user.email=t@t -c user.name=t commit -qm "drop a.py"   # a committed deletion; the file stays, untracked
$WT join T8 7 --repo "$W8" --ungraded > "$T/j7c.txt" 2>&1; RJ7C=$?
[ $RJ7C -ne 0 ] && [ -d "$F7" ] && [ "$(cat "$W8/a.py")" = "x = 8" ] && grep -q 'a\.py' "$T/j7c.txt" \
  && ok "join with a committed deletion whose path exists again in the fork is refused, the fork kept, the path named" \
  || { bad "committed deletion of a recreated path rc=$RJ7C"; cat "$T/j7c.txt"; }
git -C "$F7" reset -q HEAD~1; $WT join T8 7 --repo "$W8" --ungraded > /dev/null 2>&1
$WT fork T8 8 --repo "$W8" > /dev/null 2>&1; F8="$M/.claude/worktrees/T8-p8"; [ -d "$F8" ] || setup_failed "fork 8"
printf 'x = 12\n' > "$F8/a.py"; mkdir -p "$F8/build"; printf 'o\n' > "$F8/build/only-here.o"
$WT join T8 8 --repo "$W8" --ungraded > "$T/j8.txt" 2>&1; RJ8=$?
[ $RJ8 -ne 0 ] && [ -d "$F8" ] && [ -f "$F8/build/only-here.o" ] && grep -q "build" "$T/j8.txt" \
  && ok "join with an ignored file only the fork holds (build/only-here.o) is refused, the fork kept, the file named" || { bad "ignored file only in the fork rc=$RJ8"; cat "$T/j8.txt"; }
$WT join T8 8 --repo "$W8" --force --ungraded > "$T/j8f.txt" 2>&1; RJ8F=$?
[ $RJ8F -eq 0 ] && [ ! -e "$F8" ] && grep -q "^dropped (--force):" "$T/j8f.txt" && grep -q "only-here.o" "$T/j8f.txt" \
  && ok "join --force joins anyway and prints 'dropped (--force):' naming the ignored file it dropped" || { bad "join --force rc=$RJ8F"; cat "$T/j8f.txt"; }
$WT fork T8 9 --repo "$W8" > /dev/null 2>&1; F9B="$M/.claude/worktrees/T8-p9"; [ -d "$F9B" ] || setup_failed "fork 9"
printf 'o9 = 1\n' > "$F9B/only9.py"; rm -f "$(git -C "$F9B" rev-parse --path-format=absolute --git-dir)/.wt-fork"
$WT join T8 9 --repo "$W8" --ungraded > "$T/j9.txt" 2>&1; RJ9=$?
[ $RJ9 -ne 0 ] && [ -d "$F9B" ] && [ ! -e "$W8/only9.py" ] \
  && ok "a fork without .wt-fork (made by an older wt.py) is refused and kept, nothing applied" || { bad "fork without .wt-fork rc=$RJ9"; cat "$T/j9.txt"; }
$WT join T8 9 --repo "$W8" --force --ungraded > /dev/null 2>&1
$WT fork T8 10 --repo "$W8" > /dev/null 2>&1; F10B="$M/.claude/worktrees/T8-p10"; [ -d "$F10B" ] || setup_failed "fork 10"
printf 'x = 13\n' > "$F10B/a.py"; mkdir -p "$F10B/build"; printf 'precious\n' > "$F10B/build/out.txt"; git -C "$F10B" add -f build/out.txt
$WT join T8 10 --repo "$W8" --ungraded > "$T/j10.txt" 2>&1; RJ10=$?
[ $RJ10 -ne 0 ] && [ -d "$F10B" ] && [ -f "$F10B/build/out.txt" ] && grep -q 'build/out\.txt' "$T/j10.txt" \
  && ok "join with an ignored file staged in the fork (git add -f) is refused, the fork kept, the file named" || { bad "staged ignored file rc=$RJ10"; cat "$T/j10.txt"; }
git -C "$F10B" reset -q build/out.txt; $WT join T8 10 --repo "$W8" --force --ungraded > /dev/null 2>&1
$WT fork T8 11 --repo "$W8" > /dev/null 2>&1; F11="$M/.claude/worktrees/T8-p11"; [ -d "$F11" ] || setup_failed "fork 11"
printf 'o11 = 1\n' > "$F11/only11.py"; printf 'x = 11\n' > "$F11/a.py"; git -C "$M" worktree lock "$F11"
B11=$(cd "$W8" && git status --porcelain -uall; cat a.py)
$WT join T8 11 --repo "$W8" --ungraded > "$T/j11.txt" 2>&1; RJ11=$?
[ $RJ11 -ne 0 ] && [ -d "$F11" ] && [ "$(cd "$W8" && git status --porcelain -uall; cat a.py)" = "$B11" ] && [ ! -e "$W8/only11.py" ] \
  && grep -qF "git worktree unlock $F11" "$T/j11.txt" \
  && ok "join of a locked fork is refused before it applies anything: the origin is unchanged, the unlock command named" \
  || { bad "locked fork join rc=$RJ11"; cat "$T/j11.txt"; }
git -C "$M" worktree unlock "$F11"; $WT join T8 11 --repo "$W8" --ungraded > "$T/j11b.txt" 2>&1; RJ11B=$?
[ $RJ11B -eq 0 ] && [ ! -e "$F11" ] && [ "$(cat "$W8/a.py")" = "x = 11" ] && [ -f "$W8/only11.py" ] \
  && ok "after git worktree unlock, the retried join applies the work and removes the fork" || { bad "join after unlock rc=$RJ11B"; cat "$T/j11b.txt"; }
$WT done T8 --repo "$M" --force > /dev/null 2>&1
fi

if sel O; then
echo "== done and join do not over-refuse: tracked .claude files, cache folders, unchanged copies, copies of an older wt.py"
# mkr DIR [TRACKED_CLAUDE]: a repo with mod.py, an ignored __pycache__/ and, with the argument, a tracked .claude/settings.json
mkr(){ rm -rf "$1"; mkdir -p "$1"; ( cd "$1" && git init -q
  printf 'x = 1\n' > mod.py; printf '__pycache__/\n' > .gitignore
  if [ -n "${2:-}" ]; then mkdir -p .claude; printf '{}\n' > .claude/settings.json; else printf '.claude/\n' >> .gitignore; fi
  git add -A && git commit -qm init ); }
mkr "$T/r5" tracked; $WT new T5 --repo "$T/r5" --no-fetch > /dev/null 2>&1
$WT done T5 --repo "$T/r5" > "$T/d5.txt" 2>&1; RD5=$?
[ $RD5 -eq 0 ] && [ ! -e "$T/r5/.claude/worktrees/T5" ] \
  && ok "done removes a clean worktree of a repo that tracks .claude/settings.json" || { bad "tracked .claude/settings.json rc=$RD5"; cat "$T/d5.txt"; }
mkr "$T/r6"; $WT new T6 --repo "$T/r6" --no-fetch > /dev/null 2>&1; W6="$T/r6/.claude/worktrees/T6"
$WT fork T6 1 --repo "$W6" > /dev/null 2>&1; F6B="$T/r6/.claude/worktrees/T6-p1"
printf 'x = 2\n' > "$F6B/mod.py"; mkdir -p "$F6B/__pycache__"; printf 'pyc\n' > "$F6B/__pycache__/mod.cpython-39.pyc"
$WT join T6 1 --repo "$W6" --ungraded > "$T/j6b.txt" 2>&1; RJ6B=$?
[ $RJ6B -eq 0 ] && [ "$(cat "$W6/mod.py")" = "x = 2" ] && [ ! -e "$F6B" ] \
  && ok "join ignores an ignored __pycache__ folder of the fork (the folders done treats as disposable)" || { bad "join with __pycache__ rc=$RJ6B"; cat "$T/j6b.txt"; }
mkr "$T/r7"; $WT new T7 --repo "$T/r7" --no-fetch > /dev/null 2>&1; W7="$T/r7/.claude/worktrees/T7"
printf '# Plan\n' > "$W7/PLAN_T7.md"; $WT fork T7 1 --repo "$W7" > /dev/null 2>&1; F7B="$T/r7/.claude/worktrees/T7-p1"
printf 'x = 3\n' > "$F7B/mod.py"; printf '# Plan\n## Passes\n- pass 1 done\n' > "$W7/PLAN_T7.md"
$WT join T7 1 --repo "$W7" --ungraded > "$T/j7b.txt" 2>&1; RJ7B=$?
[ $RJ7B -eq 0 ] && [ "$(cat "$W7/mod.py")" = "x = 3" ] && grep -q "^## Passes" "$W7/PLAN_T7.md" && [ ! -e "$F7B" ] \
  && ok "join: the fork's copy of the plan, unchanged, is not unique to the fork although the ticket's plan was edited since" || { bad "edited ticket plan blocks join rc=$RJ7B"; cat "$T/j7b.txt"; }
mkr "$T/r8"; mkdir -p "$T/r8/.claude"; printf '{}\n' > "$T/r8/.claude/settings.local.json"; $WT new T8b --repo "$T/r8" --no-fetch > /dev/null 2>&1
rm -f "$(git -C "$T/r8/.claude/worktrees/T8b" rev-parse --path-format=absolute --git-dir)/.wt-copies"      # a worktree an older wt.py made
$WT done T8b --repo "$T/r8" > "$T/d8b.txt" 2>&1; RD8B=$?
[ $RD8B -eq 0 ] && [ ! -e "$T/r8/.claude/worktrees/T8b" ] \
  && ok "done on a worktree without .wt-copies: a .claude copy equal to the main checkout's file is disposable" || { bad "worktree without .wt-copies rc=$RD8B"; cat "$T/d8b.txt"; }
echo "== join and done keep a symlink the user made: only the links wt.py made are exempt"
# A fork holds an ignored symlink the user made (*.lnk is excluded) next to the link wt.py made (data). The origin's entry
# is the same only when it is also a link with the same target text.
mkr "$T/r9"; mkdir "$T/r9/data"; printf 'b\n' > "$T/r9/data/blob"; printf '*.lnk\n' >> "$T/r9/.git/info/exclude"
printf 'elsewhere\n' > "$T/elsewhere.txt"; printf 'other\n' > "$T/other.txt"
$WT new T9L --repo "$T/r9" --no-fetch --link data > /dev/null 2>&1; W9L="$T/r9/.claude/worktrees/T9L"
# fork9 N: fork N of T9L holding an edit of mod.py and the user's ignored symlink; setup stops if either is missing
fork9() { $WT fork T9L "$1" --repo "$W9L" > /dev/null 2>&1; F9L="$T/r9/.claude/worktrees/T9L-p$1"
  printf 'x = 5\n' > "$F9L/mod.py"; ln -s "$T/elsewhere.txt" "$F9L/scratch.lnk"
  { [ -L "$F9L/data" ] && [ -L "$F9L/scratch.lnk" ] && git -C "$F9L" status --porcelain --ignored | grep -q '^!! scratch.lnk$'; } \
    || setup_failed "fork $1 with an ignored user symlink"; }
fork9 1
$WT join T9L 1 --repo "$W9L" --ungraded > "$T/j9l1.txt" 2>&1; RJ9L1=$?
[ $RJ9L1 -ne 0 ] && [ -d "$F9L" ] && [ -L "$F9L/scratch.lnk" ] && [ "$(cat "$W9L/mod.py")" = "x = 1" ] && grep -q "scratch.lnk" "$T/j9l1.txt" && ! grep -q "^  data" "$T/j9l1.txt" \
  && ok "join with an ignored symlink only the fork holds (made by the user) is refused, the fork and the link kept, the link named and not wt.py's own data link" \
  || { bad "join with a user symlink only in the fork rc=$RJ9L1"; cat "$T/j9l1.txt"; }
[ -d "$F9L" ] || fork9 1
$WT join T9L 1 --repo "$W9L" --force --ungraded > /dev/null 2>&1; rm -f "$W9L/mod.py"; git -C "$W9L" checkout -q -- mod.py
fork9 2; ln -sf "$T/other.txt" "$W9L/scratch.lnk"
$WT join T9L 2 --repo "$W9L" --ungraded > "$T/j9l2.txt" 2>&1; RJ9L2=$?
[ $RJ9L2 -ne 0 ] && [ -d "$F9L" ] && grep -q "scratch.lnk" "$T/j9l2.txt" \
  && ok "join: an origin entry that is a link with another target does not make the fork's link the same" || { bad "join with a link of another target rc=$RJ9L2"; cat "$T/j9l2.txt"; }
[ -d "$F9L" ] || fork9 2
$WT join T9L 2 --repo "$W9L" --force --ungraded > /dev/null 2>&1; git -C "$W9L" checkout -q -- mod.py
fork9 3; ln -sf "$T/elsewhere.txt" "$W9L/scratch.lnk"
$WT join T9L 3 --repo "$W9L" --ungraded > "$T/j9l3.txt" 2>&1; RJ9L3=$?
[ $RJ9L3 -eq 0 ] && [ ! -e "$F9L" ] && [ "$(cat "$W9L/mod.py")" = "x = 5" ] && [ -L "$W9L/scratch.lnk" ] && [ -f "$T/r9/data/blob" ] \
  && ok "join: the origin holds the same link (same target text): joins, removes the fork, keeps the link and the data folder" || { bad "join with the same link in the origin rc=$RJ9L3"; cat "$T/j9l3.txt"; }
mkdir -p "$T/data9b"; fork9 4; ln -sfn "$T/data9b" "$F9L/data"          # the user re-points wt.py's own data link
$WT join T9L 4 --repo "$W9L" --ungraded > "$T/j9l4.txt" 2>&1; RJ9L4=$?
[ $RJ9L4 -ne 0 ] && [ -d "$F9L" ] && [ "$(readlink "$F9L/data")" = "$T/data9b" ] && grep -q "^  data: " "$T/j9l4.txt" \
  && ok "join: a link wt.py made that now points elsewhere is refused, the fork and the new target kept, the link named" || { bad "join lost a re-pointed wt.py link rc=$RJ9L4"; cat "$T/j9l4.txt"; }
[ -d "$F9L" ] && $WT join T9L 4 --repo "$W9L" --force --ungraded > /dev/null 2>&1
$WT new T9R --repo "$T/r9" --no-fetch --link data > /dev/null 2>&1; W9R="$T/r9/.claude/worktrees/T9R"; ln -sfn "$T/data9b" "$W9R/data"
$WT done T9R --repo "$T/r9" > "$T/d9r.txt" 2>&1; RD9R=$?
[ $RD9R -ne 0 ] && [ "$(readlink "$W9R/data")" = "$T/data9b" ] && grep -q "data: " "$T/d9r.txt" \
  && ok "done: a link wt.py made that now points elsewhere is refused, the link kept and named" || { bad "done lost a re-pointed wt.py link rc=$RD9R"; cat "$T/d9r.txt"; }
$WT done T9R --repo "$T/r9" --force > /dev/null 2>&1
# one worktree holds a user symlink to a directory and one to a file under its ignored .claude/: done's check of ignored
# files names each
mkr "$T/r10"; mkdir "$T/extdir"; printf 'keep\n' > "$T/extdir/f"
$WT new T10D --repo "$T/r10" --no-fetch > /dev/null 2>&1; W10D="$T/r10/.claude/worktrees/T10D"
mkdir -p "$W10D/.claude"; ln -s "$T/extdir" "$W10D/.claude/extdir"; ln -s "$T/extdir/f" "$W10D/.claude/extfile"
{ [ -L "$W10D/.claude/extdir" ] && [ -L "$W10D/.claude/extfile" ] && [ -z "$(git -C "$W10D" status --porcelain)" ]; } || setup_failed "a worktree with symlinks under .claude"
$WT done T10D --repo "$T/r10" > "$T/d10d.txt" 2>&1; RD10D=$?
[ $RD10D -ne 0 ] && [ -L "$W10D/.claude/extdir" ] && grep -q ".claude/extdir" "$T/d10d.txt" && [ -f "$T/extdir/f" ] \
  && ok "done with a user symlink to a directory under an ignored .claude/ is refused without --force, the link kept and named" || { bad "done with a symlink to a directory under .claude rc=$RD10D"; cat "$T/d10d.txt"; }
[ $RD10D -ne 0 ] && [ -L "$W10D/.claude/extfile" ] && grep -q ".claude/extfile" "$T/d10d.txt" \
  && ok "done with a user symlink to a file under an ignored .claude/ is refused without --force, the link kept and named" || { bad "done with a symlink to a file under .claude rc=$RD10D"; cat "$T/d10d.txt"; }
$WT done T10D --repo "$T/r10" --force > /dev/null 2>&1
$WT done T9L --repo "$T/r9" --force > /dev/null 2>&1
echo "== join checks the branch; done and join compare permission bits; file names stay literal (3.0.5)"
mkr "$T/r11"; $WT new T11B --repo "$T/r11" --no-fetch > /dev/null 2>&1; W11B="$T/r11/.claude/worktrees/T11B"
$WT fork T11B 1 --repo "$W11B" > /dev/null 2>&1; F11B="$T/r11/.claude/worktrees/T11B-p1"; [ -d "$F11B" ] || setup_failed "fork for the branch check"
printf 'x = 2\n' > "$F11B/mod.py"; git -C "$W11B" switch -q -c elsewhere
$WT join T11B 1 --repo "$W11B" --ungraded > "$T/j11c.txt" 2>&1; RJ11C=$?
[ $RJ11C -ne 0 ] && [ -d "$F11B" ] && [ "$(cat "$W11B/mod.py")" = "x = 1" ] && [ "$(git -C "$W11B" branch --show-current)" = "elsewhere" ] \
  && grep -q "feature/T11B" "$T/j11c.txt" && grep -q "elsewhere" "$T/j11c.txt" \
  && ok "join after the origin checkout switched branches is refused naming both branches, nothing applied, the fork kept" || { bad "join on another branch rc=$RJ11C"; cat "$T/j11c.txt"; }
git -C "$W11B" switch -q feature/T11B; printf 'n = 1\n' > "$W11B/progress.py"; git -C "$W11B" add progress.py; git -C "$W11B" commit -qm progress
$WT join T11B 1 --repo "$W11B" --ungraded > "$T/j11d.txt" 2>&1; RJ11D=$?
[ $RJ11D -eq 0 ] && [ ! -e "$F11B" ] && [ "$(cat "$W11B/mod.py")" = "x = 2" ] \
  && ok "join after a new commit on the same origin branch still applies and removes the fork" || { bad "join after progress rc=$RJ11D"; cat "$T/j11d.txt"; }
mkr "$T/r12"; mkdir -p "$T/r12/.claude"; printf '{}\n' > "$T/r12/.claude/settings.local.json"; $WT new T12 --repo "$T/r12" --no-fetch > /dev/null 2>&1
W12="$T/r12/.claude/worktrees/T12"; chmod 755 "$W12/.claude/settings.local.json"
$WT done T12 --repo "$T/r12" > "$T/d12.txt" 2>&1; RD12=$?
[ $RD12 -ne 0 ] && [ -f "$W12/.claude/settings.local.json" ] && grep -q "settings.local.json" "$T/d12.txt" \
  && ok "done keeps a copied settings file whose only change is its permission bits, and names it" || { bad "mode-only edit of a copy rc=$RD12"; cat "$T/d12.txt"; }
$WT done T12 --repo "$T/r12" --force > /dev/null 2>&1
mkr "$T/r13"; printf 'out.bin\n' >> "$T/r13/.git/info/exclude"; $WT new T13 --repo "$T/r13" --no-fetch > /dev/null 2>&1; W13="$T/r13/.claude/worktrees/T13"
printf 'o\n' > "$W13/out.bin"; $WT fork T13 1 --repo "$W13" > /dev/null 2>&1; F13="$T/r13/.claude/worktrees/T13-p1"
printf 'o\n' > "$F13/out.bin"; chmod 755 "$F13/out.bin"
$WT join T13 1 --repo "$W13" --ungraded > "$T/j13.txt" 2>&1; RJ13=$?
[ $RJ13 -ne 0 ] && [ -d "$F13" ] && grep -q "out.bin" "$T/j13.txt" \
  && ok "join keeps an ignored file that differs from the origin only by its executable bit, and names it" || { bad "mode-only ignored file rc=$RJ13"; cat "$T/j13.txt"; }
$WT join T13 1 --repo "$W13" --force --ungraded > /dev/null 2>&1; $WT done T13 --repo "$T/r13" --force > /dev/null 2>&1
mkr "$T/r14"; printf '# tracked\n' > "$T/r14/PLAN_q1.md"; mkdir -p "$T/r14/lk[1]" "$T/r14/lk1"; printf 'a\n' > "$T/r14/lk[1]/f"; printf 'b\n' > "$T/r14/lk1/f"
git -C "$T/r14" add PLAN_q1.md && git -C "$T/r14" commit -qm plan
$WT new T14 --repo "$T/r14" --no-fetch --link 'lk[1]' > /dev/null 2>&1; W14="$T/r14/.claude/worktrees/T14"
git -C "$W14" check-ignore -q 'lk[1]' && ! git -C "$W14" check-ignore -q lk1 \
  && ok "the ignore pattern made for a linked name with [ ] matches that name only, not lk1" || bad "ignore pattern for lk[1] crosses into lk1"
printf '# plan\n' > "$W14/PLAN_q[1].md"
$WT done T14 --repo "$T/r14" > "$T/d14.txt" 2>&1; RD14=$?
[ "$(cat "$T/r14/.git/concord/plans/T14/PLAN_q[1].md" 2>/dev/null)" = "# plan" ]; CMP14=$?
[ $RD14 -eq 0 ] && [ $CMP14 -eq 0 ] && [ ! -e "$W14" ] \
  && ok "an untracked PLAN_q[1].md is archived by its exact name although a tracked PLAN_q1.md exists" || { bad "plan q[1] rc=$RD14"; cat "$T/d14.txt"; }
[ -d "$W14" ] && $WT done T14 --repo "$T/r14" --force > /dev/null 2>&1
fi

if sel C; then
echo "== a closed plan is closed for its ticket checkout and its forks, not for a sibling ticket"
$WT new TCA --repo "$M" --no-fetch --base main > /dev/null 2>&1; WCA="$M/.claude/worktrees/TCA"
$WT new TCB --repo "$M" --no-fetch --base main > /dev/null 2>&1; WCB="$M/.claude/worktrees/TCB"
for w in "$WCA" "$WCB"; do plan "$w"; mv "$w/PLAN_T.md" "$w/PLAN_C.md"; done
approve PLAN_C.md "$WCA"; approve PLAN_C.md "$WCB"       # each ticket has its own approval
$DP --report --plan PLAN_C.md --repo "$WCA" > "$T/c1.txt" 2>&1 || setup_failed "--report in TCA" "$T/c1.txt"
$DP --begin 1 --label implementer --plan PLAN_C.md --repo "$WCB" > "$T/c2.txt" 2>&1; RCB=$?; [ $RCB -eq 0 ] && $DP --abort last --repo "$WCB" > /dev/null 2>&1
$DP --begin 1 --label implementer --plan PLAN_C.md --repo "$WCA" > "$T/c3.txt" 2>&1; RCA=$?
$WT fork TCA 1 --repo "$WCA" > /dev/null 2>&1; FCA="$M/.claude/worktrees/TCA-p1"
$DP --begin 1 --label implementer --plan PLAN_C.md --repo "$FCA" > "$T/c4.txt" 2>&1; RCF=$?
[ $RCB -eq 0 ] && [ $RCA -eq 10 ] && [ $RCF -eq 10 ] \
  && ok "after --report in one ticket checkout: its --begin and its fork's exit 10; a sibling ticket checkout's --begin starts" \
  || { bad "report closure scope: sibling rc=$RCB, same checkout rc=$RCA, fork rc=$RCF"; tail -2 "$T/c2.txt"; }
# 3.0.3 and earlier keyed a closure by the plan alone: such an entry still closes that plan, in every checkout
plan "$WCB"; mv "$WCB/PLAN_T.md" "$WCB/PLAN_L.md"; approve PLAN_L.md "$WCB"
python3 - "$M/.git/concord/drift.json" <<'EOF' || setup_failed "legacy closure entry"
import json, sys, time
p = sys.argv[1]; d = json.load(open(p)); d.setdefault("reports", {})["PLAN_L.md"] = time.time(); json.dump(d, open(p, "w"))
EOF
$DP --begin 1 --label implementer --plan PLAN_L.md --repo "$WCB" > "$T/c5.txt" 2>&1; RCL=$?
[ $RCL -eq 10 ] \
  && ok "a closure recorded by 3.0.3 (keyed by the plan alone) still closes the plan: --begin exits 10" \
  || { bad "legacy closure ignored rc=$RCL"; [ $RCL -eq 0 ] && $DP --abort last --repo "$WCB" > /dev/null 2>&1; tail -2 "$T/c5.txt"; }
git -C "$M" worktree remove --force "$FCA" > /dev/null 2>&1
echo "== a wt.py fork runs under its origin's approval and records its origin's ticket"
$WT new TFK --repo "$M" --no-fetch --base main > /dev/null 2>&1; WFK="$M/.claude/worktrees/TFK"
plan "$WFK"; approve PLAN_T.md "$WFK"
$WT fork TFK 1 --repo "$WFK" > /dev/null 2>&1; FFK="$M/.claude/worktrees/TFK-p1"
tid(){ python3 -I -c 'import hashlib,sys; print(hashlib.sha256(("%s::%s" % (open(sys.argv[1]+"/concord-id").read().strip(), sys.argv[2])).encode()).hexdigest()[:16])' "$(gd "$1")" "$2"; }
stt(){ python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1] + "/.git/concord/" + sys.argv[3] + "/state.json")).get("ticket"))' "$M" x "$(bid "$1")"; }
$DP --begin 1 --label implementer --plan PLAN_T.md --repo "$FFK" > "$T/k1.txt" 2>&1; RK1=$?; TK1=$(stt "$T/k1.txt"); [ $RK1 -eq 0 ] && $DP --abort last --repo "$FFK" > /dev/null 2>&1
[ $RK1 -eq 0 ] && [ -f "$(gd "$FFK")/concord-id" ] && cmp -s "$(gd "$FFK")/concord-id" "$(gd "$WFK")/concord-id" && [ "$TK1" = "$(tid "$WFK" PLAN_T.md)" ] \
  && ok "a fork made by wt.py gets its origin's checkout id, runs under the origin's approval and records the origin's ticket" \
  || { bad "fork ticket: rc=$RK1 ticket=$TK1 expected=$(tid "$WFK" PLAN_T.md)"; tail -2 "$T/k1.txt"; }
rm -f "$(gd "$FFK")/concord-id"             # a fork made by an older wt.py has no id file: it follows its .wt-fork origin
$DP --begin 1 --label implementer --plan PLAN_T.md --repo "$FFK" > "$T/k2.txt" 2>&1; RK2=$?; TK2=$(stt "$T/k2.txt"); [ $RK2 -eq 0 ] && $DP --abort last --repo "$FFK" > /dev/null 2>&1
[ $RK2 -eq 0 ] && [ "$TK2" = "$(tid "$WFK" PLAN_T.md)" ] && [ ! -e "$(gd "$FFK")/concord-id" ] \
  && ok "a fork without an id file follows its .wt-fork origin to the origin's ticket and gets no id of its own" \
  || { bad "old-style fork: rc=$RK2 ticket=$TK2 id file written=$([ -e "$(gd "$FFK")/concord-id" ] && echo yes || echo no)"; tail -2 "$T/k2.txt"; }
$WT fork TFK 2 --repo "$FFK" > /dev/null 2>&1; FFK2="$M/.claude/worktrees/TFK-p2"
cmp -s "$(gd "$FFK2")/concord-id" "$(gd "$WFK")/concord-id" && [ ! -e "$(gd "$FFK")/concord-id" ] \
  && ok "a fork of an old-style fork gets the ticket's id from the first origin, and the old-style fork stays without one" \
  || bad "fork of an old-style fork: id $(cat "$(gd "$FFK2")/concord-id" 2>/dev/null), ticket's $(cat "$(gd "$WFK")/concord-id"), old fork id file $([ -e "$(gd "$FFK")/concord-id" ] && echo written || echo absent)"
git -C "$M" worktree remove --force "$FFK2" > /dev/null 2>&1
git -C "$M" worktree remove --force "$FFK" > /dev/null 2>&1; $WT done TFK --repo "$M" --force > /dev/null 2>&1
$WT done TCA --repo "$M" --force > /dev/null 2>&1; $WT done TCB --repo "$M" --force > /dev/null 2>&1
fi

if sel B; then
echo "== wt.py new: base, no .git/config write, nothing left behind, plan files git-excluded"
mkdir "$T/gitbin"
REALGIT="$(command -v git)"; export REALGIT
# A git that fails `worktree add` after creating the branch and the folder, as a sandboxed config write did;
# FAKE_WT_FAIL=2 also leaves a file in the folder. FAKE_RACE=<folder>: right after wt.py's branch-existence check,
# another run cuts the same branch from FAKE_RACE_BASE into <folder>. FAKE_HOLD=<folder> FAKE_HOLD_BRANCH=<branch>: just
# before wt.py's `worktree add`, another run checks out that branch, when it exists, into <folder>.
cat > "$T/gitbin/git" <<'G'
#!/bin/sh
if [ -n "${FAKE_WT_FAIL:-}" ]; then
  case " $* " in *" worktree add "*)
    b=""; prev=""; wtp=""; last=""
    for a in "$@"; do [ "$prev" = "-b" ] && b="$a"; wtp="$last"; last="$a"; prev="$a"; done
    [ -n "$b" ] && "$REALGIT" -C "$2" branch "$b" "$last"
    mkdir -p "$wtp"; [ "$FAKE_WT_FAIL" = 2 ] && echo kept > "$wtp/kept"
    echo "fatal: simulated failure after the branch was made" >&2; exit 128;;
  esac
fi
if [ -n "${FAKE_RACE:-}" ]; then
  case " $* " in *" show-ref --verify --quiet refs/heads/"*)
    "$REALGIT" "$@"; rc=$?; eval "ref=\${$#}"
    "$REALGIT" -C "$2" worktree add -q --no-track -b "${ref#refs/heads/}" "$FAKE_RACE" "$FAKE_RACE_BASE" > /dev/null 2>&1
    exit $rc;;
  esac
fi
if [ -n "${FAKE_HOLD:-}" ]; then
  case " $* " in *" worktree add "*)
    "$REALGIT" -C "$2" show-ref --verify --quiet "refs/heads/$FAKE_HOLD_BRANCH" \
      && "$REALGIT" -C "$2" worktree add -q "$FAKE_HOLD" "$FAKE_HOLD_BRANCH" > /dev/null 2>&1;;
  esac
fi
exec "$REALGIT" "$@"
G
chmod +x "$T/gitbin/git"
MB="$T/main2"; U="$T/up.git"; git init -q --bare "$U"; gitrepo "$MB" "echo x > a"
( cd "$MB" && git remote add harness "$U" && git push -q harness main \
  && git remote set-head harness main && printf 'y\n' >> a && git commit -qam two ) > /dev/null 2>&1
at(){ git -C "$1" rev-parse -q --verify "$2"; }
HS=$(at "$MB" harness/main); LS=$(at "$MB" HEAD); CFG=$(sha "$MB/.git/config")
# wnew TICKET [ARGS...]: wt.py new on MB; W is the worktree's folder
wnew(){ W="$MB/.claude/worktrees/$1"; $WT new "$@" --repo "$MB" --no-fetch > "$T/out.txt" 2>&1; RC=$?; }
wnew T0 --base harness/main; RC0=$RC; wnew T1
[ $RC -eq 0 ] && [ "$(at "$W" HEAD)" = "$HS" ] \
  && ok "no origin/HEAD: cut from the only remote default branch (harness/main), not the local HEAD" || { bad "base rc=$RC"; cat "$T/out.txt"; }
[ $RC0 -eq 0 ] && [ "$(sha "$MB/.git/config")" = "$CFG" ] && ok "new from a remote branch writes nothing to .git/config (no upstream tracking)" \
  || { bad "config written rc=$RC0"; git -C "$MB" config --get-regexp '^branch\.'; }
: > "$W/PLAN_T1.md"
grep -qxF '/PLAN_*.md' "$MB/.git/info/exclude" && [ -z "$(git -C "$W" status --porcelain)" ] \
  && ok "/PLAN_*.md is in info/exclude: a plan file at the worktree root is invisible to git status" || { bad "exclude"; grep -v '^#' "$MB/.git/info/exclude"; }
export FAKE_WT_FAIL=1; PATH="$T/gitbin:$PATH" wnew T2; unset FAKE_WT_FAIL
[ $RC -eq 2 ] && ! at "$MB" refs/heads/feature/T2 && [ ! -e "$W" ] && has "simulated failure after the branch was made" && ! has "Traceback" \
  && ok "a failed add exits 2 with git's own message and removes the branch it made and the empty folder" || { bad "failed add rc=$RC"; git -C "$MB" branch; tail -3 "$T/out.txt"; }
wnew T4 --base HEAD
[ $RC -eq 0 ] && [ "$(at "$W" HEAD)" = "$LS" ] && ok "--base is used as given (HEAD, not the remote default)" || { bad "--base rc=$RC"; cat "$T/out.txt"; }
# Its own repository, whose previous checkout was a detached HEAD, so a renamed branch cannot spill into later checks. -f is
# refused by the same check as -m (git check-ref-format --branch), so -m stands for both.
M4="$T/main4"; gitrepo "$M4" "echo x > a"; git -C "$M4" checkout -q --detach; git -C "$M4" checkout -q main
refs(){ git -C "$M4" for-each-ref refs/heads; git -C "$M4" symbolic-ref HEAD; ls "$M4/.claude/worktrees" 2> /dev/null; }; B4=$(refs); N=0
for v in bad..name $'\xff' -m '@{-1}'; do
  $WT new T13 --repo "$M4" --no-fetch "--branch=$v" > "$T/out.txt" 2>&1; RC=$?
  [ $RC -eq 2 ] && ! has "Traceback" && [ "$(refs)" = "$B4" ] || { N=$((N+1)); echo "    --branch=$v: rc=$RC $(tail -1 "$T/out.txt" | cut -c1-100)"; }
done
[ $N -eq 0 ] && ok "a --branch that is no branch name (bad..name, a byte that is not UTF-8) or that git reads as an option or another commit (-m, @{-1}): exit 2, no branch renamed or made, no folder" \
  || bad "refused --branch ($N of 4)"
# held TICKET: the other run's worktree is on its own branch, cut from harness/main
held(){ [ "$(at "$MB" "refs/heads/feature/$1")" = "$HS" ] && [ "$(git -C "$MB/.claude/worktrees/$1" symbolic-ref --short HEAD 2>/dev/null)" = "feature/$1" ]; }
export FAKE_RACE="$MB/.claude/worktrees/T12" FAKE_RACE_BASE=harness/main; PATH="$T/gitbin:$PATH" wnew T12; unset FAKE_RACE FAKE_RACE_BASE
[ $RC -eq 2 ] && held T12 && ok "a branch another run made after the existence check is left alone (this run exits 2)" \
  || { bad "race rc=$RC"; git -C "$MB" worktree list; tail -2 "$T/out.txt"; }
export FAKE_HOLD="$MB/.claude/worktrees/T15" FAKE_HOLD_BRANCH=feature/T15; PATH="$T/gitbin:$PATH" wnew T15; unset FAKE_HOLD FAKE_HOLD_BRANCH
held T15 && ok "a branch another run checks out before this run's worktree add keeps that run's worktree on it" \
  || { bad "held branch rc=$RC"; git -C "$MB" worktree list; tail -2 "$T/out.txt"; }
export FAKE_WT_FAIL=2; PATH="$T/gitbin:$PATH" wnew T8
[ $RC -ne 0 ] && ! at "$MB" refs/heads/feature/T8 && [ -f "$W/kept" ] \
  && ok "a failed new never deletes a folder with content (the branch it made still goes)" || { bad "non-empty folder rc=$RC"; ls -a "$W"; }
git -C "$MB" branch feature/T3 HEAD; export FAKE_WT_FAIL=1; PATH="$T/gitbin:$PATH" wnew T3; unset FAKE_WT_FAIL
[ $RC -ne 0 ] && [ "$(at "$MB" refs/heads/feature/T3)" = "$LS" ] && [ ! -e "$W" ] \
  && ok "a failed new on an existing branch keeps the branch and removes the empty folder it left" || { bad "existing branch rc=$RC"; ls -a "$W"; }
git -C "$MB" branch feature/T11 HEAD && git -C "$MB" tag feature/T11 harness/main; wnew T11
[ $RC -eq 0 ] && has "$(git -C "$MB" rev-parse --short=7 HEAD)" && [ "$(at "$W" HEAD)" = "$LS" ] \
  && ok "a tag named like the existing branch: the branch is checked out and its sha printed" || { bad "tag shadow rc=$RC"; cat "$T/out.txt"; }
# two remote default branches and no origin/HEAD; then origin/HEAD; then a base in worktrees.conf
MB="$T/main3"; gitrepo "$MB" "echo x > a"; L3=$(at "$MB" HEAD)
( cd "$MB" && for r in harness other; do git remote add $r "$U"; done && git fetch -q harness && git fetch -q other \
  && git remote set-head harness main && git remote set-head other main ) > /dev/null 2>&1
wnew T5; [ $RC -eq 0 ] && [ "$(at "$W" HEAD)" = "$L3" ] && ok "two remote default branches and no origin/HEAD: HEAD" || { bad "ambiguous rc=$RC"; cat "$T/out.txt"; }
( cd "$MB" && git remote add origin "$U" && git fetch -q origin && git remote set-head origin main ) > /dev/null 2>&1
wnew T6; [ $RC -eq 0 ] && [ "$(at "$W" HEAD)" = "$HS" ] && [ "$HS" != "$L3" ] && ok "origin/HEAD present: origin/main wins" || { bad "origin rc=$RC"; cat "$T/out.txt"; }
printf 'main3.base = HEAD\n' >> "$T/concord/worktrees.conf"
wnew T10; [ $RC -eq 0 ] && [ "$(at "$W" HEAD)" = "$L3" ] && ok "a <repo>.base line in worktrees.conf beats origin/HEAD" || { bad "conf base rc=$RC"; cat "$T/out.txt"; }
fi

if sel L; then
echo "== done refuses while a Concord run holds the worktree's run lock, even with --force"
ML="$T/locks"; gitrepo "$ML" 'printf "x = 1\n" > a.py'
$WT new TD --repo "$ML" --no-fetch --base main > /dev/null 2>&1; WD="$ML/.claude/worktrees/TD"; GD=$(gd "$WD")
# a run lock that cannot be read may hold live runs: concord.py refuses beside it, and so does done (checked on the new
# worktree before anything else is in it; done reads the lock before it touches anything)
printf '{"holders": [' > "$GD/concord.lock"
$WT done TD --repo "$ML" --force > "$T/d4.txt" 2>&1; D4=$?
[ $D4 -ne 0 ] && [ -d "$WD" ] && grep -qF "$GD/concord.lock" "$T/d4.txt" \
  && ok "a damaged run lock: done refuses even with --force, names the lock and removes nothing" || { bad "done beside a damaged lock rc=$D4"; cat "$T/d4.txt"; }
rm -f "$GD/concord.lock"
plan "$WD"; approve PLAN_T.md "$WD"
$DP --begin 1 --label implementer --plan PLAN_T.md --repo "$WD" > "$T/b.txt" 2>&1
OB=$(bid "$T/b.txt")
$WT done TD --repo "$ML" > "$T/d1.txt" 2>&1; D1=$?
$WT done TD --repo "$ML" --force > "$T/d2.txt" 2>&1; D2=$?
[ -n "$OB" ] && [ $D1 -ne 0 ] && [ $D2 -ne 0 ] && [ -f "$WD/a.py" ] && [ -f "$WD/PLAN_T.md" ] && grep -qF "$OB" "$T/d1.txt" \
  && ok "an open --begin run: done refuses with and without --force, names the run, removes nothing" \
  || { bad "done under an open run rc=$D1/$D2 run=$OB"; cat "$T/b.txt" "$T/d1.txt" "$T/d2.txt"; }
$DP --abort "$OB" --repo "$WD" > /dev/null 2>&1
$WT done TD --repo "$ML" > "$T/d3.txt" 2>&1 && [ ! -e "$WD" ] && ok "after --abort the same done removes the worktree" \
  || { bad "done after --abort"; cat "$T/d3.txt"; }

echo "== join checks the fork's work once it holds both run locks"
# A process holds the destination's run-lock mutex, as concord.py does while a run starts or ends there. join creates the
# fork's mutex file just before it takes the locks; once that file exists, a file is staged in the fork with content that
# differs from its working file (work join cannot carry), and the mutex is released. A join that checked before it took
# the locks would apply the working file and drop the staged content with the fork.
$WT new TJ --repo "$ML" --no-fetch --base main > /dev/null 2>&1; WJ="$ML/.claude/worktrees/TJ"
$WT fork TJ 1 --repo "$WJ" > /dev/null 2>&1; FJ="$ML/.claude/worktrees/TJ-p1"; [ -d "$FJ" ] || setup_failed "fork"
FG=$(gd "$FJ"); [ ! -e "$FG/concord.lock.mutex" ] || setup_failed "the fork already has a run-lock mutex"
python3 -I -c '
import fcntl, os, sys, time
fd = os.open(sys.argv[1], os.O_CREAT | os.O_RDWR, 0o644); fcntl.flock(fd, fcntl.LOCK_EX)
open(sys.argv[2], "w").close()
while not os.path.exists(sys.argv[3]):
    time.sleep(0.05)' "$(gd "$WJ")/concord.lock.mutex" "$T/held" "$T/let_go" & HP=$!
i=0; until [ -e "$T/held" ] || [ $i -ge 600 ]; do sleep 0.1; i=$((i+1)); done
$WT join TJ 1 --repo "$WJ" --ungraded > "$T/j1.txt" 2>&1 & JP=$!
i=0; until [ -e "$FG/concord.lock.mutex" ] || [ $i -ge 600 ]; do sleep 0.1; i=$((i+1)); done
printf 'x = 10\n' > "$FJ/a.py"; git -C "$FJ" add a.py; printf 'x = 11\n' > "$FJ/a.py"
touch "$T/let_go"; wait $HP; wait $JP; RJ=$?
[ $RJ -ne 0 ] && [ -d "$FJ" ] && [ "$(cat "$WJ/a.py")" = "x = 1" ] && grep -qF "a.py" "$T/j1.txt" \
  && ok "work that appears before join holds the locks is checked: join refuses, names a.py, keeps the fork, applies nothing" \
  || { bad "join checked the fork before it held the locks rc=$RJ a.py=$(cat "$WJ/a.py")"; cat "$T/j1.txt"; }
fi
# every section removes the worktrees it made in the main repository
[ "$(git -C "$M" worktree list --porcelain | grep -c 'worktrees/T')" = 0 ] && ok "worktree list clean" || bad "worktrees left"
finish
