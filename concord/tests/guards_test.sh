#!/bin/bash
# concord.py guards: the plan-verifier gate (the verifier's read, the hash its approval binds to, who may lift it), an
# open --begin run holding its files, the plugin agent names (concord:<name>) in the packet hint, --review-record
# --reviewer and --begin --label, the drift brakes, the drift hook and a reported plan. No network: fake qwen executor.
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
# Each section builds its own repositories (H, X and N share the plan of the main repository), so any set of sections
# runs alone; run_all.sh starts the suite in parts this way.
# Run: bash ~/.claude/concord/tests/guards_test.sh [V|R|H|X|N|D|K|P|S|U|C]...   (no letter = every section; letters may
# be one word or separate words; exit 0 = every selected check passed). --sections prints the section letters and
# exits; an unknown letter exits 2.
set -u
SECTIONS="V R H X N D K P S U C"
[ "${1:-}" = --sections ] && { echo "$SECTIONS"; exit 0; }
SEL="${*:-$SECTIONS}"
for s in $(printf '%s' "$SEL" | tr -d ' ' | sed 's/./& /g'); do
  case " $SECTIONS " in *" $s "*) ;; *) echo "guards_test.sh: unknown section '$s' (sections: $SECTIONS)" >&2; exit 2;; esac
done
SRC="$(cd "$(dirname "$0")/.." && pwd -P)"
T="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/guards-test.XXXXXX")" && pwd -P)"; export T
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/concord" "$T/home/.claude"
bash "$SRC/tests/copy_concord.sh" "$T/concord" drift_hook.sh
cat > "$T/bin/qwen" <<'Q'
#!/bin/sh
echo ran >> "$T/qwen_calls"
sh -c "${FAKE_ACTIONS:-true}"; exit 0
Q
chmod +x "$T/bin/qwen"
# Prefer the developer dir's real git/python3 over the /usr/bin xcrun shims (they print cache errors in the sandbox).
XDEV="$(xcode-select -p 2>/dev/null)"; [ -n "$XDEV" ] && [ -x "$XDEV/usr/bin/git" ] && [ -x "$XDEV/usr/bin/python3" ] && export PATH="$XDEV/usr/bin:$PATH"
export PATH="$T/bin:$PATH" HOME="$T/home"
DP="python3 $T/concord/concord.py"
R="$T/repo"; RUNS="$R/.git/concord"
. "$(dirname "$0")/lib.sh"
pass=0; fail=0
ok(){ pass=$((pass+1)); echo "  ok   $1"; }
bad(){ fail=$((fail+1)); echo "  FAIL $1"; }
sel(){ case "$SEL" in *$1*) return 0;; esac; return 1; }
has(){ grep -F -- "$1" "$T/out.txt" > /dev/null; }
calls(){ [ -f "$T/qwen_calls" ] && wc -l < "$T/qwen_calls" | tr -d ' ' || echo 0; }
rid(){ sed -n 's/^DELEGATE RESULT \([^ ]*\).*/\1/p' "$T/out.txt" | head -1; }
bid(){ sed -n 's/.*concord.py --end \([^ ]*\).*/\1/p' "$T/out.txt" | head -1; }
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
printf 'REVIEW-JSON\n{"findings": [], "clauses": [], "tests": [], "verdict": "CLEAN"}\nEND-REVIEW-JSON\n' > "$T/clean.txt"
phase(){ printf '## Phase %s - p%s\nExecutor: deepseek-flash\n%bFiles: %s\nAcceptance:\n- `%s`\n' "$1" "$1" "$2" "${4:-a.py}" "$3"; }
mkdir -p "$R" && ( cd "$R" && git init -q -b main && git config user.email t@t && git config user.name t
  printf 'x = 1\n' > a.py; printf '.claude/\n' > .gitignore; git add -A && git commit -qm init
  { echo '# Plan'; phase 1 '' 'grep -q 2 a.py'; phase 2 '' 'grep -q 2 a.py'; phase 3 'Risk: medium\n' 'grep -q 2 a.py'
    phase 5 'Risk: low\n' 'grep -q 2 a.py'; } > PLAN_G.md ) || { echo "setup failed"; exit 1; }
approve PLAN_G.md "$R" || exit 1

# vtext FILE TEXT: write PLAN_V.md to FILE: a Tier: plan, an Open questions section, TEXT, then phase 1
vtext(){ { printf '# Plan\nTier: M\nSize: ~4 lines\nETA: 10 min\n\n## Open questions\n- Q1 none\n%b\n' "${2:-}"; phase 1 '' 'grep -q 2 a.py'; } > "$1"; }
# mkv NAME TEXT: repo $T/NAME (V) holding PLAN_V.md (vtext)
# The repo is a copy of one template repository (a.py and b.py committed on main, built at the first call; no Concord
# state, so each copy gets its own checkout id); NAME must be new.
mkv(){ V="$T/$1"; [ ! -e "$V" ] || { echo "setup failed: $1 exists"; exit 1; }
  [ -d "$T/vtpl" ] || { mkdir -p "$T/vtpl" && ( cd "$T/vtpl" && git init -q -b main && git config user.email t@t && git config user.name t
    printf 'x = 1\n' > a.py; printf 'y = 1\n' > b.py; git add -A && git commit -qm init ); } || { echo "setup failed: template repository"; exit 1; }
  cp -R "$T/vtpl" "$V" && vtext "$V/PLAN_V.md" "${2:-}" || { echo "setup failed: $1"; exit 1; }; }
# edhash FILE OLD NEW [FILE OLD NEW]...: per FILE, "changes" or "keeps": whether replacing OLD by NEW changes the
# plan-verifier hash of its text (verified_hash, as lib.sh's vhash computes it; one Python start for every FILE);
# "missing" when OLD is not in the file exactly once
edhash(){ python3 -I -B - "$T/concord/concord.py" "$@" <<'PY'
import importlib.util, sys
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("d", sys.argv[1]); d = importlib.util.module_from_spec(spec); spec.loader.exec_module(d)
rows = sys.argv[2:]
for path, old, new in zip(rows[0::3], rows[1::3], rows[2::3]):
    text = open(path, errors="replace").read()
    print("missing" if text.count(old) != 1 else
          "changes" if d.verified_hash(text) != d.verified_hash(text.replace(old, new)) else "keeps")
PY
}
P2='\n### Phase 2 - second\nExecutor: deepseek-flash\nFiles: b.py\nAcceptance:\n- `grep -q 2 b.py`\n'
vrun(){ FAKE_ACTIONS=true $DP "${1:-1}" --plan PLAN_V.md --via qwen --model fake/m --no-baseline --repo "$V" > "$T/out.txt" 2>&1; }
vbegin(){ local ph=$1; shift; $DP --begin "$ph" --label implementer --plan PLAN_V.md "$@" --repo "$V" > "$T/out.txt" 2>&1; }
vabort(){ $DP --abort last --repo "$V" > /dev/null 2>&1; }
vverdict(){ printf 'VERDICT: APPROVE\nPLAN-HASH: %s\n' "$1" > "$T/v.txt"; $DP --plan-verdict "$T/v.txt" --plan PLAN_V.md --repo "$V" > "$T/out.txt" 2>&1; }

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
mkv v3s; approve PLAN_V.md "$V" || exit 1; HV=$(vhash "$V/PLAN_V.md")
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
approve PLAN_V.md "$V" || exit 1; vbegin 2 --no-baseline; RC=$?; [ $RC -eq 0 ] && vabort
perl -pi -e 's/grep -q 2 b.py/grep -q 7 b.py/' "$V/PLAN_V.md"; vbegin 2; RC2=$?; [ $RC2 -eq 0 ] && vabort
[ $RC -eq 0 ] && [ $RC2 -eq 11 ] && ok "a ### phase under ## Handoff is part of the approved text (edited: --begin exits 11)" || bad "phase under Handoff: rc=$RC then $RC2"
vrun 2; RC3=$?
[ $RC -eq 0 ] && [ $RC3 -eq 11 ] && ok "editing a phase's acceptance after the APPROVE is refused for an executor run too (exit 11)" || bad "acceptance edit after APPROVE, executor run: rc=$RC then $RC3"
# The other boundaries of the approved text, each read through the plan-verifier hash of its own PLAN_V.md: an APPROVE
# binds that hash and the gate compares it with the plan's, so an edit that changes it makes --begin and a run exit 11
# (v5 above) and one that keeps it leaves the gate open (R: edits outside the approval still open --begin).
# vshape NAME TEXT OLD NEW changes|keeps MESSAGE: the plan that mkv writes for TEXT, the edit OLD -> NEW after the
# APPROVE, and whether that edit must change the hash
SHAPES=(); WANT=(); MSGS=(); mkdir -p "$T/shapes"
vshape(){ vtext "$T/shapes/$1.md" "$2"; SHAPES+=("$T/shapes/$1.md" "$3" "$4"); WANT+=("$5"); MSGS+=("$6"); }
HC="the plan-verifier hash an APPROVE binds changes"
vshape v6 "$P2" 'grep -q 2 b.py' 'grep -q 7 b.py' changes "a ### phase inside ## Open questions is part of the approved text (edited: $HC)"
# S41: only the exact headings Open questions, Handoff and Passes are skipped; a longer heading is approved text
vshape v10 "\n## Handoff contract\nthe executor returns exit code 2 on refusal\n" 'exit code 2' 'exit code 3' changes \
  "a line under ## Handoff contract is approved text (edited after the APPROVE: $HC)"
vshape v11 "\n## Handoff\nnotes for the executor: marker\n" marker 'other words' keeps \
  "the prose under ## Handoff can still be edited after the APPROVE (the plan-verifier hash it binds stays)"
# a skipped section ends at the next ATX heading of level 1 or 2 (up to three leading spaces), not only at a line that starts with `## `
vshape v13 "\n## Handoff\nnotes for the executor\n# Interfaces\nthe executor returns exit code 2 on refusal\n" 'exit code 2' 'exit code 3' changes \
  "a line under a heading that follows ## Handoff (v13: # Interfaces) is approved text (edited after the APPROVE: $HC)"
vshape v14 "\n## Handoff\nnotes for the executor\n   ## Interfaces\nthe executor returns exit code 2 on refusal\n" 'exit code 2' 'exit code 3' changes \
  "a line under a heading that follows ## Handoff (v14:    ## Interfaces) is approved text (edited after the APPROVE: $HC)"
# a code fence never hides a heading from the approval (a fence opened under ## Handoff and closed by a later block's
# closing line still lets ## Design end the skip), and a heading inside a closed fence never starts a skipped section
vshape v15 '\n## Handoff\n```\nnotes\n## Design\nthe executor returns exit code 2 on refusal\n```text\ndiagram\n```\n' 'exit code 2' 'exit code 3' changes \
  "a fence opened under ## Handoff hides no later heading (an edit under ## Design: $HC)"
vshape v16 '\n### Phase 2 - second\nExecutor: deepseek-flash\nSteps:\n```md\n## Handoff\n```\nFiles: b.py\nAcceptance:\n- `grep -q 2 b.py`\n' 'grep -q 2 b.py' 'grep -q 3 b.py' changes \
  "a fenced ## Handoff line inside a phase hides none of the phase (an edited acceptance command: $HC)"
# once a phase starts, a skip heading inside it hides nothing: the phase's lines, as the dispatcher cuts the phase, stay
# approved text (v17: ## Handoff inside a level-1 phase; v18: an indented ## Handoff, which does not end a ### phase)
vshape v17 '\n# Phase 2 - second\nExecutor: deepseek-flash\nFiles: b.py\n## Handoff\nnotes for the executor\nAcceptance:\n- `grep -q 2 b.py`\n' 'grep -q 2 b.py' 'grep -q 3 b.py' changes \
  "a ## Handoff inside a phase hides none of the phase (v17: an edited acceptance command below it: $HC)"
vshape v18 '\n### Phase 2 - second\nExecutor: deepseek-flash\nFiles: b.py\n   ## Handoff\nnotes for the executor\nAcceptance:\n- `grep -q 2 b.py`\n' 'grep -q 2 b.py' 'grep -q 3 b.py' changes \
  "a ## Handoff inside a phase hides none of the phase (v18: an edited acceptance command below it: $HC)"
GOT=($(edhash "${SHAPES[@]}"))
for i in "${!WANT[@]}"; do
  [ "${GOT[$i]:-none}" = "${WANT[$i]}" ] && ok "${MSGS[$i]}" || bad "${MSGS[$i]}: no, the edit ${GOT[$i]:-(no answer)} the hash (expected: ${WANT[$i]})"
done
mkv v7; { printf '# Plan\nSize: ~4 lines\n\n'; phase 1 '' 'grep -q 2 a.py'; } > "$V/PLAN_V.md"
vbegin 1; RC=$?; [ $RC -eq 0 ] && vabort
approve PLAN_V.md "$V" || exit 1; vbegin 1 --no-baseline; RC2=$?; [ $RC2 -eq 0 ] && vabort
[ $RC -eq 11 ] && [ $RC2 -eq 0 ] && ok "a plan with no Tier: line needs an APPROVE (exit 11, then 0 once approved)" || bad "plan without Tier:: rc=$RC then $RC2"
mkv v8; vbegin 1 --user-approved "go on after the drift"; RC=$?; [ $RC -eq 0 ] && vabort
[ $RC -eq 11 ] && ok "no owner words open the verifier gate: --begin --user-approved on an unverified plan exits 11" || bad "--user-approved on an unverified plan: rc=$RC"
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
approve PLAN_V.md "$V" || exit 1
perl -pi -e 's/marker-h/changed words/; s/Phase 1 p 1 min/Phase 1 p 9 min/; s/Q1 none/Q1 settled/' "$V/PLAN_V.md"; vbegin 1 --no-baseline; RC=$?; [ $RC -eq 0 ] && vabort
[ $RC -eq 0 ] && ok "after the APPROVE, edits of the template's Handoff prose, of Passes and of Open questions still open --begin" \
  || bad "edits outside the approval: --begin rc=$RC (template heading: $HO)"
# A run records the revision it ran under; its snapshot is that revision's text, not the plan on disk.
mkv vb "\n## Passes\nPhase 1 p 1 min\n"; approve PLAN_V.md "$V" || exit 1; HV=$(vhash "$V/PLAN_V.md")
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
mkv vc; approve PLAN_V.md "$V" || exit 1; vbegin 1 --no-baseline && vabort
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
mkv vf; approve PLAN_V.md "$V" || exit 1
perl -pi -e 's/^Files: a.py$/Files: a.py, b.py/' "$V/PLAN_V.md"; approve PLAN_V.md "$V" || exit 1
perl -pi -e 's/^Files: a.py, b.py$/Files: a.py/' "$V/PLAN_V.md"; vbegin 1 --no-baseline; RC=$?; [ $RC -eq 0 ] && vabort
printf 'y = 2\n' > "$V/b.py"; $DP --drift --plan PLAN_V.md --repo "$V" > "$T/out.txt" 2>&1
[ $RC -eq 0 ] && has "changed outside Files: b.py" && ok "a plan put back to an earlier approved revision opens --begin under it, and drift reads that revision's Files" \
  || { bad "reverted plan: --begin rc=$RC; drift read another revision"; tail -2 "$T/out.txt"; }
# The drift hook ticks each ticket of a checkout on its own: a ticket whose plan file is gone stops no other.
mkv vg; ( cd "$V" && sed 's/ - p1/ - other/; s/^Files: a.py$/Files: z.py/' PLAN_V.md > PLAN_Z.md && git add PLAN_V.md PLAN_Z.md && git commit -qm plans )
approve PLAN_V.md "$V" || exit 1; approve PLAN_Z.md "$V" || exit 1
for PL in PLAN_V.md PLAN_Z.md; do $DP --begin 1 --label implementer --plan $PL --no-baseline --repo "$V" > /dev/null 2>&1 && vabort; done
git -C "$V" rm -q PLAN_Z.md; printf '# 1\n# 2\n# 3\n# 4\n# 5\n' >> "$V/a.py"
printf '{"cwd": "%s"}' "$V" | $DP --drift-hook > "$T/out.txt" 2>&1
has '"hookEventName": "PostToolUse"' && has "PLAN_V.md" && ok "the drift hook still reports a ticket's level change when another ticket's plan file is gone" \
  || { bad "the drift hook stopped at a missing plan file"; cat "$T/out.txt"; }
fi

if sel H; then
echo "== an open --begin run holds its files"
$DP --begin 1 --label implementer --plan PLAN_G.md --no-baseline --repo "$R" > "$T/out.txt" 2>&1; RC=$?; B1=$(bid)
[ $RC -eq 0 ] && [ -n "$B1" ] || { echo "setup failed: --begin"; cat "$T/out.txt"; exit 1; }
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
[ -n "$BA" ] || { echo "setup failed: --begin"; cat "$T/out.txt"; exit 1; }
# The run is marked aborted while this checkout's lock still holds it: what an --abort in another checkout leaves when
# the run's own checkout was missing then (it can release only its own checkout's lock). The lock-holder test of --end
# passes here, so only the aborted-run guard can refuse; its own refusal is run_lifecycle_test.sh D's.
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
run 3 PLAN_G.md; P=$(rid); [ -n "$P" ] || { echo "setup failed: run 3"; cat "$T/out.txt"; exit 1; }
$DP --review "$P" --packet --repo "$R" > "$T/out.txt" 2>&1
has "next: spawn the reviewer-opus55 agent, by the name the Concord rules in CLAUDE.md give it, with prompt" && ! has "concord:reviewer" \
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
D="$T/d"; mkdir -p "$D" && ( cd "$D" && git init -q -b main && git config user.email t@t && git config user.name t
  printf 'x = 1\n' > a.py; git add -A && git commit -qm init
  { printf '# Plan\nTier: M\nSize: ~4 lines\nETA: 10 min\n\n## Open questions\n- Q1 none\n\n'; phase 1 '' 'grep -q 2 a.py'; } > PLAN_D.md ) \
  || { echo "setup failed"; exit 1; }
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
FT="$T/ft"; mkdir -p "$FT" && ( cd "$FT" && git init -q -b main && git config user.email t@t && git config user.name t
  printf 'x = 1\n' > a.py; git add -A && git commit -qm init
  printf '# Plan\nTier: M\nSize: ~40 lines\nETA: 60 min\n\n## Phase 1 - p1\nExecutor: deepseek-flash\nFiles: a.py\nFollow-through: docs/**\nAcceptance:\n- `true`\n' > PLAN_FT.md ) \
  || { echo "setup failed"; exit 1; }
approve PLAN_FT.md "$FT" || exit 1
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

E="$T/e"; mkdir -p "$E" && ( cd "$E" && git init -q -b main && git config user.email t@t && git config user.name t
  printf 'x = 1\n' > café.py; git add -A && git commit -qm init
  printf '# Plan\nTier: L\nSize: ~1,200 lines\nETA: 10 min\n\n### Phase 1 - p\nExecutor: deepseek-flash\nFiles: café.py\nAcceptance:\n- `true`\n' > PLAN_E.md ) \
  || { echo "setup failed"; exit 1; }
approve PLAN_E.md "$E" || exit 1
$DP --begin 1 --label implementer --plan PLAN_E.md --no-baseline --repo "$E" > "$T/out.txt" 2>&1 && $DP --abort last --repo "$E" > /dev/null 2>&1 \
  || { echo "setup failed: --begin of PLAN_E"; cat "$T/out.txt"; exit 1; }
printf 'y = 2\n' >> "$E/café.py"; $DP --drift --plan PLAN_E.md --repo "$E" > "$T/out.txt" 2>&1
has "DRIFT OK" && has "size 1/1200 lines" && has "every changed file is in Files" \
  && ok "### Phase heads, a non-ASCII path and Size: ~1,200 are read right" || { bad "heads, path, size"; tail -2 "$T/out.txt"; }
( cd "$E" && git commit -qam ticket && git checkout -qb up HEAD~1 && printf 'z = 1\n' > c.py && git add c.py \
  && git commit -qm upstream && git checkout -q main && git merge -q --no-edit up ) > /dev/null 2>&1
$DP --drift --plan PLAN_E.md --repo "$E" > "$T/out.txt" 2>&1
has "size 1/1200 lines" && has "every changed file is in Files" \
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

F="$T/f"; mkdir -p "$F" && ( cd "$F" && git init -q -b main && git config user.email t@t && git config user.name t
  printf 'x = 1\n' > a.py; git add -A && git commit -qm init
  { printf '# Plan\nTier: M\nSize: ~40 lines\nETA: 10 min\n\n'; phase 1 '' 'true'; } > PLAN_F.md ) || { echo "setup failed"; exit 1; }
approve PLAN_F.md "$F" || exit 1
python3 "$T/concord/wt.py" fork TF 1 --repo "$F" > /dev/null 2>&1; FF="$F/.claude/worktrees/TF-p1"
$DP --begin 1 --label implementer --plan PLAN_F.md --no-baseline --repo "$FF" > "$T/out.txt" 2>&1 && $DP --abort last --repo "$FF" > /dev/null 2>&1 \
  || { echo "setup failed: --begin in the fork"; cat "$T/out.txt"; exit 1; }
printf 'y = 2\n' >> "$F/a.py"; git -C "$F" worktree remove --force "$FF"      # wt.py join: patch applied, fork removed
$DP --drift --plan PLAN_F.md --repo "$F" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && has "DRIFT OK" && has "size 1/40 lines" && [ "$(dget "$F" 'len(d["tickets"])')" = 1 ] \
  && ok "a fork's run (--begin) is drift-measured in its origin's ticket, which stays when the fork is joined and removed" || { bad "joined fork rc=$RC"; tail -2 "$T/out.txt"; }
fi

if sel K; then
echo "== drift against the stored --estimate ETA; ## Passes edits keep the APPROVE; --report closes the plan"
K="$T/k"; mkdir -p "$K" && ( cd "$K" && git init -q -b main && git config user.email t@t && git config user.name t
  printf 'x = 1\n' > a.py; git add -A && git commit -qm init
  { printf '# Plan\nTier: M\nSize: ~400 lines\nETA: 600 min\n\n'; phase 1 '' 'true'; printf '\n## Passes\nPhase 1 deepseek-flash\n'; } > PLAN_K.md ) \
  || { echo "setup failed"; exit 1; }
approve PLAN_K.md "$K" || exit 1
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
$DP --report --plan PLAN_K.md --repo "$K" > "$T/rep.txt" 2>&1 || { echo "setup failed: --report"; cat "$T/rep.txt"; exit 1; }
E0=$(el); krun; RC=$?; kbegin; RCB=$?
$DP --drift --plan PLAN_K.md --repo "$K" > "$T/d.txt" 2>&1; E1=$(el)
[ $RC -eq 10 ] && [ $RCB -eq 10 ] && grep -q "DRIFT OFF" "$T/d.txt" && [ "$E0" = "$E1" ] && ok "after --report the plan refuses new runs and --begin (exit 10); its drift clock stays stopped" \
  || { bad "reported plan: run rc=$RC, --begin rc=$RCB, elapsed $E0 -> $E1"; cat "$T/d.txt"; [ $RCB -eq 0 ] && $DP --abort last --repo "$K" > /dev/null 2>&1; }
fi

if sel P; then
echo "== --report waits for the plan's runs; an edited reported plan is closed (exit 10, not 11)"
mkv v12; approve PLAN_V.md "$V" || exit 1
vbegin 1; RC=$?; B=$(bid)
[ $RC -eq 0 ] && [ -n "$B" ] || { echo "setup failed: --begin of the plan to be reported"; cat "$T/out.txt"; exit 1; }
printf 'x = 2\n' > "$V/a.py"
REPV="$V/.git/concord/reports/REPORT_V-$(tid8 "$V" PLAN_V.md).md"
$DP --report --plan PLAN_V.md --repo "$V" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 2 ] && has "$B" && [ ! -e "$REPV" ] && ok "--report while a run of the plan is open is refused (exit 2), names the run and writes no report" \
  || bad "report beside an open run: rc=$RC, report written=$([ -e "$REPV" ] && echo yes || echo no): $(tail -2 "$T/out.txt")"
$DP --end "$B" --repo "$V" > "$T/out.txt" 2>&1 || { echo "setup failed: --end"; cat "$T/out.txt"; exit 1; }
rm -f "$REPV"
$DP --report --plan PLAN_V.md --repo "$V" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 2 ] && has "$B" && [ ! -e "$REPV" ] && ok "--report for a run that ended with no verdict is refused (exit 2) and names the run" \
  || bad "report of a run with no verdict: rc=$RC, report written=$([ -e "$REPV" ] && echo yes || echo no): $(tail -2 "$T/out.txt")"
$DP --verdict "$B" PASS --repo "$V" > "$T/out.txt" 2>&1 || { echo "setup failed: PASS of the ended run"; cat "$T/out.txt"; exit 1; }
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
mkv vs; approve PLAN_V.md "$V" || exit 1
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
mkv vu; approve PLAN_V.md "$V" || exit 1
TORN="$(date +%Y%m%d-%H%M%S)-implementer-p1"; mkdir -p "$V/.git/concord/$TORN"; printf '{"run_id": "%s", "plan": "PLAN_V.md", "sta' "$TORN" > "$V/.git/concord/$TORN/state.json"
REPV="$V/.git/concord/reports/REPORT_V-$(tid8 "$V" PLAN_V.md).md"; $DP --report --plan PLAN_V.md --repo "$V" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 2 ] && has "$TORN" && [ ! -e "$REPV" ] && ok "--report with a run folder whose state.json is unreadable is refused (exit 2), names the run and writes no report" \
  || bad "report beside an unreadable state.json: rc=$RC, report written=$([ -e "$REPV" ] && echo yes || echo no): $(tail -2 "$T/out.txt")"
rm -rf "$V/.git/concord/$TORN"
fi

if sel C; then
echo "== --verdict measures the run's own checkout (a run of a fork resolves by id from the shared runs root)"
mkv vt; approve PLAN_V.md "$V" || exit 1
W="$T/vtwt"; ( cd "$V" && git worktree add -q -b vt "$W" ) && cp "$V/PLAN_V.md" "$W/" || { echo "setup failed: worktree of vt"; exit 1; }
approve PLAN_V.md "$W" || exit 1
FAKE_ACTIONS="echo 'x = 2' >> a.py" $DP 1 --plan PLAN_V.md --via qwen --model fake/m --no-baseline --repo "$W" > "$T/out.txt" 2>&1; RC=$?; WR=$(rid)
[ $RC -eq 0 ] && [ -n "$WR" ] || { echo "setup failed: run in the second checkout"; cat "$T/out.txt"; exit 1; }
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
NODRIFT="$T/nodrift"; mkdir -p "$NODRIFT" && ( cd "$NODRIFT" && git init -q -b main && git config user.email t@t && git config user.name t && printf 'x\n' > a.py && git add -A && git commit -qm init )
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

echo "passed $pass, failed $fail"
[ $fail -eq 0 ]
