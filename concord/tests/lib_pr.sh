#!/bin/bash
# The pull request suites' fixture: a bare origin O, its clone C (which is also R), and a fake `gh` that answers
# `gh pr view N` from $T/prN.json, then from $T/prN.next when a suite made one. PR N's head is refs/pull/N/head of the
# origin. Source it after `fixture`:
#   . "$(dirname "$0")/lib.sh"; fixture; . "$SRC/tests/lib_pr.sh"; origin 'printf "x = 1\n" > a.py'
O="$T/origin.git"; C="$T/clone"; R="$C"; RUNS="$C/.git/concord"
cat > "$T/bin/gh" <<'G'
#!/bin/sh
echo "$*" >> "$T/gh_calls"
[ "$1" = pr ] && [ "$2" = view ] || exit 1
n=$(printf '%s' "$3" | sed -E 's|.*/pull/||; s|.*#||')
[ -f "$T/pr$n.json" ] || { echo "no pull requests found for $3" >&2; exit 1; }
cat "$T/pr$n.json"; [ ! -f "$T/pr$n.next" ] || mv "$T/pr$n.next" "$T/pr$n.json"
G
chmod +x "$T/bin/gh"

# origin CMD: the origin and its clone, with main holding what CMD makes and an ignored .claude/
origin(){ git init -q --bare "$O" && git clone -q "$O" "$C" 2> /dev/null && cd "$C" && printf '.claude/\n' > .gitignore \
  && sh -ec "$1" && git add -A && git commit -qm init && git push -q origin main && cd "$OLDPWD" || setup_failed "origin"; }
hd(){ git -C "$O" rev-parse "refs/pull/$1/head"; }                                            # the head of PR N
# prjson N [BASE [MEMBERS]]: gh's answer for PR N at its pushed head; MEMBERS are more JSON members (', "state": "MERGED"')
prjson(){ printf '{"baseRefName": "%s", "headRefName": "pr%s", "headRefOid": "%s", "title": "t", "body": "b"%s}\n' \
  "${2:-main}" "$1" "$(hd "$1")" "${3:-}" > "$T/pr$1.json"; }
# push N MSG ARGS: in the clone, what ARGS change, committed and pushed as PR N's head. ARGS are one shell command, or
# pairs of a file and its text.
push(){ local n=$1 msg=$2; shift 2
  ( cd "$C" || exit 1
    if [ $# = 1 ]; then sh -ec "$1" || exit 1; else while [ $# -ge 2 ]; do printf '%b\n' "$2" > "$1"; shift 2; done; fi
    git add -A && git commit -qm "$msg" && git push -qf origin "HEAD:refs/pull/$n/head" && git checkout -q main ) || setup_failed "PR $n"
  prjson "$n"; }
newpr(){ git -C "$C" checkout -q --detach main; push "$1" "pr$1" "${@:2}"; }                  # N ARGS: PR N, one commit on main
pushpr(){ git -C "$C" fetch -q origin "refs/pull/$1/head" && git -C "$C" checkout -q FETCH_HEAD; push "$1" fix "${@:2}"; }   # N ARGS: a commit on its head
# flash N MODEL [ARGS]: a review of PR N by the fake model
flash(){ local n=$1 m=$2; shift 2; $DP --review-pr "$n" --via qwen --model "$m" "$@" --repo "$C" > "$T/out.txt" 2>&1; }
# opus N TIER NAME ANSWER [ARGS]: a packet of PR N at TIER (PK), answered with the file ANSWER and recorded as NAME
opus(){ local n=$1 t=$2 name=$3 ans=$4; shift 4
  $DP --review-pr "$n" --packet --tier "$t" "$@" --repo "$C" > "$T/out.txt" 2>&1; PK=$(pkt)
  [ -n "$PK" ] || { echo "    (no packet for PR $n: $(tail -1 "$T/out.txt"))"; return 1; }
  cp "$ans" "$T/ans.txt"; sign "$T/ans.txt" "$PK"
  $DP --review-record "$(basename "$(dirname "$PK")")" --reviewer "$name" --file "$T/ans.txt" --repo "$C" > "$T/rec.txt" 2>&1; }
prid(){ after "PR REVIEW"; }                                                                  # the PR review the output names
st(){ $DP --pr-status "$1" --repo "$C" > "$T/out.txt" 2>&1; RC=$?; }                          # the gate's answer for PR N
# runpr N RISK FILES ACTIONS [BRANCH]: a Concord run of FILES at Risk RISK by the fake executor, on a new branch off main
# (default prN), committed and pushed as PR N's head; RUNID is the run. Set for one call: PRE, a shell command, changes the
# branch in a commit before the run; ACC is the acceptance command (default true); VERDICT=PASS|FAIL records that verdict
# (FORCE=1: with --force); MID runs (eval) before the commit.
runpr(){ local n=$1 risk=$2 files=$3 actions=$4 br=${5:-pr$1}
  mkdir -p "$C/.claude"; printf '# Plan\n## Phase 1 - run %s\nExecutor: deepseek-flash\nRisk: %s\nPurpose: PLAN-MARK-%s\nFiles: %s\nAcceptance:\n- `%s`\n' \
    "$n" "$risk" "$n" "$files" "${ACC:-true}" > "$C/.claude/PLAN_$n.md"
  ( cd "$C" && git checkout -q main && git checkout -qb "$br" \
    && { [ -z "${PRE:-}" ] || { sh -ec "$PRE" && git add -A && git commit -qm "before run $n"; }; } ) || setup_failed "branch $br"
  approve ".claude/PLAN_$n.md" "$C"
  FAKE_ACTIONS="$actions" $DP 1 --plan ".claude/PLAN_$n.md" --via qwen --model fake/m --no-baseline --repo "$C" > "$T/out.txt" 2>&1
  RUNID=$(rid); [ -n "$RUNID" ] || setup_failed "run for PR $n" "$T/out.txt"
  [ -z "${VERDICT:-}" ] || $DP --verdict "$RUNID" "$VERDICT" $([ "$VERDICT" = PASS ] || echo --cause EXECUTOR) ${FORCE:+--force --note forced} \
    --repo "$C" > "$T/v.txt" 2>&1 || setup_failed "$VERDICT of the run for PR $n" "$T/v.txt"
  [ -z "${MID:-}" ] || eval "$MID" || setup_failed "MID of the run for PR $n"
  ( cd "$C" && git add -A && git commit -qm "run $n" && git push -qf origin "HEAD:refs/pull/$n/head" && git checkout -q main && git branch -qD "$br" ) \
    || setup_failed "commit of the run for PR $n"
  prjson "$n"; }
