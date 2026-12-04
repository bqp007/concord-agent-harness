#!/bin/bash
# concord.py guards: the plan-verifier gate (the verifier's read, the hash its approval binds to, who may lift it), an
# open --begin run holding its files, the plugin agent names (concord:<name>) in the packet hint, --review-record
# --reviewer and --begin --label, the drift brakes, the drift hook and a reported plan. No network: fake qwen executor.
#   I  a run id names a run folder and nothing else; a plan is a readable UTF-8 file; one command per call
#   E  who may edit the plan while a run is open
#   F  Follow-through:, and a change of permission bits alone
#   V  the plan-verifier's read, and the text its approval binds to
#   R  a plan read approves one plan; approved revisions bind a run
#   H  an open --begin run holds its files
#   X  an aborted run cannot be ended
#   N  agent names: the packet hint, --review-record --reviewer and --begin --label with concord:<name>
#   D  the drift brakes and the drift hook
#   K  drift against the stored --estimate ETA; ## Passes edits keep the APPROVE; --report closes the plan
#   P  --report waits for the plan's runs; an edited reported plan is closed
#   S  --report closes the plan only if no run registered since its scan of the runs
#   U  --report: a run whose state.json cannot be read is an open run
#   C  --verdict measures the run's own checkout
#   T  Interfaces: a Python signature the plan names binds the code
# Each section builds its own repositories (H, X and N share the plan of the main repository), so any set of sections
# runs alone; run_all.sh starts the suite in parts this way.
# Run: bash ~/.claude/concord/tests/guards_test.sh [I|E|F|V|R|H|X|N|D|K|P|S|U|C|T]...   (no letter = every section; exit 0 =
# every selected check passed).
. "$(dirname "$0")/lib.sh"; sections "I E F V R H X N D K P S U C T" "$@"; fixture drift_hook.sh
# run PHASE PLAN [args]: one fake executor run that appends to a.py; output in out.txt
run(){ local ph=$1 pl=$2; shift 2
  FAKE_ACTIONS="echo '# r' >> a.py" $DP "$ph" --plan "$pl" --via qwen --model fake/m --no-baseline --repo "$R" "$@" > "$T/out.txt" 2>&1; }
# dedit CHECKOUT CODE: run CODE (python; d = drift.json, e = the entry of the one ticket of that checkout) and save drift.json
dedit(){ python3 -I -c 'import json,sys,time; p,c,code=sys.argv[1:4]; d=json.load(open(p)); e=next(t for t in d["tickets"].values() if t["checkout"]==c); exec(code); json.dump(d,open(p,"w"))' "$1/.git/concord/drift.json" "$1" "$2"; }
# dget CHECKOUT EXPR: print EXPR (python; d, e as in dedit) from drift.json
dget(){ python3 -I -c 'import json,sys; p,c,code=sys.argv[1:4]; d=json.load(open(p)); e=next(t for t in d["tickets"].values() if t["checkout"]==c); print(eval(code))' "$1/.git/concord/drift.json" "$1" "$2"; }
# clock ELAPSED AGO [CHECKOUT]: set the ticket's drift clock (elapsed seconds, last tick AGO seconds back); CHECKOUT defaults to $D
clock(){ dedit "${3:-$D}" "e.update(elapsed=float($1), last=time.time()-float($2))"; }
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
vbegin 1 --user-approved "go on after the drift"; RC=$?; [ $RC -eq 0 ] && vabort
[ $RC -eq 11 ] && ok "no owner words open the verifier gate: --begin --user-approved on a plan edited after its APPROVE exits 11" || bad "--user-approved on an edited plan: rc=$RC"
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
# Drift reads Size from the approved revision: an edit of the live plan moves no limit. A gated --begin starts the
# ticket's drift clock as a run does (both pass plan_gates), so the drift checks here begin and abort a session run.
mkv vc; approve PLAN_V.md "$V"; vbegin 1 --no-baseline && vabort
perl -pi -e 's/Size: ~4 lines/Size: ~400 lines/' "$V/PLAN_V.md"; $DP --drift --plan PLAN_V.md --repo "$V" > "$T/out.txt" 2>&1
has "size 0/4 lines" && ok "an unapproved live edit of Size does not change drift's limit" || { bad "drift limit from the live plan"; tail -2 "$T/out.txt"; }
# A drift.json of 3.0.5 (verdicts only, plus the checkout's own entry) gives the ticket revision 1 and its clock, once.
mkv ve; $DP --lint 1 --plan PLAN_V.md --repo "$V" > /dev/null 2>&1; HV=$(vhash "$V/PLAN_V.md")
python3 -I -c '
import json, sys, time
p, h, v, base = sys.argv[1:5]
json.dump({"verdicts": {h: time.time()}, "estimates": {"PLAN_V.md": 42}, v: {"plan": "PLAN_V.md", "base": base, "elapsed": 300.0, "last": time.time(), "pre": {}}}, open(p, "w"))' \
  "$V/.git/concord/drift.json" "$HV" "$V" "$(git -C "$V" rev-parse HEAD)"
vbegin 1 --no-baseline; RC=$?; [ $RC -eq 0 ] && vabort; vbegin 1 --no-baseline; RC2=$?; [ $RC2 -eq 0 ] && vabort
[ $RC -eq 0 ] && [ $RC2 -eq 0 ] && [ "$(dget "$V" '[(r["n"], r["hash"]) for r in e["revisions"]]')" = "[(1, '$HV')]" ] \
  && [ "$(dget "$V" 'e["elapsed"] >= 300 and "base" in e and e.get("estimate") == 42 and str(d.get(sys.argv[2])) == "None"' "$V")" = True ] \
  && ok "a 3.0.5 drift.json (verdicts and a path-keyed entry) migrates: the verdict is revision 1 once, the entry's clock and the plan's estimate move into the ticket" \
  || bad "3.0.5 migration: --begin rc=$RC then $RC2: $(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])))' "$V/.git/concord/drift.json")"
# The 3.0.5 list approved text repo-wide: only the checkout that kept a 3.0.x entry for the plan takes its verdict.
git -C "$V" worktree add -q --detach "$T/ve-sib" > /dev/null 2>&1; cp "$V/PLAN_V.md" "$T/ve-sib/"
$DP --begin 1 --label implementer --plan PLAN_V.md --repo "$T/ve-sib" > "$T/out.txt" 2>&1; RC=$?; [ $RC -eq 0 ] && $DP --abort last --repo "$T/ve-sib" > /dev/null 2>&1
[ $RC -eq 11 ] && ok "a 3.0.5 verdict does not approve a sibling worktree holding the same text: --begin there exits 11" || bad "3.0.5 verdict leaked to a sibling worktree: rc=$RC"
git -C "$V" worktree remove --force "$T/ve-sib" > /dev/null 2>&1
# A plan put back to an earlier approved text runs under that revision, and drift reads that revision, not the newest.
mkv vf; approve PLAN_V.md "$V"
perl -pi -e 's/^Files: a.py$/Files: a.py, b.py/' "$V/PLAN_V.md"; approve PLAN_V.md "$V"
perl -pi -e 's/^Files: a.py, b.py$/Files: a.py/' "$V/PLAN_V.md"; vbegin 1 --no-baseline; RC=$?; [ $RC -eq 0 ] && vabort
printf 'y = 2\n' > "$V/b.py"; $DP --drift --plan PLAN_V.md --repo "$V" > "$T/out.txt" 2>&1
[ $RC -eq 0 ] && has "changed outside Files: b.py" && ok "a plan put back to an earlier approved revision opens --begin under it, and drift reads that revision's Files" \
  || { bad "reverted plan: --begin rc=$RC; drift read another revision"; tail -2 "$T/out.txt"; }
# The drift hook ticks each ticket of a checkout on its own: a ticket whose plan file is gone stops no other.
mkv vg; ( cd "$V" && sed 's/ - p1/ - other/; s/^Files: a.py$/Files: z.py/' PLAN_V.md > PLAN_Z.md && git add PLAN_V.md PLAN_Z.md && git commit -qm plans )
approve PLAN_V.md "$V"; approve PLAN_Z.md "$V"
for PL in PLAN_V.md PLAN_Z.md; do $DP --begin 1 --label implementer --plan $PL --no-baseline --repo "$V" > /dev/null 2>&1 && vabort; done
git -C "$V" rm -q PLAN_Z.md; printf '# 1\n# 2\n# 3\n# 4\n# 5\n' >> "$V/a.py"
printf '{"cwd": "%s"}' "$V" | $DP --drift-hook > "$T/out.txt" 2>&1
has '"hookEventName": "PostToolUse"' && has "PLAN_V.md" && ok "the drift hook still reports a ticket's level change when another ticket's plan file is gone" \
  || { bad "the drift hook stopped at a missing plan file"; cat "$T/out.txt"; }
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
echo "== drift brakes (2026-10-25)"
D="$T/d"; mkdir -p "$D" && ( cd "$D" && git init -q
  printf 'x = 1\n' > a.py; git add -A && git commit -qm init
  { printf '# Plan\nTier: M\nSize: ~4 lines\nETA: 10 min\n\n## Open questions\n- Q1 none\n\n'; phase 1 '' 'grep -q 2 a.py'; } > PLAN_D.md ) \
  || setup_failed "the repository"
drun(){ FAKE_ACTIONS=true $DP 1 --plan PLAN_D.md --via qwen --model fake/m --no-baseline --repo "$D" "$@" > "$T/out.txt" 2>&1; }
drift(){ $DP --drift --plan PLAN_D.md --repo "$D" > "$T/out.txt" 2>&1; }
hook(){ printf '{"cwd": "%s"}' "$D" | $DP --drift-hook > "$T/out.txt" 2>&1; }
$DP --lint 1 --plan PLAN_D.md --repo "$D" > /dev/null 2>&1
printf 'VERDICT: REVISE\nPLAN-HASH: %s\n' "$(vhash "$D/PLAN_D.md")" > "$T/v.txt"; $DP --plan-verdict "$T/v.txt" --plan PLAN_D.md --repo "$D" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 1 ] && has "nothing recorded" && ok "--plan-verdict REVISE records nothing" || bad "REVISE rc=$RC"
printf '**VERDICT:** APPROVE\nPLAN-HASH: %s\n' "$(vhash "$D/PLAN_D.md")" > "$T/v.txt"; $DP --plan-verdict "$T/v.txt" --plan PLAN_D.md --repo "$D" > /dev/null 2>&1
# a gated --begin starts the drift clock as a run does (both pass plan_gates); it is aborted so its lock refuses no later run
perl -pi -e 's/Q1 none/Q1 settled by the owner/' "$D/PLAN_D.md"
$DP --begin 1 --label implementer --plan PLAN_D.md --no-baseline --repo "$D" > "$T/out.txt" 2>&1; RC=$?; B=$(bid); [ $RC -eq 0 ] && $DP --abort last --repo "$D" > /dev/null 2>&1
[ $RC -eq 0 ] && [ -n "$B" ] && ok "APPROVE recorded; an Open questions edit keeps it" || { bad "approved --begin rc=$RC"; tail -2 "$T/out.txt"; }
drift; RC=$?; [ $RC -eq 0 ] && has "DRIFT OK" && ok "--drift: OK after the first run" || { bad "drift OK rc=$RC"; tail -2 "$T/out.txt"; }
clock 780 3600; drift
has "time 13/10 min (1.30x)" && has "DRIFT WARN" && ok "time warns at 1.2x; an idle gap of 10 minutes or more does not count" || { bad "time warn"; tail -2 "$T/out.txt"; }
clock 0 0; drift; printf '# 1\n# 2\n# 3\n# 4\n# 5\n' >> "$D/a.py"; hook
has '"hookEventName": "PostToolUse"' && has "DRIFT WARN" && has "size 5/4 lines" && ok "the hook prints a level change (size 1.25x)" || { bad "hook warn"; cat "$T/out.txt"; }
hook; [ ! -s "$T/out.txt" ] && ok "the hook is silent while the level stays" || bad "hook repeat"
printf '# 6\n# 7\n' >> "$D/a.py"; drun; RC=$?
[ $RC -eq 10 ] && has "DRIFT BLOCK" && ok "size at 1.5x blocks the next run (exit 10)" || { bad "size block rc=$RC"; tail -2 "$T/out.txt"; }
# an executor run, not a --begin: the run and --begin each record the owner's words in their own code (cmd_run, cmd_begin)
drun --user-approved "go on"; RC=$?; drift
[ $RC -eq 0 ] && has "DRIFT WARN" && ok "--user-approved lifts the block until the measure grows 50% more" || { bad "approved rc=$RC"; tail -2 "$T/out.txt"; }
grep -rqs "user approved: go on" "$D/.git/concord" && ok "the run records the owner's words that passed a gate" || bad "approval note"
printf 'y = 1\n' > "$D/b.py"; drun; RC=$?
[ $RC -eq 10 ] && has "changed outside Files: b.py" && ok "a changed file outside Files blocks (exit 10)" || { bad "scope rc=$RC"; tail -2 "$T/out.txt"; }
FT="$T/ft"; mkdir -p "$FT" && ( cd "$FT" && git init -q
  printf 'x = 1\n' > a.py; git add -A && git commit -qm init
  printf '# Plan\nTier: M\nSize: ~40 lines\nETA: 60 min\n\n## Phase 1 - p1\nExecutor: deepseek-flash\nFiles: a.py\nFollow-through: docs/**\nAcceptance:\n- `true`\n' > PLAN_FT.md ) \
  || setup_failed "the repository"
approve PLAN_FT.md "$FT"
$DP --begin 1 --label implementer --plan PLAN_FT.md --no-baseline --repo "$FT" > /dev/null 2>&1 && $DP --abort last --repo "$FT" > /dev/null 2>&1
mkdir -p "$FT/docs" && printf 'n\n' > "$FT/docs/n.md" && printf 'y = 1\n' > "$FT/b.py"
$DP --drift --plan PLAN_FT.md --repo "$FT" > "$T/out.txt" 2>&1
has "changed outside Files: b.py" && ! has "docs/n.md" \
  && ok "a planner edit inside Follow-through: is not outside the phase's scope; one outside both lines still is" \
  || { bad "drift Follow-through"; tail -2 "$T/out.txt"; }
python3 "$T/concord/wt.py" fork TD 1 --repo "$D" > /dev/null 2>&1; DF="$D/.claude/worktrees/TD-p1"
FAKE_ACTIONS=true $DP 1 --plan PLAN_D.md --via qwen --model fake/m --no-baseline --repo "$DF" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 10 ] && has "DRIFT BLOCK" && ok "a run in a wt.py fork is gated by the ticket checkout's drift (exit 10)" \
  || { bad "fork rc=$RC"; tail -2 "$T/out.txt"; }
# the block above stands: owner's words open a --begin past it, and the session run records them (cmd_begin's own code)
$DP --begin 1 --label implementer --plan PLAN_D.md --no-baseline --repo "$D" --user-approved "begin past b.py" > "$T/out.txt" 2>&1; RC=$?; B=$(bid)
[ $RC -eq 0 ] && [ -n "$B" ] && grep -qs "user approved: begin past b.py" "$D/.git/concord/$B/state.json" \
  && ok "a --begin the owner's words let past a DRIFT BLOCK records those words in its run" || { bad "--begin owner words rc=$RC"; tail -2 "$T/out.txt"; }
[ -z "$B" ] || $DP --abort "$B" --repo "$D" > /dev/null 2>&1
# A hook tick reads drift.json only once it holds drift.lock, and keeps the lock until its save. The tick pauses
# twice: before it takes the lock (test pause "drift"), where an approval writes drift.json (early.py); and at its
# measure (a git shim on `git diff --numstat`, inside the lock), where a second approval must find the lock held, wait,
# and add held.py after the tick's save. Both approvals survive the tick.
REALGIT=$(command -v git); mkdir -p "$T/dshim" "$T/dp"; rm -f "$T/dpaused" "$T/dgo" "$T/early" "$T/held" "$T"/dp/drift.*
cat > "$T/dshim/git" <<G
#!/bin/sh
case "\$*" in *"diff --numstat"*) : > "$T/dpaused"; i=0; while [ ! -e "$T/dgo" ] && [ \$i -lt 600 ]; do sleep 0.05; i=\$((i+1)); done;; esac
exec "$REALGIT" "\$@"
G
chmod +x "$T/dshim/git"
cat > "$T/dwriter.py" <<'EOF'
import fcntl, json, sys
root, key, flag, mode, name = sys.argv[1:6]
with open(root + "/drift.lock", "a") as lock:      # an approval writing drift.json; flag: was drift.lock free or held
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB); open(flag, "w").write("free")
    except BlockingIOError:
        open(flag, "w").write("blocked")
        if mode == "set":                          # the first approval never waits (the tick holds no lock yet)
            sys.exit(0)
        fcntl.flock(lock, fcntl.LOCK_EX)
    d = json.load(open(root + "/drift.json")); e = next(t for t in d["tickets"].values() if t["checkout"] == key)
    e["ok"] = {"time": 99.0, "files": [name] if mode == "set" else (e.get("ok") or {}).get("files", []) + [name]}
    json.dump(d, open(root + "/drift.json", "w"))
EOF
printf '{"cwd": "%s"}' "$D" | CONCORD_TEST_PAUSE="drift:$T/dp" PATH="$T/dshim:$PATH" $DP --drift-hook > "$T/out.txt" 2>&1 & HK=$!
i=0; until [ -e "$T/dp/drift.ready" ] || [ $i -ge 400 ]; do sleep 0.05; i=$((i+1)); done
python3 -I "$T/dwriter.py" "$D/.git/concord" "$D" "$T/early" set early.py; touch "$T/dp/drift.go"
i=0; until [ -e "$T/dpaused" ] || [ $i -ge 400 ]; do sleep 0.05; i=$((i+1)); done
python3 -I "$T/dwriter.py" "$D/.git/concord" "$D" "$T/held" add held.py & HP=$!
i=0; until [ -s "$T/held" ] || [ $i -ge 400 ]; do sleep 0.05; i=$((i+1)); done
[ "$(cat "$T/held" 2> /dev/null)" = blocked ] || wait $HP      # a writer that got the lock at once ends before the tick resumes
touch "$T/dgo"; wait $HK; wait $HP 2> /dev/null
DOK=$(dget "$D" 'e.get("ok", {}).get("files")')
[ -e "$T/dp/drift.ready" ] && [ "$(cat "$T/early" 2> /dev/null)" = free ] && [ -e "$T/dpaused" ] && [ "$(cat "$T/held" 2> /dev/null)" = blocked ] \
  && [ "$DOK" = "['early.py', 'held.py']" ] \
  && ok "a hook tick reads drift.json only under drift.lock and holds the lock to its save: an approval written just before it takes the lock and one that waits for the lock during its measure both survive" \
  || { bad "a hook tick and two approvals: paused before the lock=$([ -e "$T/dp/drift.ready" ] && echo yes || echo no) (lock $(cat "$T/early" 2> /dev/null)), paused at the measure=$([ -e "$T/dpaused" ] && echo yes || echo no) (lock $(cat "$T/held" 2> /dev/null)), approvals $DOK"; cat "$T/out.txt"; }
$DP --lint 1 --via qwen --model fake/m --plan PLAN_G.md --repo "$R" > "$T/out.txt" 2>&1
has 'PLAN LINT: no `Size:` line' && has 'PLAN LINT: no `ETA:` line' && ok "--lint flags a plan with no Size: or ETA:" || { bad "lint"; tail -3 "$T/out.txt"; }

E="$T/e"; mkdir -p "$E" && ( cd "$E" && git init -q
  printf 'x = 1\n' > café.py; git add -A && git commit -qm init
  printf '# Plan\nTier: L\nSize: ~1,200 lines\nETA: 10 min\n\n### Phase 1 - p\nExecutor: deepseek-flash\nFiles: café.py\nAcceptance:\n- `true`\n' > PLAN_E.md ) \
  || setup_failed "the repository"
approve PLAN_E.md "$E"
$DP --begin 1 --label implementer --plan PLAN_E.md --no-baseline --repo "$E" > "$T/out.txt" 2>&1 && $DP --abort last --repo "$E" > /dev/null 2>&1 \
  || setup_failed "--begin of PLAN_E" "$T/out.txt"
printf 'y = 2\n' >> "$E/café.py"; $DP --drift --plan PLAN_E.md --repo "$E" > "$T/out.txt" 2>&1
has "DRIFT OK" && has "size 1/1200 lines" \
  && ok "### Phase heads, a non-ASCII path and Size: ~1,200 are read right" || { bad "heads, path, size"; tail -2 "$T/out.txt"; }
( cd "$E" && git commit -qam ticket && git checkout -qb up HEAD~1 && printf 'z = 1\n' > c.py && git add c.py \
  && git commit -qm upstream && git checkout -q main && git merge -q --no-edit up ) > /dev/null 2>&1
$DP --drift --plan PLAN_E.md --repo "$E" > "$T/out.txt" 2>&1
has "DRIFT OK" && has "size 1/1200 lines" \
  && ok "a merge of upstream work moves the drift base: its files and lines do not count" || { bad "upstream merge"; tail -2 "$T/out.txt"; }
mkdir -p "$E/.git/concord/run-x"; clock 0 1500 "$E"
python3 -I -c 'import json,sys,time; d=sys.argv[1]; json.dump({"plan": "PLAN_E.md", "repo": sys.argv[3], "started": time.time() - 1500, "mode": "edit", "pid": int(sys.argv[2])}, open(d + "/state.json", "w")); json.dump({"seconds": 1500}, open(d + "/meta.json", "w"))' "$E/.git/concord/run-x" $$ "$E"      # a run of 3.0.x: no ticket in its state
$DP --drift --plan PLAN_E.md --repo "$E" > "$T/out.txt" 2>&1
has "time 25/10 min" && ok "a long gap counts where a run of the plan covered it" || { bad "run time"; tail -2 "$T/out.txt"; }
rm "$E/.git/concord/run-x/meta.json"; clock 0 1200 "$E"; $DP --drift --plan PLAN_E.md --repo "$E" > "$T/out.txt" 2>&1
has "time 20/10 min" && ok "a run still in progress covers the gap up to now" || { bad "running time"; tail -2 "$T/out.txt"; }
sh -c 'exit 0' & DEAD=$!; wait $DEAD
python3 -I -c 'import json,sys; p=sys.argv[1]; s=json.load(open(p)); s["pid"]=int(sys.argv[2]); json.dump(s,open(p,"w"))' "$E/.git/concord/run-x/state.json" "$DEAD"
clock 0 1200 "$E"; $DP --drift --plan PLAN_E.md --repo "$E" > "$T/out.txt" 2>&1
has "time 0/10 min" && ok "a killed run (no report, its process gone) covers no gap" || { bad "killed run"; tail -2 "$T/out.txt"; }
printf 'NOT RUN\n' > "$E/.git/concord/run-x/report.md"; clock 0 1200 "$E"; $DP --drift --plan PLAN_E.md --repo "$E" > "$T/out.txt" 2>&1
has "time 0/10 min" && ok "a refused run (a report, no meta.json) covers no gap" || { bad "refused run"; tail -2 "$T/out.txt"; }

F="$T/f"; mkdir -p "$F" && ( cd "$F" && git init -q
  printf 'x = 1\n' > a.py; git add -A && git commit -qm init
  { printf '# Plan\nTier: M\nSize: ~40 lines\nETA: 10 min\n\n'; phase 1 '' 'true'; } > PLAN_F.md ) || setup_failed "the repository"
approve PLAN_F.md "$F"
python3 "$T/concord/wt.py" fork TF 1 --repo "$F" > /dev/null 2>&1; FF="$F/.claude/worktrees/TF-p1"
$DP --begin 1 --label implementer --plan PLAN_F.md --no-baseline --repo "$FF" > "$T/out.txt" 2>&1 && $DP --abort last --repo "$FF" > /dev/null 2>&1 \
  || setup_failed "--begin in the fork" "$T/out.txt"
printf 'y = 2\n' >> "$F/a.py"; git -C "$F" worktree remove --force "$FF"      # wt.py join: patch applied, fork removed
$DP --drift --plan PLAN_F.md --repo "$F" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && has "DRIFT OK" && has "size 1/40 lines" && [ "$(dget "$F" 'len(d["tickets"])')" = 1 ] \
  && ok "a fork's run (--begin) is drift-measured in its origin's ticket, which stays when the fork is joined and removed" || { bad "joined fork rc=$RC"; tail -2 "$T/out.txt"; }
fi

if sel K; then
echo "== drift against the stored --estimate ETA; ## Passes edits keep the APPROVE; --report closes the plan"
K="$T/k"; mkdir -p "$K" && ( cd "$K" && git init -q
  printf 'x = 1\n' > a.py; git add -A && git commit -qm init
  { printf '# Plan\nTier: M\nSize: ~400 lines\nETA: 600 min\n\n'; phase 1 '' 'true'; printf '\n## Passes\nPhase 1 deepseek-flash\n'; } > PLAN_K.md ) \
  || setup_failed "the repository"
approve PLAN_K.md "$K"
krun(){ FAKE_ACTIONS=true $DP 1 --plan PLAN_K.md --via qwen --model fake/m --no-baseline --repo "$K" > "$T/out.txt" 2>&1; }
kbegin(){ $DP --begin 1 --label implementer --plan PLAN_K.md --repo "$K" "$@" > "$T/out.txt" 2>&1; }
# the gated --begin starts the drift clock; it is aborted, and --report counts no aborted run, so the plan can be
# reported without a verdict
printf 'Phase 1 deepseek-flash 9 min\nETA: 29 min\n' >> "$K/PLAN_K.md"; kbegin --no-baseline; RC=$?; B=$(bid); [ $RC -eq 0 ] && $DP --abort last --repo "$K" > /dev/null 2>&1
[ $RC -eq 0 ] && [ -n "$B" ] && ok "an edit of ## Passes (filled by --estimate) keeps the APPROVE" || { bad "passes edit rc=$RC"; tail -2 "$T/out.txt"; }
dedit "$K" 'e["estimate"] = 10'
clock 960 0 "$K"; $DP --drift --plan PLAN_K.md --repo "$K" > /dev/null 2>&1; $DP --drift --plan PLAN_K.md --repo "$K" > "$T/out.txt" 2>&1
has "time 16/10 min" && has "DRIFT BLOCK" && ok "drift measures time against the stored estimate, not the plan's ETA: line; the estimate survives a save" \
  || { bad "estimate drift"; tail -2 "$T/out.txt"; }
el(){ dget "$K" 'e["elapsed"]'; }
$DP --report --plan PLAN_K.md --repo "$K" > "$T/rep.txt" 2>&1 || setup_failed "--report" "$T/rep.txt"
E0=$(el); krun; RC=$?; kbegin; RCB=$?
$DP --drift --plan PLAN_K.md --repo "$K" > "$T/d.txt" 2>&1; E1=$(el)
[ $RC -eq 10 ] && [ $RCB -eq 10 ] && grep -q "DRIFT OFF" "$T/d.txt" && [ "$E0" = "$E1" ] && ok "after --report the plan refuses new runs and --begin (exit 10); its drift clock stays stopped" \
  || { bad "reported plan: run rc=$RC, --begin rc=$RCB, elapsed $E0 -> $E1"; cat "$T/d.txt"; [ $RCB -eq 0 ] && $DP --abort last --repo "$K" > /dev/null 2>&1; }
fi

if sel P; then
echo "== --report waits for the plan's runs; an edited reported plan is closed (exit 10, not 11)"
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
[ "$(dget "$V" 'bool(e.get("closed"))')" = True ] && [ "$(dget "$V" '"reports" in d or "verdicts" in d')" = False ] \
  && ok "the closure is recorded on the plan's ticket; no repo-wide verdicts or reports key is written" || bad "closure record: $(python3 -I -c 'import json,sys; print(list(json.load(open(sys.argv[1]))))' "$V/.git/concord/drift.json")"
perl -pi -e 's/grep -q 2 a.py/grep -q 3 a.py/' "$V/PLAN_V.md"; vbegin 1; RC=$?; [ $RC -eq 0 ] && vabort
[ $RC -eq 10 ] && ok "editing the reported plan, then --begin: refused with exit 10 (the plan is closed), not 11" || bad "edited reported plan: --begin rc=$RC"
fi

if sel S; then
echo "== --report closes the plan only if no run registered since its scan of the runs (a git shim pauses it between)"
mkv vs; approve PLAN_V.md "$V"
REALGIT=$(command -v git); mkdir -p "$T/gshim"
cat > "$T/gshim/git" <<G
#!/bin/sh
case "\$*" in *--numstat*) : > "$T/paused"; while [ ! -e "$T/go" ]; do sleep 0.05; done;; esac
exec "$REALGIT" "\$@"
G
chmod +x "$T/gshim/git"; rm -f "$T/paused" "$T/go"
REPV="$V/.git/concord/reports/REPORT_V-$(tid8 "$V" PLAN_V.md).md"
PATH="$T/gshim:$PATH" $DP --report --plan PLAN_V.md --repo "$V" > "$T/rep.txt" 2>&1 & PR=$!
i=0; until [ -e "$T/paused" ] || [ $i -ge 400 ]; do sleep 0.05; i=$((i+1)); done
[ -e "$T/paused" ] || { echo "setup failed: --report never reached its git diff"; touch "$T/go"; wait $PR; cat "$T/rep.txt"; exit 1; }
vbegin 1; RCB=$?
touch "$T/go"; wait $PR; RCR=$?
[ $RCB -eq 0 ] && [ $RCR -eq 2 ] && [ ! -e "$REPV" ] && grep -q "is open" "$T/rep.txt" \
  && ok "a phase begun after --report's scan keeps the plan open: --report refuses, names the run, closes nothing" \
  || bad "report raced by --begin: begin rc=$RCB, report rc=$RCR, report written=$([ -e "$REPV" ] && echo yes || echo no): $(tail -2 "$T/rep.txt")"
vabort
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
echo "== the drift hook starts Python only in a repository that has a drift.json"
mkdir -p "$T/pybin"
cat > "$T/pybin/python3" <<'P'
#!/bin/sh
echo "$*" >> "$T/py_calls"; cat >> "$T/py_in"
P
chmod +x "$T/pybin/python3"
hk(){ rm -f "$T/py_calls" "$T/py_in"; printf '{"session_id": "s1", "cwd": "%s", "hook_event_name": "PostToolUse"}' "$1" | PATH="$T/pybin:$PATH" sh "$T/concord/drift_hook.sh" > "$T/out.txt" 2>&1; RC=$?; }
NODRIFT="$T/nodrift"; mkdir -p "$NODRIFT" && ( cd "$NODRIFT" && git init -q && printf 'x\n' > a.py && git add -A && git commit -qm init )
if [ -f "$T/concord/drift_hook.sh" ]; then
  hk "$D"; RC1=$RC; P1=$(cat "$T/py_calls" 2>/dev/null); IN1=$(cat "$T/py_in" 2>/dev/null)
  hk "$NODRIFT"; RC2=$RC; P2=$(cat "$T/py_calls" 2>/dev/null)
  hk "$T"; RC3=$RC; P3=$(cat "$T/py_calls" 2>/dev/null)
  [ $RC1 -eq 0 ] && case "$P1" in *concord.py*--drift-hook*) true;; *) false;; esac && case "$IN1" in *"$D"*) true;; *) false;; esac \
    && ok "in a repository with a drift.json the hook runs concord.py --drift-hook with the hook input" || bad "hook with drift.json: rc=$RC1 calls='$P1' input='$IN1'"
  [ $RC2 -eq 0 ] && [ $RC3 -eq 0 ] && [ -z "$P2" ] && [ -z "$P3" ] && ok "in a repository without a drift.json, and outside a repository, the hook starts no Python" \
    || bad "hook without drift.json: rc=$RC2/$RC3 calls='$P2' / '$P3'"
  rm -f "$T/py_calls" "$T/py_in"; printf '{"session_id": "s1", "cwd": "%s", "tool_input": {"cwd": "%s"}, "hook_event_name": "PostToolUse"}' "$D" "$NODRIFT" | PATH="$T/pybin:$PATH" sh "$T/concord/drift_hook.sh" > "$T/out.txt" 2>&1; RC4=$?
  case "$(cat "$T/py_calls" 2>/dev/null)" in *concord.py*--drift-hook*) PY4=1;; *) PY4=0;; esac
  [ $RC4 -eq 0 ] && [ $PY4 -eq 1 ] && ok "the hook takes the first cwd key, not a cwd nested in tool_input" || bad "nested tool_input.cwd: rc=$RC4 python started=$PY4"
else bad "concord/drift_hook.sh does not exist"; bad "concord/drift_hook.sh does not exist (no-drift.json case)"; fi
printf '# Plan\nTier: normal\n## Phase 1 - x\nFiles: a.py\n' > "$NODRIFT/PLAN_T.md"
$DP --phases --plan PLAN_T.md --repo "$NODRIFT" > "$T/out.txt" 2>&1; RCS=$?
$DP --drift --plan PLAN_T.md --repo "$NODRIFT" >> "$T/out.txt" 2>&1; RCS="$RCS $?"
$DP --show last --repo "$NODRIFT" >> "$T/out.txt" 2>&1; RCS="$RCS $?"
printf '{"cwd": "%s"}' "$NODRIFT" | $DP --drift-hook >> "$T/out.txt" 2>&1; RCS="$RCS $?"
[ "$RCS" = "11 0 2 0" ] && ! has Traceback && [ -z "$(ls "$NODRIFT/.git" | grep concord)" ] \
  && ok "--phases, --drift, --show and --drift-hook write nothing into a repository with no Concord records" \
  || { bad "a reading command in a plain repository: exit codes '$RCS', in .git: $(ls "$NODRIFT/.git" | grep concord | tr '\n' ' ')"; cat "$T/out.txt"; }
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
