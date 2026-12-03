#!/bin/bash
# What a reviewer is given and what the answer counts for: the repository's notes reach every review; a `Risk floor
# <tier>: <globs>` line of the notes raises the review tier of a phase or PR whose change touches a matching non-test
# file; a phase packet judges the phase the run followed and anchors findings to its own diff; a review of a low-tier
# phase judges only BLOCKER and HIGH findings and keeps a MEDIUM as a note; Baseline: skip lowers no review tier;
# --review-record --tokens stores the reviewer's token count. No network: fake qwen and gh.
# Run: bash ~/.claude/concord/tests/reviewfocus_test.sh   (exit 0 = all passed).
. "$(dirname "$0")/lib.sh"; fixture
. "$SRC/tests/lib_pr.sh"; NOTES="$T/concord/repo-notes/clone.md"; PLAN=.claude/PLAN_F.md; MARK="FAILURE-MARKER-7f3a"
origin 'mkdir sec lib other; printf "x = 1\n" | tee a.py lib/m.py other/o.py > sec/key.py'
git -C "$R" config diff.renames true
newpr 9 a.py 'x = 3' sec/key.py 'k = 9'; newpr 11 'mkdir moved; git mv sec/key.py moved/key.py'
# the notes hold a byte that is not UTF-8, as an editor can leave one
printf '# clone: binding facts\n- %s\n- stray \377 byte\n- Risk floor high: sec/*\n' "$MARK" > "$NOTES"
phase(){ printf '## Phase %s - p%s\nExecutor: deepseek-flash\nRisk: %s\nFiles: %s\nAcceptance:\n- `%s`\n' "$1" "$1" "$2" "$3" "${4:-true}"; }
mkdir "$R/.claude"; { echo '# Plan'; phase 1 medium 'sec/key.py, a.py'; phase 2 low lib/m.py; phase 3 medium 'lib/m.py, other/o.py' 'echo FIRST-ACCEPTANCE'
  phase 4 $'high\nBaseline: skip' lib/m.py; } > "$R/$PLAN"
approve "$PLAN" "$R"
# run PHASE ACTIONS: one fake executor run; ACTIONS is the shell the fake executor runs in the repo
run(){ FAKE_ACTIONS="$2" $DP "$1" --plan "$PLAN" --via qwen --model fake/m --no-baseline --repo "$R" > "$T/out.txt" 2>&1
  grep -q '^DELEGATE RESULT' "$T/out.txt" || setup_failed "the run of phase $1 did not start" "$T/out.txt"; }
review(){ $DP --review "$1" --via qwen --model fake/m --repo "$R" > "$T/out.txt" 2>&1; }
packet(){ $DP --review "$@" --packet --repo "$R" > "$T/out.txt" 2>&1; }
prpacket(){ $DP --review-pr "$@" --packet --repo "$R" > "$T/out.txt" 2>&1; }
clean(){ git -C "$R" checkout -q -- lib other; }
last(){ mj "$RUNS/$1/meta.json" "m['reviews'][-1].get('$2')"; }                             # RUN FIELD of its newest review
sevs(){ mj "$(ls "$RUNS"/ledger/PLAN_F-*.json)" "','.join(sorted(f['severity'] for f in m['findings'] if f.get('run') == '$1'))"; }

echo "== notes and risk floor"
run 1 "echo '# r' >> sec/key.py; echo '# r' >> a.py"; S=$(rid)
packet "$S" --files a.py; P1=$(pkt); cp "$T/out.txt" "$T/pk.txt"; review "$S"; P2="$RUNS/$(after REVIEW)/prompt.txt"; cp "$T/out.txt" "$T/rv.txt"
prpacket 9; P3=$(pkt); TIER9=$(mj "$(dirname "$P3")/meta.json" 'm["tier"]')
[ -f "$P1" ] && [ -f "$P3" ] && grep -qF "$MARK" "$P1" && grep -qF "$MARK" "$P2" && grep -qF "$MARK" "$P3" \
  && ok "the repository's notes are in the phase packet, the flash prompt and the PR packet, with a byte that is not UTF-8 in them" \
  || bad "notes missing: $(grep -lF "$MARK" "$P1" "$P2" "$P3" 2>&1)"
line "note: risk floor high" "sec/key.py" "$T/pk.txt" && line "note: risk floor high" "sec/key.py" "$T/rv.txt" \
  && [ "$(mj "$RUNS/$S/meta.json" 'm["review_gaps"]["need"]')" = high ] && line "next:" "reviewer-opus55" "$T/pk.txt" \
  && ok "a medium phase on a high-floor file: --packet --files a.py and --review name the floor, the run needs high, and the packet goes to reviewer-opus55" \
  || { bad "phase floor: need $(mj "$RUNS/$S/meta.json" 'm["review_gaps"]["need"]')"; tail -3 "$T/pk.txt"; tail -3 "$T/rv.txt"; }
unit "a floor raises the tier of a change to a matching file, a deletion included, and lowers none; test and generated files raise nothing; a byte-order mark, a stray byte or 5,000 characters before it do not hide it" \
  "$NOTES" "$R" <<'PY'
import sys
from pathlib import Path
from concordlib.tiers import TIER_NAME, required_tier_rank
notes, repo = map(Path, sys.argv[1:])
kept, pyc = notes.read_bytes(), "sec/__pycache__/k.pyc"
floors = b"- Risk floor high: sec/*, *.lock\n- Risk floor medium: docs/*\n- Risk floor extreme: a.py\n- Risk floor high:\n"
ROWS = [("high", "medium", {"changed": ["sec/key.py"]}), ("high", "low", {"created": ["uv.lock"]}),
        ("high", "medium", {"changed": ["a.py"], "deleted": ["sec/old.py"]}), ("medium", "low", {"changed": ["docs/x.md"]}),
        ("high", "high", {"changed": ["docs/x.md"]}), ("low", "low", {"changed": ["sec/key_test.py", "a.py"]}),
        ("medium", "medium", {"changed": ["a.py"], "created": [pyc], "generated": [pyc]})]
for before in (b"", b"\xef\xbb\xbf", b"stray \xff byte\n", b"- filler " + b"x" * 5000 + b"\n"):
    notes.write_bytes(before + floors)
    for want, risk, meta in ROWS:
        got = TIER_NAME[required_tier_rank(repo, dict(meta, risk=risk))]
        assert got == want, (before[:12], risk, meta, got)
notes.write_bytes(kept)
PY
git -C "$R" checkout -q -- sec a.py

echo "== PR floor"
[ "$TIER9" = high ] && ok "PR touching sec/key.py: tier raised to high and recorded" || bad "PR 9 tier '$TIER9'"
prpacket 9 --files a.py; P=$(pkt); $DP --pr-status 9 --repo "$R" > "$T/out.txt" 2>&1
[ "$(mj "$(dirname "$P")/meta.json" 'm["tier"]')" = medium ] && grep -qxF '  sec/key.py: needs high' "$T/out.txt" \
  && ok "--files a.py runs at a.py's needed tier (medium); the floor file keeps its own: --pr-status lists sec/key.py: needs high" \
  || { bad "PR floor with --files '$P'"; tail -3 "$T/out.txt"; }
prpacket 11; P=$(pkt)
[ "$(mj "$(dirname "$P")/meta.json" 'm["tier"]')" = high ] \
  && ok "PR renaming sec/key.py out of the floor path: tier still raised (rename source counts)" || { bad "PR rename dodged the floor '$P'"; tail -3 "$T/out.txt"; }

echo "== a review judges the phase the run followed"
run 3 "printf 'a = 1\\nb = 2\\nc = 3\\nd = 4\\ne = 5\\nf = 6\\ng = 7\\n' >> other/o.py"; V=$(rid)
sed -i.bak 's/FIRST-ACCEPTANCE/SECOND-ACCEPTANCE/' "$R/$PLAN"; packet "$V"; P1=$(pkt)
approve "$PLAN" "$R" 3; packet "$V"; P2=$(pkt); mv "$R/$PLAN.bak" "$R/$PLAN"
[ -f "$P1" ] && ! grep -q SECOND-ACCEPTANCE "$P1" && grep -q FIRST-ACCEPTANCE "$P2" && [ "$(grep -c SECOND-ACCEPTANCE "$P2")" = 1 ] \
  && sed -n '/^<<<REVISED-PHASE-/,/^<<<END-REVISED-PHASE-/p' "$P2" | grep -q SECOND-ACCEPTANCE \
  && ok "a later approved revision's acceptance shows in the packet apart from the phase the run followed; an unapproved edit of the plan does not" \
  || { bad "packet shows the revised phase as implemented"; grep -n "ACCEPTANCE" "$P1" "$P2"; }
printf 'x = 1\nz = 0\n' > "$R/other/o.py"; answer "$T/late.txt" "$(finding HIGH other/o.py 8)"
record "$V" reviewer-opus55 "$T/late.txt" "$R" > "$T/rec.txt" 2>&1
[ "$(last "$V" highs) $(last "$V" downgraded)" = "1 {'outside_diff': 0}" ] \
  && ok "an answer quoting a packet is anchored to that packet's diff after the files changed" \
  || { bad "finding judged against the later checkout: $(last "$V" highs) $(last "$V" downgraded)"; tail -3 "$T/rec.txt"; }

echo "== approve-only low tier"
answer "$T/mix.txt" "$(finding HIGH lib/m.py 2 "h one"), $(finding MEDIUM lib/m.py 2 "m two"), $(finding NOTE lib/m.py 2 "n three")"
clean; run 2 "echo '# a1' >> lib/m.py"; X1=$(rid); FAKE_JSON=$T/mix.txt review "$X1"; RV=$(after REVIEW)
grep -qF "APPROVE-ONLY" "$RUNS/$RV/prompt.txt" && [ "$(last "$X1" highs) $(last "$X1" mediums) $(sevs "$RV")" = "1 0 HIGH,NOTE,NOTE" ] \
  && ok "low tier, HIGH + MEDIUM + NOTE: the prompt says approve-only, the entry counts the HIGH, and the MEDIUM is kept as a note" \
  || { bad "approve-only '$RV': $(last "$X1" highs) $(last "$X1" mediums) $(sevs "$RV")"; tail -3 "$T/out.txt"; }
clean; run 4 "echo '# a5' >> lib/m.py"; X4=$(rid); FAKE_JSON=$T/mix.txt review "$X4"; RV=$(after REVIEW)
grep -q '^+# a5$' "$RUNS/$RV/prompt.txt" && ! grep -qF "APPROVE-ONLY" "$RUNS/$RV/prompt.txt" && [ "$(last "$X4" mediums) $(mj "$RUNS/$X4/meta.json" '(m["review_gaps"]["need"], bool(m["review_gaps"]["gaps"]))')" = "1 ('high', True)" ] \
  && ok "Baseline: skip with Risk: high keeps the high review tier: not approve-only, the MEDIUM is kept, and a flash review leaves a gap" \
  || { bad "skip+high review tier: $(mj "$RUNS/$X4/meta.json" 'm["review_gaps"]')"; tail -3 "$T/out.txt"; }
clean; run 3 "echo '# a3' >> lib/m.py; echo '# a3' >> other/o.py"; X3=$(rid)
record "$X3" concord:reviewer-opus55 "$T/mix.txt" "$R" > "$T/out.txt" 2>&1
[ "$(last "$X3" mediums) $(sevs "$X3")" = "1 HIGH,MEDIUM,NOTE" ] \
  && ok "medium tier: --review-record keeps HIGH, MEDIUM and NOTE" || { bad "medium record ledger='$(sevs "$X3")'"; tail -3 "$T/out.txt"; }

echo "== review tokens"
record "$X3" concord:reviewer-opus55 "$T/clean.txt" "$R" --tokens 12345 > "$T/out.txt" 2>&1
[ "$(last "$X3" tokens)" = 12345 ] && ok "--review-record --tokens 12345 stores tokens on the entry" || { bad "tokens not stored"; tail -3 "$T/out.txt"; }
RCS=""; for t in auto x ²; do record "$X3" concord:reviewer-opus55 "$T/mix.txt" "$R" --tokens "$t" > "$T/out.txt" 2>&1; RCS="$RCS $?"; done
[ "$RCS $(mj "$RUNS/$X3/meta.json" 'len(m["reviews"])') $(sevs "$X3")" = " 2 2 2 2 HIGH,MEDIUM,NOTE" ] \
  && ok "--tokens auto, x or ² on --review-record: exit 2, nothing recorded, ledger untouched" \
  || bad "bad --tokens: exit codes$RCS, reviews $(mj "$RUNS/$X3/meta.json" 'len(m["reviews"])'), ledger '$(sevs "$X3")'"

finish
