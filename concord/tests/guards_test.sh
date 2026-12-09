#!/bin/bash
# concord.py guards: the plan-verifier gate (the verifier's read, the hash its approval binds to, who may lift it), an
# open --begin run holding its files, the plugin agent names (concord:<name>) in the packet hint, --review-record
# --reviewer and --begin --label, the attempt cap and the report's wait for the plan's runs. No network: fake qwen executor.
#   I  a run id names a run folder and nothing else; a plan is a readable UTF-8 file; one command per call
#   E  who may edit the plan while a run is open
#   F  Follow-through:, and a change of permission bits alone
#   V  the plan-verifier's read, and the text its approval binds to
#   R  a plan read approves one plan; approved revisions bind a run
#   H  an open --begin run holds its files
#   X  an aborted run cannot be ended
#   N  agent names: the packet hint, --review-record --reviewer and --begin --label with concord:<name>
#   D  the plan-verifier's verdict, the attempt cap, reading commands in a repository without Concord records
#   P  --report waits for the plan's runs
#   U  --report: a run whose state.json cannot be read is an open run
#   C  --verdict measures the run's own checkout
#   T  Interfaces: a Python signature the plan names binds the code
# Each section builds its own repositories (H, X and N share the plan of the main repository), so any set of sections
# runs alone; run_all.sh starts the suite in parts this way.
# Run: bash ~/.claude/concord/tests/guards_test.sh [I|E|F|V|R|H|X|N|D|P|U|C|T]...   (no letter = every section; exit 0 =
# every selected check passed).
. "$(dirname "$0")/lib.sh"; sections "I E F V R H X N D P U C T" "$@"; fixture
# run PHASE PLAN [args]: one fake executor run that appends to a.py; output in out.txt
run(){ local ph=$1 pl=$2; shift 2
  FAKE_ACTIONS="echo '# r' >> a.py" $DP "$ph" --plan "$pl" --via qwen --model fake/m --no-baseline --repo "$R" "$@" > "$T/out.txt" 2>&1; }
# tid8 CHECKOUT PLAN: the first 8 characters of the plan's ticket id in that checkout
tid8(){ python3 -I -c 'import hashlib,sys; print(hashlib.sha256(("%s::%s" % (open(sys.argv[1]).read().strip(), sys.argv[2])).encode()).hexdigest()[:8])' "$(git -C "$1" rev-parse --path-format=absolute --git-dir)/concord-id" "$2"; }
phase(){ printf '## Phase %s - p%s\nExecutor: deepseek-flash\n%bFiles: %s\nAcceptance:\n- `%s`\n' "$1" "$1" "$2" "${4:-a.py}" "$3"; }
mkdir -p "$R" && ( cd "$R" && git init -q
  printf 'x = 1\n' > a.py; printf '.claude/\n' > .gitignore; git add -A && git commit -qm init
  { echo '# Plan'; phase 1 '' 'grep -q 2 a.py'; phase 2 '' 'grep -q 2 a.py'; phase 3 'Risk: medium\n' 'grep -q 2 a.py'
    phase 5 'Risk: low\n' 'grep -q 2 a.py'; } > PLAN_G.md ) || setup_failed "the repository"
approve PLAN_G.md "$R"

# vtext FILE TEXT: write PLAN_V.md to FILE: a Tier: plan, an Open questions section, TEXT, then phase 1
vtext(){ { printf '# Plan\nTier: M\nSize: ~4 lines\nETA: 10 min\n\n## Open questions\n- Q1 none\n%b\n' "${2:-}"; phase 1 '' 'grep -q 2 a.py'; } > "$1"; }
# mkv NAME TEXT: repo $T/NAME (V) holding PLAN_V.md (vtext)
# The repo is a copy of one template repository (a.py and b.py committed on main, built at the first call; no Concord
# state, so each copy gets its own checkout id); NAME must be new.
mkv(){ V="$T/$1"; [ ! -e "$V" ] || setup_failed "$1 exists"
  [ -d "$T/vtpl" ] || { mkdir -p "$T/vtpl" && ( cd "$T/vtpl" && git init -q
    printf 'x = 1\n' > a.py; printf 'y = 1\n' > b.py; git add -A && git commit -qm init ); } || setup_failed "template repository"
  cp -R "$T/vtpl" "$V" && vtext "$V/PLAN_V.md" "${2:-}" || setup_failed "$1"; }
P2='\n### Phase 2 - second\nExecutor: deepseek-flash\nFiles: b.py\nAcceptance:\n- `grep -q 2 b.py`\n'
vrun(){ FAKE_ACTIONS=true $DP "${1:-1}" --plan PLAN_V.md --via qwen --model fake/m --no-baseline --repo "$V" > "$T/out.txt" 2>&1; }
vbegin(){ local ph=$1; shift; $DP --begin "$ph" --label implementer --plan PLAN_V.md "$@" --repo "$V" > "$T/out.txt" 2>&1; }
vabort(){ $DP --abort last --repo "$V" > /dev/null 2>&1; }
vverdict(){ printf 'VERDICT: APPROVE\nPLAN-HASH: %s\n' "$1" > "$T/v.txt"; $DP --plan-verdict "$T/v.txt" --plan PLAN_V.md --repo "$V" > "$T/out.txt" 2>&1; }

if sel I; then
echo "== a run id names a run folder and nothing else; a plan is a readable UTF-8 file; one command per call"
# refused WORDS ARGS: concord.py on $R must exit 2 with WORDS and no traceback; N counts the calls that did not. Exit 2 alone
# says little here: a command that took the folder for a run mostly exits 2 for another reason.
refused(){ local w=$1; shift; $DP "$@" --repo "$R" > "$T/out.txt" 2>&1; RC=$?
  [ $RC -eq 2 ] && has "$w" && ! has "Traceback" || { N=$((N+1)); echo "    ${*:1:2}: rc=$RC $(tail -1 "$T/out.txt" | cut -c1-100)"; }; }
LONG=$(printf 'a%.0s' $(seq 300)); mkdir -p "$T/outside" "$RUNS/ledger"
# the outside folder holds what a run folder holds, so a command that took it for a run would go on (and write to it)
printf '{"phase": "1", "repo": "x"}\n' > "$T/outside/meta.json"; printf '{}\n' > "$T/outside/state.json"; printf 'r\n' > "$T/outside/report.md"
osha(){ ( cd "$T/outside" && find . -type f | LC_ALL=C sort | xargs shasum -a 256 ); }; O0=$(osha)
# Ledger and LEDGER: on a case-insensitive filesystem (the macOS default) both name the review ledger's folder
N=0; for v in "$LONG" .. . a/b "$T/outside"; do refused "no such run" --show "$v"; done
for v in ledger Ledger LEDGER; do refused "not a run" --show "$v"; done
[ $N -eq 0 ] && ok "--show refuses an over-long id, '..', '.', 'a/b', an outside folder and the ledger's folder in any case (exit 2, no traceback)" \
  || bad "--show took $N ids that name no run"
N=0; for f in --restore --mutate --end --abort; do refused "no such run" $f "$T/outside"; done
for v in "$T/outside" ""; do refused "no such run" --verdict "$v" PASS; done; refused "no such run" --review "$T/outside" --packet
refused "no such run" --review-record "$T/outside" --reviewer x --file "$T/clean.txt"
[ $N -eq 0 ] && [ "$(osha)" = "$O0" ] && ok "every other run-id flag refuses an outside folder too, --verdict an empty id (exit 2), and nothing is written to the folder" \
  || { bad "run-id flags: $N took the outside folder"; ls -la "$T/outside"; }
N=0; refused "not allowed with" --end last --verdict last PASS
[ $N -eq 0 ] && ok "two commands in one call are refused (exit 2)" || bad "--end and --verdict in one call"
printf '# P\n## Phase 1 - x\nExecutor: qwen\nFiles: a.py\n\377\376\n' > "$R/PLAN_bad.md"; printf '# P\n' > "$R/PLAN_locked.md"; chmod 000 "$R/PLAN_locked.md"
N=0; for v in "$LONG" PLAN_bad.md PLAN_locked.md; do refused "$v" --lint 1 --plan "$v"; done
refused PLAN_bad.md --begin 1 --plan PLAN_bad.md; refused PLAN_bad.md 1 --plan PLAN_bad.md --via qwen --model fake/m --dry-run
[ $N -eq 0 ] && ok "--lint refuses an over-long plan name, a plan that is not UTF-8 and an unreadable one; --begin and a run refuse such a plan too (exit 2, no traceback)" \
  || bad "plans that cannot be read: $N taken"
rm -f "$R/PLAN_bad.md" "$R/PLAN_locked.md"
fi

if sel E; then
echo "== who may edit the plan while a run is open"
mkv ea; approve PLAN_V.md "$V"
edit_plan(){ perl -pi -e "s/^Files: a.py.*/Files: a.py, $1.py/" "$V/PLAN_V.md"; }
$DP --begin 1 --label me --plan PLAN_V.md --no-baseline --repo "$V" > "$T/out.txt" 2>&1; B=$(bid); edit_plan one
$DP --end "$B" --repo "$V" > "$T/out.txt" 2>&1; RC=$?
[ -n "$B" ] && [ $RC -eq 0 ] && ! has "REJECTED" && [ "$(mj "$V/.git/concord/$B/meta.json" 'm.get("plan_modified")')" = True ] \
  && ok "a planner may edit its plan inside its own run: not rejected, and meta.json records plan_modified" || { bad "planner plan edit rc=$RC"; head -4 "$T/out.txt"; }
approve PLAN_V.md "$V"; vbegin 1 --no-baseline; RC=$?; B=$(bid); edit_plan two
[ $RC -eq 0 ] && $DP --end "$B" --repo "$V" > "$T/out.txt" 2>&1
[ $RC -eq 0 ] && line "REJECTED" "PLAN_V.md" && ok "the next --begin opens once the edited plan is approved; an implementer's session run that edits the plan is rejected, the plan named" \
  || { bad "implementer plan edit: --begin rc=$RC"; head -4 "$T/out.txt"; }
# after an executor's edit, with the edited text approved, so only the edit itself can refuse the next --begin
replan(){ approve PLAN_V.md "$V"; $DP --begin 1 --label planner --plan PLAN_V.md --repo "$V" > "$T/out.txt" 2>&1; RC=$?; [ $RC -ne 0 ] && has "$1"; }
replan "$B"; R1=$?; mkv eb; approve PLAN_V.md "$V"
FAKE_ACTIONS="perl -pi -e 's/Q1 none/Q1 mine/' PLAN_V.md" $DP 1 --plan PLAN_V.md --via qwen --model fake/m --no-baseline --repo "$V" > "$T/out.txt" 2>&1
replan "$(rid)" && [ $R1 -eq 0 ] \
  && ok "after an executor's plan edit (a session run's or a harness run's) --begin is refused, the run named" || { bad "--begin after an executor's plan edit: $R1, rc=$RC"; tail -2 "$T/out.txt"; }
fi

if sel F; then
echo "== Follow-through: the side-effect files a phase may change; a test the Test plan names still grades the run; permission bits"
FT="$T/fta"; mkdir -p "$FT/tests" && ( cd "$FT" && git init -q; printf 'x = 1\n' > a.py; printf 'k = 1\n' > b.py; printf 'grep -q y a.py\n' > tests/t.sh; git add -A && git commit -qm init
  printf '# Plan\n## Test plan\n| Behavior | Existing tests | Action | Home |\n|---|---|---|---|\n| a holds y | none | add | tests/t.sh |\n\n## Phase 1 - change a\nExecutor: deepseek-flash\nRisk: low\nFiles: a.py\nFollow-through: docs/**, tests/**\nAcceptance:\n- `sh tests/t.sh`\n' > PLAN_F.md ) || setup_failed "the repository"
approve PLAN_F.md "$FT"
frun(){ FAKE_ACTIONS="$1" $DP 1 --plan PLAN_F.md --via qwen --model fake/m --no-baseline --repo "$FT" > "$T/out.txt" 2>&1; }
frun "echo y >> a.py; mkdir -p docs; echo new > docs/a.md"
! has "REJECTED" && line "changed in scope:" "docs/a.md" && line "follow-through:" "docs/a.md" \
  && ok "an edit inside Follow-through: is in scope, graded and listed as follow-through" || { bad "follow-through edit"; grep -E '^(REJECTED|changed|follow|OUT)' "$T/out.txt"; }
frun "echo y >> a.py; echo true > tests/t.sh"
line "REJECTED" "tests/t.sh" && line "OUT OF SCOPE (source):" "tests/t.sh" \
  && ok "a Test plan file that Follow-through: covers stays a grading file: the executor's edit of it is out of scope" || { bad "a graded test is writable"; grep -E '^(REJECTED|changed|OUT)' "$T/out.txt"; }
git -C "$FT" checkout -q -- a.py tests/t.sh
$DP --begin 1 --label me --plan PLAN_F.md --repo "$FT" > "$T/out.txt" 2>&1; B=$(bid)
{ [ -n "$B" ] && chmod 600 "$FT/b.py" "$FT/a.py" && [ -z "$(git -C "$FT" status --porcelain -uno)" ]; } || setup_failed "--begin, then chmod 600 on clean a.py and b.py" "$T/out.txt"
$DP --end "$B" --repo "$FT" > "$T/out.txt" 2>&1
line "OUT OF SCOPE (source):" "b.py" && line "changed in scope:" "a.py" \
  && ok "chmod 600 on clean tracked files: b.py (outside Files:) is reported out of scope, a.py (in Files:) as changed in scope" || { bad "permission-only change"; grep -E '^(changed|OUT)' "$T/out.txt"; }
fi

if sel V; then
echo "== the plan-verifier's read, and the text its approval binds to"
mkv v1; $DP --lint 1 --plan PLAN_V.md --repo "$V" > "$T/out.txt" 2>&1
PRD=$(sed -n 's/^PLAN-READ: //p' "$T/out.txt" | head -1)
[ -n "$PRD" ] && [ -f "$PRD" ] && [ "$(basename "$PRD")" = "$(vhash "$V/PLAN_V.md").md" ] && [ "$(dirname "$(dirname "$PRD")")" = "$V/.git/concord" ] \
  && ok "--lint writes the plan read <runs root>/plan-reads/<hash>.md and prints PLAN-READ: <path>" || bad "--lint printed no usable PLAN-READ line: ${PRD:-none}"
mkv v2; vverdict 0123456789abcdef; RC=$?; vrun; RC2=$?
[ $RC -ne 0 ] && [ $RC2 -eq 11 ] && ok "an APPROVE quoting a hash with no plan read is refused and opens nothing (a run exits 11)" || bad "unread hash: verdict rc=$RC, then run rc=$RC2"
mkv v3; $DP --lint 1 --plan PLAN_V.md --repo "$V" > "$T/out.txt" 2>&1; PRD=$(sed -n 's/^PLAN-READ: //p' "$T/out.txt" | head -1)
if [ -f "$PRD" ]; then printf '\nsneaked in after the read\n' >> "$PRD"; vverdict "$(basename "$PRD" .md)"; RC=$?; vrun; RC2=$?
  [ $RC -ne 0 ] && [ $RC2 -eq 11 ] && ok "a plan read whose content no longer hashes to its name is refused and opens nothing" || bad "altered read: verdict rc=$RC, then run rc=$RC2"
else bad "altered read: --lint wrote no plan read to alter"; fi
mkv v3s; approve PLAN_V.md "$V"; HV=$(vhash "$V/PLAN_V.md")
printf '\nsneaked in after the APPROVE\n' >> "$V/.git/concord/plan-reads/$HV.md"; vbegin 1; RC=$?; [ $RC -eq 0 ] && vabort; vrun; RC2=$?
[ $RC -eq 11 ] && [ $RC2 -eq 11 ] && grep -qF "$HV" "$T/out.txt" \
  && ok "a plan read altered after the APPROVE opens nothing: --begin and an executor run exit 11, naming the read" \
  || { bad "plan read altered after the APPROVE: --begin rc=$RC, run rc=$RC2"; tail -2 "$T/out.txt"; }
mkv v3b '\n## Handoff\n```\nnotes\n## Passes\nprose of passes\n```\n'
$DP --lint 1 --plan PLAN_V.md --repo "$V" > "$T/out.txt" 2>&1; PRD=$(sed -n 's/^PLAN-READ: //p' "$T/out.txt" | head -1)
if [ -f "$PRD" ]; then vverdict "$(basename "$PRD" .md)"; RC=$?
  [ $RC -eq 0 ] && ok "an untouched plan read is accepted when a fence opened under ## Handoff spans ## Passes" || bad "untouched read refused (fence under Handoff spanning Passes): rc=$RC: $(tail -1 "$T/out.txt")"
else bad "fence spanning Passes: --lint wrote no plan read"; fi
mkv v4; $DP --lint 1 --plan PLAN_V.md --repo "$V" > /dev/null 2>&1; H1=$(vhash "$V/PLAN_V.md")
perl -pi -e 's/grep -q 2 a.py/grep -q 3 a.py/' "$V/PLAN_V.md"; vverdict "$H1"; vbegin 1; RC=$?
[ $RC -eq 11 ] && ok "a plan edited after the verifier's read: the approval of the read text opens nothing for the new text (--begin exits 11)" \
  || { bad "edit after the read: --begin rc=$RC"; [ $RC -eq 0 ] && vabort; }
mkv v5 "\n## Handoff\nnotes for the executor\n$P2"
approve PLAN_V.md "$V"; vbegin 2 --no-baseline; RC=$?; [ $RC -eq 0 ] && vabort
perl -pi -e 's/grep -q 2 b.py/grep -q 7 b.py/' "$V/PLAN_V.md"; vbegin 2; RC2=$?; [ $RC2 -eq 0 ] && vabort
[ $RC -eq 0 ] && [ $RC2 -eq 11 ] && ok "a ### phase under ## Handoff is part of the approved text (edited: --begin exits 11)" || bad "phase under Handoff: rc=$RC then $RC2"
vrun 2; RC3=$?
[ $RC -eq 0 ] && [ $RC3 -eq 11 ] && ok "editing a phase's acceptance after the APPROVE is refused for an executor run too (exit 11)" || bad "acceptance edit after APPROVE, executor run: rc=$RC then $RC3"
mkv v7; { printf '# Plan\nSize: ~4 lines\n\n'; phase 1 '' 'grep -q 2 a.py'; } > "$V/PLAN_V.md"
vbegin 1; RC=$?; [ $RC -eq 0 ] && vabort
approve PLAN_V.md "$V"; vbegin 1 --no-baseline; RC2=$?; [ $RC2 -eq 0 ] && vabort
[ $RC -eq 11 ] && [ $RC2 -eq 0 ] && ok "a plan with no Tier: line needs an APPROVE (exit 11, then 0 once approved)" || bad "plan without Tier:: rc=$RC then $RC2"
mkv v8; approve PLAN_V.md "$V"; printf '\nedited after the APPROVE\n' >> "$V/PLAN_V.md"
vbegin 1 --user-approved "go on after the edit"; RC=$?; [ $RC -eq 0 ] && vabort
[ $RC -eq 11 ] && ok "no owner words open the verifier gate: --begin --user-approved on a plan edited after its APPROVE exits 11" || bad "--user-approved on an edited plan: rc=$RC"
mkv v9 '\n## Settled\n- q: answer-1\n\n## Test plan\n| Behavior | Action | Home |\n|---|---|---|\n| a | ADD | t1.sh |\n'
perl -pi -e 's/^(- `grep -q 2 a\.py`)$/$1\n- `true`/' "$V/PLAN_V.md"; approve PLAN_V.md "$V"; HV=$(vhash "$V/PLAN_V.md"); cp "$V/PLAN_V.md" "$T/v9.md"; RCS=""
# The fourth edit only ends the Acceptance list early (a blank line), so the run would grade one command fewer.
for edit in 's/^Files: a\.py$/Files: a.py, b.py/' 's/answer-1/answer-2/' 's/t1\.sh/t2.sh/' 's/^(- `grep -q 2 a\.py`)$/$1\n/'; do
  perl -pi -e "$edit" "$V/PLAN_V.md"; vbegin 1 --no-baseline; RC=$?; [ $RC -eq 0 ] && vabort; RCS="$RCS $RC"; cp "$T/v9.md" "$V/PLAN_V.md"
done
perl -pi -e 's/^Files: a\.py$/Files: a.py, b.py/' "$V/PLAN_V.md" "$V/.git/concord/plan-reads/$HV.md"; vbegin 1 --no-baseline; RC=$?; [ $RC -eq 0 ] && vabort
[ "$RCS $RC" = " 11 11 11 11 11" ] && ok "after the APPROVE, an edit of a Files: line, an owner's answer in ## Settled, a Test plan row or the end of an Acceptance list needs a new one, also when the plan read is edited alike (--begin exits 11)" \
  || bad "edits inside the approval key: --begin rc$RCS $RC"
fi

if sel R; then
echo "== a plan read approves one plan; approved revisions bind a run (3.1.0)"
# A verdict quoting another plan's read is refused: the approval must be of this plan's own text.
mkv va; ( cd "$V" && sed 's/ - p1/ - other/' PLAN_V.md > PLAN_W.md )
$DP --lint 1 --plan PLAN_V.md --repo "$V" > /dev/null 2>&1; $DP --lint 1 --plan PLAN_W.md --repo "$V" > /dev/null 2>&1
HV=$(vhash "$V/PLAN_V.md"); HW=$(vhash "$V/PLAN_W.md")
vverdict "$HW"; RC=$?; has "$HW" && has "$HV" && BOTH=1 || BOTH=0; vrun; RC2=$?
[ $RC -ne 0 ] && [ $BOTH -eq 1 ] && [ $RC2 -eq 11 ] && ok "a verdict quoting another plan's read is refused, naming both hashes, and opens nothing (a run exits 11)" \
  || bad "other plan's read: verdict rc=$RC (both hashes named: $BOTH), then run rc=$RC2"
# Edits outside the approval keep running, and the template's own Handoff heading is outside it. (No --begin before the
# edits: one that opens after them shows both the APPROVE and that the edits kept it.)
HO=$(grep -m1 '^## Handoff' "$T/concord/PLAN_TEMPLATE.md")
mkv vd "\n$HO\nnotes marker-h\n\n## Passes\nPhase 1 p 1 min\n"
approve PLAN_V.md "$V"
perl -pi -e 's/marker-h/changed words/; s/Phase 1 p 1 min/Phase 1 p 9 min/; s/Q1 none/Q1 settled/' "$V/PLAN_V.md"; vbegin 1 --no-baseline; RC=$?; [ $RC -eq 0 ] && vabort
[ $RC -eq 0 ] && ok "after the APPROVE, edits of the template's Handoff prose, of Passes and of Open questions still open --begin" \
  || bad "edits outside the approval: --begin rc=$RC (template heading: $HO)"
# A run records the revision it ran under; its snapshot is that revision's text, not the plan on disk.
mkv vb "\n## Passes\nPhase 1 p 1 min\n"; approve PLAN_V.md "$V"; HV=$(vhash "$V/PLAN_V.md")
perl -pi -e 's/Phase 1 p 1 min/Phase 1 p 1 min marker-passes-after/' "$V/PLAN_V.md"; vrun; RC=$?; RID=$(rid); RD="$V/.git/concord/$RID"
python3 -I -c '
import json, sys
rd, h, t = sys.argv[1:4]
for name in ("state", "meta"):
    d = json.load(open(f"{rd}/{name}.json"))
    assert d.get("revision") == 1 and d.get("revision_hash") == h and str(d.get("ticket")).startswith(t), (name, d.get("ticket"), d.get("revision"), d.get("revision_hash"))' \
  "$RD" "$HV" "$(tid8 "$V" PLAN_V.md)" && cmp -s "$RD/plan.snapshot.md" "$V/.git/concord/plan-reads/$HV.md" && ! grep -q marker-passes-after "$RD/plan.snapshot.md" \
  && ok "a run's state and meta carry the ticket, revision number and revision hash; plan.snapshot.md is the revision text" \
  || bad "run record of the revision: rc=$RC"
# A plan put back to an earlier approved text runs under that revision, not the newest.
mkv vf; approve PLAN_V.md "$V"
perl -pi -e 's/^Files: a.py$/Files: a.py, b.py/' "$V/PLAN_V.md"; approve PLAN_V.md "$V"
perl -pi -e 's/^Files: a.py, b.py$/Files: a.py/' "$V/PLAN_V.md"; vbegin 1 --no-baseline; RC=$?; B=$(bid); [ $RC -eq 0 ] && vabort
[ $RC -eq 0 ] && [ "$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get("revision"))' "$V/.git/concord/$B/state.json")" = 1 ] \
  && ok "a plan put back to an earlier approved revision opens --begin under that revision" || { bad "reverted plan: --begin rc=$RC"; tail -2 "$T/out.txt"; }
# An edit outside the ticket record, the Test plan and the phases' requirements keeps the APPROVE, and the report lists it.
# Each reader meets an edit of its own: --begin the first, --phases the second, --report the third.
mkv vn; approve PLAN_V.md "$V"; perl -pi -e 's/^Files: a\.py$/Notes:\n- a.py:1-1 - marker-a\nFiles: a.py/' "$V/PLAN_V.md"
vbegin 1 --no-baseline; RC=$?; [ $RC -eq 0 ] && vabort
perl -pi -e 's/marker-a/marker-b/' "$V/PLAN_V.md"; $DP --phases --plan PLAN_V.md --repo "$V" > "$T/out.txt" 2>&1; RC2=$?
perl -pi -e 's/marker-b/marker-c/' "$V/PLAN_V.md"; $DP --report --plan PLAN_V.md --repo "$V" > "$T/out.txt" 2>&1; REP=$(sed -n 's/^report: //p' "$T/out.txt")
[ $RC -eq 0 ] && [ $RC2 -eq 0 ] && [ -f "$REP" ] && grep -qxF '    +- a.py:1-1 - marker-c' "$REP" \
  && ok "edits of a phase's Notes: after the APPROVE keep it: --begin opens, --phases exits 0, the report lists the edit as a diff" \
  || { bad "Notes: edits after the APPROVE: --begin rc=$RC, --phases rc=$RC2"; tail -2 "$T/out.txt"; }
fi

if sel H; then
echo "== an open --begin run holds its files"
$DP --begin 1 --label implementer --plan PLAN_G.md --no-baseline --repo "$R" > "$T/out.txt" 2>&1; RC=$?; B1=$(bid)
[ $RC -eq 0 ] && [ -n "$B1" ] || setup_failed "--begin" "$T/out.txt"
C0=$(calls); run 1 PLAN_G.md; RC=$?
[ $RC -eq 2 ] && [ "$(calls)" = "$C0" ] && has "$B1" && ok "an executor run on the files of an open --begin run is refused (exit 2), no executor call, the open run named" \
  || { bad "run beside an open --begin rc=$RC"; tail -2 "$T/out.txt"; }
$DP --begin 2 --label implementer --plan PLAN_G.md --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 2 ] && has "$B1" && ok "a second --begin on the same files is refused (exit 2), the open run named" || { bad "second --begin rc=$RC"; tail -2 "$T/out.txt"; }
# the probe is a --begin: a run and a --begin take the lock through the same check (check_free), which any open
# --begin blocks, as the two refusals above show
$DP --abort "$B1" --repo "$R" > /dev/null 2>&1
$DP --begin 1 --label implementer --plan PLAN_G.md --no-baseline --repo "$R" > "$T/out.txt" 2>&1; RC=$?; B2=$(bid)
[ -z "$B2" ] || $DP --abort "$B2" --repo "$R" > /dev/null 2>&1
[ $RC -eq 0 ] && [ -n "$B2" ] && ok "once the --begin run is aborted the same files are free (a new --begin on them opens)" || { bad "after --abort rc=$RC"; tail -2 "$T/out.txt"; }
fi

if sel X; then
echo "== an aborted run cannot be ended"
$DP --begin 1 --label implementer --plan PLAN_G.md --no-baseline --repo "$R" > "$T/out.txt" 2>&1; BA=$(bid)
[ -n "$BA" ] || setup_failed "--begin" "$T/out.txt"
# The run is marked aborted while this checkout's lock still holds it: what an --abort in another checkout leaves when
# the run's own checkout was missing then (it can release only its own checkout's lock). The lock-holder test of --end
# passes here, so only the aborted-run guard can refuse.
date +%s > "$RUNS/$BA/aborted"
snap(){ ( cd "$RUNS/$BA" && find . -type f | sort | xargs shasum ); }
S0=$(snap); $DP --end last --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -ne 0 ] && [ "$(snap)" = "$S0" ] && [ ! -e "$RUNS/$BA/meta.json" ] && ok "--end last passes over an aborted run that still holds its lock: non-zero, nothing written for it" \
  || { bad "--end last on an aborted run: rc=$RC"; tail -2 "$T/out.txt"; }
$DP --end "$BA" --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 2 ] && [ "$(snap)" = "$S0" ] && ok "--end <id> of an aborted run that still holds its lock is refused (exit 2) and writes nothing" || { bad "--end $BA on an aborted run: rc=$RC"; tail -2 "$T/out.txt"; }
$DP --abort "$BA" --repo "$R" > /dev/null 2>&1        # its lock refuses no later section
# a run of another shell that is still starting (register_run's placeholder state, before its baseline ends) is not ended
BS="$(date +%Y%m%d-%H%M%S)-implementer-p9"; mkdir -p "$RUNS/$BS"
python3 -c 'import json, os, sys, time; json.dump({"run_id": sys.argv[2], "repo": os.path.realpath(sys.argv[3]), "plan": "PLAN_G.md", "phase": "9", "started": time.time(), "registering": True}, open(sys.argv[1], "w"))' \
  "$RUNS/$BS/state.json" "$BS" "$R"
$DP --end last --repo "$R" > "$T/out.txt" 2>&1; RC1=$?; grep -q Traceback "$T/out.txt"; TB1=$?
$DP --end "$BS" --repo "$R" > "$T/out2.txt" 2>&1; RC2=$?
[ $RC1 -ne 0 ] && [ $TB1 -ne 0 ] && [ $RC2 -eq 2 ] && grep -q 'still starting' "$T/out2.txt" && [ ! -e "$RUNS/$BS/meta.json" ] \
  && ok "a run still starting in another shell: --end last passes it over and --end <id> refuses it (exit 2), no traceback, nothing written" \
  || { bad "--end on a starting run: last rc=$RC1 id rc=$RC2"; tail -2 "$T/out.txt"; tail -2 "$T/out2.txt"; }
rm -rf "${RUNS:?}/$BS"
fi

if sel N; then
echo "== agent names (the hint names the role; the installed rules give the name, concord:<name> inside the plugin)"
run 3 PLAN_G.md; P=$(rid); [ -n "$P" ] || setup_failed "run 3" "$T/out.txt"
$DP --review "$P" --packet --repo "$R" > "$T/out.txt" 2>&1
line "next:" "reviewer-opus55" && ! has "concord:reviewer" \
  && ok "the packet hint names the reviewer-opus55 agent and leaves its name to the installed rules" || bad "packet hint"
record "$P" concord:reviewer-opus55 "$T/clean.txt" "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && [ "$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["reviews"][-1]["reviewer"])' "$RUNS/$P/meta.json")" = reviewer-opus55 ] \
  && ok "--review-record --reviewer concord:reviewer-opus55 is stored as reviewer-opus55" || { bad "plugin reviewer rc=$RC"; tail -2 "$T/out.txt"; }
$DP --begin 5 --label Concord:Implementer --plan PLAN_G.md --no-baseline --repo "$R" > "$T/out.txt" 2>&1; RC=$?
B=$(bid)
[ $RC -eq 0 ] && [ -n "$B" ] && ok "--begin --label Concord:Implementer is accepted as implementer" || { bad "plugin label rc=$RC"; tail -2 "$T/out.txt"; }
[ -z "$B" ] || $DP --abort "$B" --repo "$R" > /dev/null 2>&1
fi

if sel D; then
echo "== the plan-verifier's verdict; a fourth attempt of a phase since its last PASS needs the owner's words"
D="$T/d"; mkdir -p "$D" && ( cd "$D" && git init -q
  printf 'x = 1\n' > a.py; git add -A && git commit -qm init
  { printf '# Plan\n\n## Open questions\n- Q1 none\n\n'; phase 1 '' 'true'; } > PLAN_D.md ) \
  || setup_failed "the repository"
drun(){ FAKE_ACTIONS=true $DP 1 --plan PLAN_D.md --via qwen --model fake/m --no-baseline --repo "$D" "$@" > "$T/out.txt" 2>&1; }
dbegin(){ $DP --begin 1 --label implementer --plan PLAN_D.md --no-baseline --repo "$D" "$@" > "$T/out.txt" 2>&1; }
$DP --lint 1 --plan PLAN_D.md --repo "$D" > /dev/null 2>&1
printf 'VERDICT: REVISE\nPLAN-HASH: %s\n' "$(vhash "$D/PLAN_D.md")" > "$T/v.txt"; $DP --plan-verdict "$T/v.txt" --plan PLAN_D.md --repo "$D" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 1 ] && has "nothing recorded" && ok "--plan-verdict REVISE records nothing" || bad "REVISE rc=$RC"
printf '**VERDICT:** APPROVE\nPLAN-HASH: %s\n' "$(vhash "$D/PLAN_D.md")" > "$T/v.txt"; $DP --plan-verdict "$T/v.txt" --plan PLAN_D.md --repo "$D" > /dev/null 2>&1
perl -pi -e 's/Q1 none/Q1 settled by the owner/' "$D/PLAN_D.md"
dbegin; RC=$?; B=$(bid); [ $RC -eq 0 ] && $DP --abort last --repo "$D" > /dev/null 2>&1
[ $RC -eq 0 ] && [ -n "$B" ] && ok "APPROVE recorded; an Open questions edit keeps it" || { bad "approved --begin rc=$RC"; tail -2 "$T/out.txt"; }
# the aborted --begin above is the phase's first attempt; no run of the phase has a PASS. A --begin whose red run finds
# every acceptance command passing, closed by --abort as its BASELINE WARNING asks, is none
$DP --begin 1 --label implementer --plan PLAN_D.md --repo "$D" > "$T/out.txt" 2>&1 && has "BASELINE WARNING: every" \
  && $DP --abort last --repo "$D" > /dev/null 2>&1 || setup_failed "the --begin with a passing red run" "$T/out.txt"
D3=; drun && drun && D3=$(rid); N0=$(ls -d "$D"/.git/concord/*/ | wc -l); drun; RC=$?
[ -n "$D3" ] && [ $RC -eq 10 ] && has "phase 1 has 3 attempts since its last PASS" && [ "$(ls -d "$D"/.git/concord/*/ | wc -l)" -eq "$N0" ] \
  && ok "a fourth attempt of a phase since its last PASS is refused (exit 10) and opens no run; a --begin its BASELINE WARNING sent back is none" \
  || { bad "cap: third attempt ${D3:-refused}, fourth rc=$RC"; tail -2 "$T/out.txt"; }
$WT fork TD 1 --repo "$D" > /dev/null 2>&1; DF="$D/.claude/worktrees/TD-p1"
FAKE_ACTIONS=true $DP 1 --plan PLAN_D.md --via qwen --model fake/m --no-baseline --repo "$DF" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 10 ] && has "phase 1 has 3 attempts since its last PASS" && ok "a run in a wt.py fork counts the attempts of the ticket's checkout (exit 10)" \
  || { bad "fork rc=$RC"; tail -2 "$T/out.txt"; }
$DP --verdict "$D3" FAIL --cause PROVIDER --repo "$D" > /dev/null 2>&1 || setup_failed "FAIL PROVIDER of $D3"
drun; RC=$?
[ $RC -eq 0 ] && ok "a run recorded as FAIL --cause PROVIDER is no attempt: the phase runs again" || { bad "PROVIDER run counted rc=$RC"; tail -2 "$T/out.txt"; }
drun --user-approved "go on"; RC=$?
[ $RC -eq 0 ] && grep -rqs "user approved: go on" "$D/.git/concord" \
  && ok "the owner's words lift the cap for one executor run, which records them" || { bad "owner's words rc=$RC"; tail -2 "$T/out.txt"; }
# each run records the owner's words in its own code (cmd_run above, cmd_begin here); the words lifted one run only
dbegin; RC=$?; dbegin --user-approved "begin past the cap"; RC2=$?; B=$(bid)
[ $RC -eq 10 ] && [ $RC2 -eq 0 ] && [ -n "$B" ] && grep -qs "user approved: begin past the cap" "$D/.git/concord/$B/state.json" \
  && ok "the next --begin is refused again, and one the owner's words open records them" || { bad "--begin past the cap: rc=$RC then $RC2"; tail -2 "$T/out.txt"; }
[ -z "$B" ] || $DP --abort "$B" --repo "$D" > /dev/null 2>&1
fi

if sel P; then
echo "== --report waits for the plan's runs"
mkv v12; approve PLAN_V.md "$V"
vbegin 1; RC=$?; B=$(bid)
[ $RC -eq 0 ] && [ -n "$B" ] || setup_failed "--begin of the plan to be reported" "$T/out.txt"
printf 'x = 2\n' > "$V/a.py"
REPV="$V/.git/concord/reports/REPORT_V-$(tid8 "$V" PLAN_V.md).md"
$DP --report --plan PLAN_V.md --repo "$V" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 2 ] && has "$B" && [ ! -e "$REPV" ] && ok "--report while a run of the plan is open is refused (exit 2), names the run and writes no report" \
  || bad "report beside an open run: rc=$RC, report written=$([ -e "$REPV" ] && echo yes || echo no): $(tail -2 "$T/out.txt")"
$DP --end "$B" --repo "$V" > "$T/out.txt" 2>&1 || setup_failed "--end" "$T/out.txt"
rm -f "$REPV"
$DP --report --plan PLAN_V.md --repo "$V" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 2 ] && has "$B" && [ ! -e "$REPV" ] && ok "--report for a run that ended with no verdict is refused (exit 2) and names the run" \
  || bad "report of a run with no verdict: rc=$RC, report written=$([ -e "$REPV" ] && echo yes || echo no): $(tail -2 "$T/out.txt")"
$DP --verdict "$B" PASS --repo "$V" > "$T/out.txt" 2>&1 || setup_failed "PASS of the ended run" "$T/out.txt"
rm -f "$REPV"; $DP --report --plan PLAN_V.md --repo "$V" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && [ -f "$REPV" ] && grep -Eq '^\| 1 \| [^|]+ \| 1 \| PASS \| 1/1 pass \|' "$REPV" \
  && ok "after --end and a verdict --report writes the report with that run's verdict and acceptance result" \
  || bad "report after the verdict: rc=$RC: $(tail -2 "$T/out.txt")"
fi

if sel U; then
echo "== --report: a run whose state.json cannot be read is an open run, not a dropped one"
mkv vu; approve PLAN_V.md "$V"
TORN="$(date +%Y%m%d-%H%M%S)-implementer-p1"; mkdir -p "$V/.git/concord/$TORN"; printf '{"run_id": "%s", "plan": "PLAN_V.md", "sta' "$TORN" > "$V/.git/concord/$TORN/state.json"
REPV="$V/.git/concord/reports/REPORT_V-$(tid8 "$V" PLAN_V.md).md"; $DP --report --plan PLAN_V.md --repo "$V" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 2 ] && has "$TORN" && [ ! -e "$REPV" ] && ok "--report with a run folder whose state.json is unreadable is refused (exit 2), names the run and writes no report" \
  || bad "report beside an unreadable state.json: rc=$RC, report written=$([ -e "$REPV" ] && echo yes || echo no): $(tail -2 "$T/out.txt")"
rm -rf "$V/.git/concord/$TORN"
fi

if sel C; then
echo "== --verdict measures the run's own checkout (a run of a fork resolves by id from the shared runs root)"
mkv vt; approve PLAN_V.md "$V"
W="$T/vtwt"; ( cd "$V" && git worktree add -q -b vt "$W" ) && cp "$V/PLAN_V.md" "$W/" || setup_failed "worktree of vt"
approve PLAN_V.md "$W"
FAKE_ACTIONS="echo 'x = 2' >> a.py" $DP 1 --plan PLAN_V.md --via qwen --model fake/m --no-baseline --repo "$W" > "$T/out.txt" 2>&1; RC=$?; WR=$(rid)
[ $RC -eq 0 ] && [ -n "$WR" ] || setup_failed "run in the second checkout" "$T/out.txt"
cp "$W/a.py" "$V/a.py"      # the first checkout now matches the state the run recorded, so only its path tells it apart
$DP --verdict "$WR" FAIL --cause EXECUTOR --repo "$V" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && [ "$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get("verdict"))' "$V/.git/concord/$WR/meta.json")" = FAIL ] \
  && ok "--verdict FAIL from another checkout of the repository still records" || { bad "FAIL from the first checkout rc=$RC"; tail -2 "$T/out.txt"; }
$DP --verdict "$WR" PASS --repo "$V" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 2 ] && has "$V" && has "$W" && has "--repo" && ok "--verdict PASS from a checkout other than the run's is refused (exit 2), naming both checkouts and --repo" \
  || { bad "PASS from the first checkout rc=$RC"; tail -2 "$T/out.txt"; }
$DP --verdict "$WR" PASS --repo "$W" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && [ "$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get("verdict"))' "$V/.git/concord/$WR/meta.json")" = PASS ] \
  && ok "--verdict PASS --repo <the run's checkout> measures that checkout and records" || { bad "PASS from the run's checkout rc=$RC"; tail -2 "$T/out.txt"; }
fi

if sel D; then
echo "== a reading command writes nothing into a repository with no Concord records"
PLAIN="$T/nodrift"; mkdir -p "$PLAIN" && ( cd "$PLAIN" && git init -q && printf 'x\n' > a.py && git add -A && git commit -qm init ) \
  || setup_failed "the repository"
printf '# Plan\n## Phase 1 - x\nFiles: a.py\n' > "$PLAIN/PLAN_T.md"
$DP --phases --plan PLAN_T.md --repo "$PLAIN" > "$T/out.txt" 2>&1; RCS=$?
$DP --show last --repo "$PLAIN" >> "$T/out.txt" 2>&1; RCS="$RCS $?"
[ "$RCS" = "11 2" ] && ! has Traceback && [ -z "$(ls "$PLAIN/.git" | grep concord)" ] \
  && ok "--phases and --show write nothing into a repository with no Concord records" \
  || { bad "a reading command in a plain repository: exit codes '$RCS', in .git: $(ls "$PLAIN/.git" | grep concord | tr '\n' ' ')"; cat "$T/out.txt"; }
fi

if sel T; then
echo "== Interfaces: a Python signature the plan names binds the code; a changed one blocks PASS"
# irun NAME CODE [SIGNATURE]: repo $T/NAME (I) with m.py and PLAN_I.md; its Interfaces: names `def parse(raw: str, strict)`,
# or SIGNATURE when given, and then Acceptance: is `grep -q def m.py`; one fake run writes CODE to m.py (report in
# run.txt), then --verdict PASS: RC is its exit code, RUN the run
irun(){ I="$T/$1"; local interface='- `def parse(raw)` becomes `def parse(raw: str, strict)`: splits raw' acceptance='grep -q split m.py'
  [ -z "${3:-}" ] || { printf -v interface -- '- `%s`: the promised interface' "$3"; acceptance='grep -q def m.py'; }
  gitrepo "$I" "printf 'def parse(raw):\n    return raw\n' > m.py" || setup_failed "$1"
  printf '# Plan\n## Phase 1 - parse\nExecutor: deepseek-flash\nRisk: low\nFiles: m.py\nInterfaces:\n%s\nAcceptance:\n- `%s`\n' "$interface" "$acceptance" > "$I/PLAN_I.md"
  approve PLAN_I.md "$I"
  FAKE_ACTIONS="printf '$2' > m.py" $DP 1 --plan PLAN_I.md --via qwen --model fake/m --no-baseline --repo "$I" > "$T/run.txt" 2>&1
  RUN=$(rid "$T/run.txt"); $DP --verdict "$RUN" PASS --repo "$I" > "$T/out.txt" 2>&1; RC=$?; }
irun ti1 'def parse(text: str, strict):\n    return text.split()\n'
[ $RC -eq 7 ] && line "INTERFACE CHANGED" "parse" "$T/run.txt" \
  && ok "a renamed parameter of a signature in Interfaces: is reported and PASS is refused (exit 7)" \
  || { bad "renamed parameter rc=$RC"; grep -iE "interface|refus" "$T/run.txt" "$T/out.txt"; }
printf 'def parse(raw: str, strict):\n    return raw.split()\n' > "$I/m.py"
$DP --grade "$RUN" --repo "$I" > "$T/g.txt" 2>&1; $DP --verdict "$RUN" PASS --repo "$I" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && ok "--grade of the restored signature clears the refusal: PASS records" \
  || { bad "--grade after the fix rc=$RC"; cat "$T/g.txt" "$T/out.txt"; }
irun ti2 'def parse(raw: str, strict):\n    return raw.split()\n'
[ $RC -eq 0 ] && ! grep -q "INTERFACE CHANGED" "$T/run.txt" && ok "the exact signature passes" \
  || { bad "exact signature rc=$RC"; grep -iE "interface|refus" "$T/run.txt" "$T/out.txt"; }
irun ti3 'def parse(raw: str, strict: bool = False) -> list:\n    return raw.split()\n'
[ $RC -eq 0 ] && ok "an annotation or default the plan does not write is the executor's choice: PASS" \
  || { bad "annotations the plan omits rc=$RC"; grep -iE "interface|refus" "$T/run.txt" "$T/out.txt"; }
irun ti4 'def parse(text: str, strict):\n    def parse(raw: str, strict):\n        return raw\n    return text.split()\n'
[ $RC -eq 7 ] && line "INTERFACE CHANGED" "parse" "$T/run.txt" \
  && ok "a nested helper of the promised signature never certifies the public definition: PASS is refused (exit 7)" \
  || { bad "nested helper rc=$RC"; grep -iE "interface|refus" "$T/run.txt" "$T/out.txt"; }
irun ti5 'with open(__file__) as f:\n    pass\nimport sys\nif sys.version_info >= (3, 0):\n    def parse(text: str, strict):\n        return text.split()\n'
[ $RC -eq 7 ] && line "INTERFACE CHANGED" "parse" "$T/run.txt" \
  && ok "a definition under a guarded branch is checked, not reported as not found: PASS is refused (exit 7)" \
  || { bad "guarded definition rc=$RC"; grep -iE "interface|refus" "$T/run.txt" "$T/out.txt"; }
irun ti6 'def parse(text: str, strict):\n    return text.split()\nclass Legacy:\n    @staticmethod\n    def parse(raw: str, strict):\n        return raw\n'
[ $RC -eq 7 ] && line "INTERFACE CHANGED" "parse" "$T/run.txt" \
  && ok "an unrelated method never certifies a broken function: PASS is refused (exit 7)" \
  || { bad "method cannot certify a function rc=$RC"; grep -iE "interface|refus" "$T/run.txt" "$T/out.txt"; }
printf 'def parse(raw: str, strict):\n    return raw.split()\nclass Legacy:\n    @staticmethod\n    def parse(raw: str, strict):\n        return raw\n' > "$I/m.py"
$DP --grade "$RUN" --repo "$I" > "$T/g.txt" 2>&1; $DP --verdict "$RUN" PASS --repo "$I" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && ok "the correct public function plus the same class passes" \
  || { bad "--grade after the ti6 fix rc=$RC"; cat "$T/g.txt" "$T/out.txt"; }
irun ti7 'def parse(text):\n    return text.split()\ndef parse(raw: str, strict):\n    return raw\n'
[ $RC -eq 7 ] && line "INTERFACE CHANGED" "parse" "$T/run.txt" \
  && ok "a shadowed definition must match too: PASS is refused (exit 7)" \
  || { bad "shadowed definition rc=$RC"; grep -iE "interface|refus" "$T/run.txt" "$T/out.txt"; }
irun ti7b 'def parse(raw: str, strict):\n    return raw\ndef parse(text):\n    return text.split()\n'
[ $RC -eq 7 ] && line "INTERFACE CHANGED" "parse" "$T/run.txt" \
  && ok "a shadowed definition must match too, matching first and broken last: PASS is refused (exit 7)" \
  || { bad "shadowed definition, matching first rc=$RC"; grep -iE "interface|refus" "$T/run.txt" "$T/out.txt"; }
irun ti8 'class Box:\n    @property\n    def items(self) -> list:\n        return []\n' 'def items(self) -> list'
[ $RC -eq 7 ] && line "INTERFACE CHANGED" "items" "$T/run.txt" \
  && ok "a property never holds a promised method: PASS is refused (exit 7)" \
  || { bad "property instead of method rc=$RC"; grep -iE "interface|refus" "$T/run.txt" "$T/out.txt"; }
printf 'class Box:\n    def items(self) -> list:\n        return []\n' > "$I/m.py"
$DP --grade "$RUN" --repo "$I" > "$T/g.txt" 2>&1; $DP --verdict "$RUN" PASS --repo "$I" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && ok "the restored method clears the property refusal: PASS records" \
  || { bad "--grade after the ti8 fix rc=$RC"; cat "$T/g.txt" "$T/out.txt"; }
irun ti9 'from typing import overload as variant\nimport typing_extensions as te\n@variant\ndef parse(raw: int) -> int: ...\n@te.overload\ndef parse(raw: bytes) -> bytes: ...\ndef parse(raw: str, strict):\n    return raw.split()\n'
[ $RC -eq 0 ] && ! grep -q "INTERFACE CHANGED" "$T/run.txt" && ok "aliased overload stubs are skipped: the implementation passes" \
  || { bad "aliased overload stubs rc=$RC"; grep -iE "interface|refus" "$T/run.txt" "$T/out.txt"; }
irun ti10 'class Box:\n    def _get(self):\n        return self._v\n    items = property(_get)\n    @items.setter\n    def items(self, value):\n        self._v = value\n' 'def items(self, value)'
[ $RC -eq 7 ] && line "INTERFACE CHANGED" "items" "$T/run.txt" \
  && ok "a lone property setter never holds a promised method: PASS is refused (exit 7)" \
  || { bad "lone property setter rc=$RC"; grep -iE "interface|refus" "$T/run.txt" "$T/out.txt"; }
irun ti11 'from multimethod import overload\n@overload\ndef parse(text):\n    return text.split()\n'
[ $RC -eq 7 ] && line "INTERFACE CHANGED" "parse" "$T/run.txt" \
  && ok "an overload decorator from another library marks a real definition: PASS is refused (exit 7)" \
  || { bad "non-typing overload rc=$RC"; grep -iE "interface|refus" "$T/run.txt" "$T/out.txt"; }
fi

finish
