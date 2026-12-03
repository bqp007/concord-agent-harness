#!/bin/bash
# (1) --pr-status credits a review only up to its reviewer's rank (flash = low, reviewer-opus55 = high); wt.py refuses a
# branch name that is not UTF-8 text; the dry run names the repository's notes from a worktree; a provider refusal is
# read only from a failed run's log tail. (2) --verdict PASS does not check the review tier (no exit 9); the report
# lists a high-tier phase that only reviewer-opus55 reviewed. (3) --mutate samples 10 mutants by default; OUTSIDE
# CHECKOUT ignores settings.local.json and other repositories' notes but still reports this repository's.
# No network: fake gh, fake qwen executor and reviewer, a local bare repository as the remote.
# Run: bash ~/.claude/concord/tests/lean_test.sh [SECTION ...]   (default all; exit 0 = every selected check passed)
. "$(dirname "$0")/lib.sh"; sections "1 2 3" "$@"; fixture

if sel 1; then
echo "== 1 --pr-status credits the reviewer, not the declared tier"
. "$SRC/tests/lib_pr.sh"; origin 'printf "x = 1\n" > a.py'

newpr 37 b.py 'b = 1'
C0=$(calls); flash 37 fake/m --tier high; flash 37 fake/m --tier high; st 37
[ "$(calls)" = "$((C0+2))" ] && has "UNREVIEWED" && ! has ": REVIEWED" && ok "1 two flash reviews declared high: UNREVIEWED, a flash review counts at low only" \
  || { bad "1 flash at high: calls $C0 -> $(calls)"; tail -3 "$T/out.txt"; }
opus 37 high concord:reviewer-opus55 "$T/clean.txt"; st 37
has "REVIEWED at" && ! has "UNREVIEWED" && ok "1 a concord:reviewer-opus55 review at high: REVIEWED" || { bad "1 opus55 at high"; tail -3 "$T/out.txt"; }
flash 37 fake/m --tier high; st 37
has "REVIEWED at" && ! has "UNREVIEWED" && ok "1 a newer flash review beside it changes nothing (order-independent)" || { bad "1 order"; tail -3 "$T/out.txt"; }
printf -- '- Risk floor high: d.py\n' > "$T/concord/repo-notes/clone.md"
newpr 43 d.py 'd = 1'
opus 43 high concord:reviewer-opus55 "$T/clean.txt"; st 43
has "UNREVIEWED" && has "d.py needs a review from another model family" \
  && ok "1 high tier: reviewer-opus55 alone leaves the file unreviewed until another model family reads it" \
  || { bad "1 opus55 alone at high"; tail -3 "$T/out.txt"; }
flash 43 fake/m --tier high; st 43
has "REVIEWED at high" && ! has "UNREVIEWED" && has "d.py: high by reviewer-opus55 and " \
  && ok "1 high tier: a flash review of the same head completes it" || { bad "1 opus55 and flash at high"; tail -3 "$T/out.txt"; }
pushpr 37 b.py 'b = 2'
flash 37 fake/m --delta --tier high; st 37
has "UNREVIEWED" && ! has ": REVIEWED" && ok "1 a flash delta on a code fix does not carry the Opus review" || { bad "1 flash delta"; tail -3 "$T/out.txt"; }

echo "== 1 wt.py: a branch name that is not UTF-8"
M="$T/main"; gitrepo "$M" "echo x > x"
$WT new T1 --branch $'\xff' --no-fetch --repo "$M" > "$T/out.txt" 2>&1; RC=$?
[ $RC -ne 0 ] && has "branch name is not UTF-8 text" && ! has "Traceback" && [ ! -e "$M/.claude/worktrees/T1" ] \
  && [ "$(git -C "$M" for-each-ref refs/heads | wc -l | tr -d ' ')" = 1 ] \
  && ok "1 wt.py new --branch \$'\\xff': clean refusal, nothing created" || { bad "1 wt utf-8 rc=$RC"; tail -3 "$T/out.txt"; }

echo "== 1 dry run from a worktree names the repository's notes"
printf -- '- a binding note\n' > "$T/concord/repo-notes/main.md"
git -C "$M" worktree add -q -b feature/wt "$T/elsewhere" || setup_failed "worktree"
printf '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nRisk: low\nFiles: x\nAcceptance:\n- `grep -q y x`\n' > "$T/elsewhere/PLAN_T.md"
approve PLAN_T.md "$T/elsewhere"
$DP 1 --plan PLAN_T.md --via qwen --model fake/m --dry-run --repo "$T/elsewhere" > "$T/out.txt" 2>&1
has "repo notes: yes ($T/concord/repo-notes/main.md)" && ok "1 the dry run's repo notes line names main.md, not the worktree folder" \
  || { bad "1 notes line"; grep "repo notes" "$T/out.txt"; }

echo "== 1 provider refusals come from a failed run's log tail"
R="$T/repo"; gitrepo "$R" 'printf "x = 1\n" > a.py'
printf '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nRisk: low\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n' > "$R/PLAN_T.md"
approve PLAN_T.md "$R"
run(){ FAKE_ACTIONS="$1" $DP 1 --plan PLAN_T.md --via qwen --model fake/m --no-baseline --repo "$R" > "$T/out.txt" 2>&1; }
run "echo 'PROVIDER_REFUSALS = (\"usage limit exceeded\", ...)'; printf 'y = 1\n' > a.py"
! has "PROVIDER LIMIT" && ok "1 a green run that printed refusal text from source: no PROVIDER LIMIT line" \
  || { bad "1 green run"; grep PROVIDER "$T/out.txt"; }
( cd "$R" && git checkout -q -- a.py )
run "echo 'Error: usage limit exceeded'; i=0; while [ \$i -lt 70 ]; do echo line \$i; i=\$((i+1)); done"
! has "PROVIDER LIMIT" && ok "1 a failed run whose refusal text is not in the last 60 lines: no PROVIDER LIMIT line" \
  || { bad "1 early text"; grep PROVIDER "$T/out.txt"; }
fi

if sel 2; then
echo "== 2 --verdict PASS does not check the review tier; the report lists a high-tier phase that only reviewer-opus55 reviewed"
H="$T/high"; gitrepo "$H" 'printf "x = 1\n" > a.py'
printf '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nRisk: high\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n\n## Phase 2 - z\nExecutor: deepseek-flash\nRisk: high\nFiles: z.py\nAcceptance:\n- `grep -q y z.py`\n' > "$H/PLAN_H.md"
approve PLAN_H.md "$H"
hrun(){ FAKE_ACTIONS="$2" $DP "$1" --plan PLAN_H.md --via qwen --model fake/m --no-baseline --repo "$H" > "$T/out.txt" 2>&1
  rid; }
H1=$(hrun 1 "printf 'y = 1\n' > a.py"); [ -n "$H1" ] || setup_failed "a high-tier run" "$T/out.txt"
$DP --verdict last PASS --repo "$H" > "$T/out.txt" 2>&1; RC=$?     # last: H1, the only run so far
[ $RC -eq 0 ] && has "verdict PASS" && ok "2 --verdict PASS on an unreviewed Risk: high run is recorded (no exit 9)" \
  || { bad "2 verdict rc=$RC"; tail -2 "$T/out.txt"; }
H2=$(hrun 2 "printf 'y = 1\n' > z.py") && [ -n "$H2" ] && $DP --verdict "$H2" PASS --repo "$H" > /dev/null 2>&1 \
  || setup_failed "the second high-tier run and its PASS"
answer "$T/hclean.txt"
record "$H1" concord:reviewer-opus55 "$T/hclean.txt" "$H" > /dev/null 2>&1 && record "$H2" concord:reviewer-opus55 "$T/hclean.txt" "$H" > /dev/null 2>&1 \
  && $DP --review "$H2" --via qwen --model fake/m --repo "$H" > /dev/null 2>&1 || setup_failed "reviews of the high-tier runs"
$DP --report --plan PLAN_H.md --repo "$H" > "$T/rep.txt" 2>&1; REP=$(after report: "$T/rep.txt"); [ -f "$REP" ] || REP="$T/none"
grep -qF -- "- phase 1 (run $H1) high tier: no review from another model family" "$REP" && ! grep -qF -- "- phase 2 (run $H2)" "$REP" \
  && ok "2 the report lists the high-tier phase reviewed by reviewer-opus55 alone, not the one a flash review also read" \
  || { bad "2 two-family report line"; grep -e '^- phase' "$REP" 2>/dev/null || tail -3 "$T/rep.txt"; }
fi

if sel 3; then
echo "== 3 --mutate samples 10 by default"
R="$T/repo3"; gitrepo "$R" :
printf '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nRisk: low\nFiles: m.py\nAcceptance:\n- `python3 -c "import m"`\n' > "$R/PLAN_T.md"
approve PLAN_T.md "$R"
FAKE_ACTIONS='i=0; while [ $i -lt 12 ]; do echo "v$i = $i + 1" >> m.py; i=$((i+1)); done' \
  $DP 1 --plan PLAN_T.md --via qwen --model fake/m --repo "$R" > "$T/out.txt" 2>&1
$DP --mutate last --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && grep -qE "^MUTATION [^ ]+: 10 mutants \(sampled from [0-9]+" "$T/out.txt" && ok "3 --mutate without --max samples 10 mutants" \
  || { bad "3 default max rc=$RC"; grep MUTATION "$T/out.txt"; }
echo "== 3 OUTSIDE CHECKOUT watches what could loosen the rules, not other sessions' files"
R="$T/repo4"; gitrepo "$R" 'printf "x = 1\n" > a.py'
printf '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nRisk: low\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n' > "$R/PLAN_T.md"
approve PLAN_T.md "$R"
printf '{}\n' > "$HOME/.claude/settings.local.json"; printf 'n\n' > "$T/concord/repo-notes/other.md"; printf 'n\n' > "$T/concord/repo-notes/repo4.md"
# one run changes all three files: the outside list must name this repository's notes and nothing else
FAKE_ACTIONS="echo y >> a.py; echo 1 >> \"$HOME/.claude/settings.local.json\"; echo 1 >> \"$T/concord/repo-notes/other.md\"; echo 1 >> \"$T/concord/repo-notes/repo4.md\"" \
  $DP 1 --plan PLAN_T.md --via qwen --model fake/m --repo "$R" > "$T/out.txt" 2>&1
OUTL=$(sed -n 's/^OUTSIDE CHECKOUT CHANGED: \(.*\) (.*/\1/p' "$T/out.txt" | head -1)     # its entries (up to the line's closing note)
has "changed in scope: a.py" && case "$OUTL" in *", "*) false;; ""|*"/repo-notes/repo4.md (modified)") true;; *) false;; esac \
  && ok "3 settings.local.json and another repository's notes: not reported" \
  || { bad "3 narrowed watch: outside list '$OUTL'"; grep -e OUTSIDE -e status "$T/out.txt"; }
case "$OUTL" in *"/repo-notes/repo4.md (modified)"*) ok "3 this repository's notes: reported";;
  *) bad "3 own notes"; grep -e OUTSIDE -e status "$T/out.txt";; esac
fi

finish
