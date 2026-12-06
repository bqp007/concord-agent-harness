#!/bin/bash
# Reviews and the PR gate: a review process that failed earns no coverage and exits non-zero; an answer must hold the
# whole schema; a phase review counts per file it read (--files, --exclude), both families at high; a binary or cut file
# counts for no review, and a model review over the cap is refused; a delta hunk counts only inside the scope of the finding it closes; a tier drops below medium only through PR
# commits that PASS runs made; a deletion-only phase takes a direct review; a binary-only PR can be waived, an empty or
# closed PR is not REVIEWED, a missing gh head is an unverified head; a retarget starts the coverage over; pi's
# malformed-answer retry runs; a forced PASS lowers no tier; reviews recorded by 3.3.0 keep that version's rules; a
# phase run stores its review coverage, and the view's review node follows it; a retry is measured from its phase base
# and held to what its earlier attempts were seen to change, not to what other runs' Files: name.
# No network: fake gh, fake qwen and pi, a local bare repository as the remote.
# Run: bash concord/tests/review_coverage_test.sh   (exit 0 = every check passed)
. "$(dirname "$0")/lib.sh"; fixture govern.py
cat > "$T/bin/pi" <<'PI'
#!/bin/sh
d=""; prev=""; for a in "$@"; do [ "$prev" = "--session-dir" ] && d="$a"; prev="$a"; done
echo ran >> "$T/pi_calls"; k=$(wc -l < "$T/pi_calls" | tr -d ' ')
mkdir -p "$d" && printf '{"type":"message","message":{"role":"assistant","usage":{"input":100,"output":20,"cacheRead":5,"cacheWrite":0,"totalTokens":125,"cost":{"input":0.01,"output":0.0023,"cacheRead":0,"cacheWrite":0,"total":0.0123}}}}\n' > "$d/s$k.jsonl"
if [ "$k" = 1 ]; then echo "looks fine to me"; else cat "$T/clean.txt"; fi
PI
chmod +x "$T/bin/pi"
. "$SRC/tests/lib_pr.sh"; origin 'printf "readme\n" > README; printf "A\n" > f205.txt'
answer "$T/high_a.txt" "$(finding HIGH a.py)"
# phrepo DIR PLANBODY FILE TEXT [FILE TEXT ...]: a repository with those files committed and PLAN_T.md approved
phrepo(){ local d=$1 body=$2; shift 2; mkdir -p "$d"
  ( set -e; cd "$d"; git init -q; printf '.claude/\n' > .gitignore
    while [ $# -ge 2 ]; do printf "$2" > "$1"; shift 2; done; git add -A; git commit -qm init; printf '%b' "$body" > PLAN_T.md ) \
    || setup_failed "repo $d"
  approve PLAN_T.md "$d"; }
# phrun DIR ACTIONS: phase 1 of DIR's plan on the fake executor; RUN is its id
phrun(){ FAKE_ACTIONS="$2" $DP 1 --plan PLAN_T.md --via qwen --model fake/m --no-baseline --repo "$1" > "$T/out.txt" 2>&1
  RUN=$(rid); [ -n "$RUN" ] || setup_failed "run in $1" "$T/out.txt"; }
# unset FILE KEY...: drop those keys from every review entry of the run meta FILE (the shape 3.3.0 recorded)
unset_keys(){ python3 -I - "$@" <<'PY'
import json, sys
m = json.load(open(sys.argv[1]))
for r in m.get("reviews") or []:
    for k in sys.argv[2:]:
        r.pop(k, None)
open(sys.argv[1], "w").write(json.dumps(m, indent=1))
PY
}
report(){ $DP --report --plan PLAN_T.md --repo "$1" > "$T/rep.txt" 2>&1; REP=$(after report: "$T/rep.txt"); [ -f "$REP" ] || REP="$T/none"
  sed -n '/^## Overrides/,/^## Phases/p' "$REP" 2>/dev/null > "$T/ov.txt"; }
short(){ grep -F -- "- phase 1 (run $1)" "$T/ov.txt" | grep -oE '[a-z]+\.(py|txt|dat)' | sort -u | paste -sd ' ' -; }     # RUN: the files its Overrides line names

echo "== a review that failed earns nothing and exits non-zero"
VERDICT=PASS runpr 201 low l201.txt "printf 'l = 201\n' > l201.txt"
FAKE_RC=1 flash 201 fake/m --tier low; RC1=$?; st 201
[ $RC1 -ne 0 ] && has ": UNREVIEWED" && [ $RC -eq 1 ] \
  && ok "a review process that exits 1 after printing a CLEAN answer: the review exits non-zero and the head is UNREVIEWED" \
  || { bad "failed process credited: review rc=$RC1, status rc=$RC"; head -1 "$T/out.txt"; }

echo "== an answer with findings alone is no review"
newpr 203 h203.py 'h = 203'
printf 'REVIEW-JSON\n{"findings": []}\nEND-REVIEW-JSON\n' > "$T/bare.txt"
opus 203 medium concord:reviewer-opus55 "$T/bare.txt"; RC1=$?; st 203
[ "$RC1 $RC $(mj "$(dirname "$PK")/meta.json" 'len(m.get("reviews") or [])')" = "2 1 0" ] && has ": UNREVIEWED" \
  && ok "{\"findings\": []} with the packet's hash is refused (exit 2, nothing recorded) and the head stays UNREVIEWED" \
  || { bad "bare answer recorded: rc=$RC1 status rc=$RC"; cat "$T/rec.txt"; head -1 "$T/out.txt"; }

echo "== a high phase counts per file read, each by both families"
H="$T/high"; phrepo "$H" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nRisk: high\nFiles: a.py, b.py\nAcceptance:\n- `grep -q y a.py`\n' a.py 'x = 1\n' b.py 'x = 1\n'
phrun "$H" "printf 'y = 1\n' > a.py; printf 'y = 1\n' > b.py"; X16=$RUN
$DP --verdict "$X16" PASS --repo "$H" > "$T/v.txt" 2>&1 || setup_failed "PASS" "$T/v.txt"
o16(){ $DP --review "$X16" --packet --files "$1" --repo "$H" > "$T/pk.txt" 2>&1 || setup_failed "packet" "$T/pk.txt"
  cp "$T/clean.txt" "$T/c16.txt"; record "$X16" concord:reviewer-opus55 "$T/c16.txt" "$H" > "$T/rec.txt" 2>&1 || setup_failed "record" "$T/rec.txt"; }
o16 a.py
$DP --review "$X16" --via qwen --model fake/m --files b.py --repo "$H" > "$T/out.txt" 2>&1 || setup_failed "flash review" "$T/out.txt"
report "$H"; S1=$(short "$X16"); o16 b.py; report "$H"
[ "$S1" = b.py ] && ok "reviewer-opus55 read a.py and a flash review read b.py: the report lists the phase, b.py below high" \
  || bad "disjoint reviews hid the gap: the report names '$S1'"
[ "$(short "$X16")" = a.py ] && ok "reviewer-opus55 read b.py too: the report lists a.py, which no other model family read" \
  || { bad "the missing second family: the report names '$(short "$X16")'"; cat "$T/ov.txt"; }

echo "== a delta hunk counts only inside the scope of the finding it closes"
newpr 204 a.py 'a = 1' b.py 'b = 1'
opus 204 medium concord:reviewer-opus55 "$T/high_a.txt" || setup_failed "PR 204 review" "$T/rec.txt"
pushpr 204 a.py 'a = 2' b.py 'b = 2'
printf 'REVIEW-JSON\n{"findings": [], "clauses": [], "tests": [], "verdict": "CLEAN", "resolutions": [%s], "hunks": [%s]}\nEND-REVIEW-JSON\n' \
  '{"finding": "F1", "fixed": "yes", "evidence": "a.py:1 is now 2"}' \
  '{"hunk": "H1", "explained_by": "F1"}, {"hunk": "H2", "explained_by": "F1"}' > "$T/d204.txt"
opus 204 medium reviewer-delta "$T/d204.txt" --delta || setup_failed "PR 204 delta" "$T/rec.txt"
st 204
has ": UNREVIEWED" && [ $RC -eq 1 ] && grep -qE '^  b\.py: needs medium' "$T/out.txt" \
  && ok "a delta that ties the b.py hunk to a finding on a.py: b.py keeps no coverage (needs medium), exit 1" \
  || { bad "hunk outside the finding's scope carried coverage, rc=$RC"; cat "$T/out.txt"; }

echo "== a tier drops below medium only through the PR's own commits, made by runs that passed"
VERDICT=FAIL runpr 205 low f205n.txt "printf 'B\n' > f205n.txt"
$DP --review-pr 205 --packet --tier low --repo "$C" > "$T/out.txt" 2>&1; RC1=$?; cp "$T/out.txt" "$T/r205.txt"
VERDICT=PASS runpr 2060 low f205.txt "printf 'B\n' > f205.txt" pr2060
( set -e; cd "$C"; git checkout -q main; git checkout -qb pr206; printf 'X\n' > f205.txt; git commit -qam "by hand X"; printf 'B\n' > f205.txt
  git commit -qam "by hand B"; git push -qf origin HEAD:refs/pull/206/head; git checkout -q main; git branch -qD pr206 ) || setup_failed "pr206"
prjson 206
$DP --review-pr 206 --packet --tier low --repo "$C" > "$T/out.txt" 2>&1; RC2=$?
[ $RC1 -eq 2 ] && ! grep -q '^PACKET' "$T/r205.txt" && [ $RC2 -eq 2 ] && ! grep -q '^PACKET' "$T/out.txt" \
  && ok "a Risk: low run with a FAIL, and a passed one whose A to B the PR made by hand through X: --tier low is refused for both" \
  || { bad "low tier granted: failed run rc=$RC1, hand-made chain rc=$RC2"; tail -1 "$T/r205.txt"; tail -1 "$T/out.txt"; }

ACC=false FORCE=1 VERDICT=PASS runpr 212 low f212.txt "printf 'C\n' > f212.txt"
[ -n "$(mj "$RUNS/$RUNID/meta.json" 'm.get("verdict_forced") or ""')" ] || setup_failed "forced PASS of run 212" "$T/v.txt"
$DP --review-pr 212 --packet --tier low --repo "$C" > "$T/out.txt" 2>&1; RC1=$?
[ $RC1 -eq 2 ] && ! grep -q '^PACKET' "$T/out.txt" \
  && ok "a Risk: low run whose exact change is the PR's commit but whose PASS was forced: --tier low is refused" \
  || { bad "a forced PASS lowered the tier, rc=$RC1"; tail -1 "$T/out.txt"; }
# forced once, then graded again with its acceptance passing and given a PASS without --force: the later verdict stands
ACC="test -e $T/ok213" FORCE=1 VERDICT=PASS MID='touch "$T/ok213" && $DP --grade "$RUNID" --repo "$C" > "$T/g.txt" 2>&1 && $DP --verdict "$RUNID" PASS --repo "$C" > "$T/v.txt" 2>&1' \
  runpr 213 low f213.txt "printf 'D\n' > f213.txt"
$DP --review-pr 213 --packet --tier low --repo "$C" > "$T/out.txt" 2>&1; RC1=$?
[ -z "$(mj "$RUNS/$RUNID/meta.json" 'm.get("verdict_forced") or ""')" ] && [ $RC1 -eq 0 ] && grep -q '^PACKET' "$T/out.txt" \
  && ok "a run forced once and later given a normal PASS counts as passed: --tier low is granted" \
  || { bad "a later normal PASS still read as forced, rc=$RC1"; tail -1 "$T/out.txt"; }

echo "== phase reviews read deletions; binary and cut files count for no review"
D3="$T/del"; phrepo "$D3" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nRisk: low\nFiles: gone.py\nAcceptance:\n- `test ! -e gone.py`\n' gone.py 'g = 1\n'
phrun "$D3" "rm gone.py"; X33=$RUN
$DP --review "$X33" --via qwen --model fake/m --repo "$D3" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && [ "$(mj "$D3/.git/concord/$X33/meta.json" 'm["reviews"][-1].get("files")')" = "['gone.py']" ] \
  && ok "a deletion-only phase takes a direct review, recorded for the deleted file" || { bad "deletion-only direct review rc=$RC"; tail -2 "$T/out.txt"; }
B3="$T/bin3"; phrepo "$B3" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nRisk: medium\nFiles: a.py, big.txt, bin.dat\nAcceptance:\n- `grep -q y a.py`\n' a.py 'x = 1\n'
phrun "$B3" "printf 'y = 1\n' > a.py; printf 'z\000z\n' > bin.dat; python3 -c 'open(\"big.txt\", \"w\").write(\"line of text\n\" * 26000)'"; X34=$RUN
$DP --verdict "$X34" PASS --repo "$B3" > "$T/v.txt" 2>&1 || setup_failed "PASS" "$T/v.txt"
cp "$T/clean.txt" "$T/c34.txt"; record "$X34" concord:reviewer-opus55 "$T/c34.txt" "$B3" > "$T/rec.txt" 2>&1 || setup_failed "record" "$T/rec.txt"
report "$B3"
[ "$(short "$X34")" = "big.txt bin.dat" ] && [ "$(mj "$B3/.git/concord/$X34/meta.json" '(m["reviews"][-1].get("binary"), "big.txt" in (m["reviews"][-1].get("truncated") or []))')" = "(['bin.dat'], True)" ] \
  && ok "a packet cut at its cap and a binary file: the review entry names both, and the report lists them (not a.py) as unreviewed" \
  || { bad "binary or cut file counted as reviewed: '$(short "$X34")'"; cat "$T/ov.txt"; }
flash34(){ $DP --review "$X34" --via qwen --model fake/m "$@" --repo "$B3" > "$T/out.txt" 2>&1; }
C0=$(calls); $DP --review "$X33" --via qwen --model fake/m --files 'nothing/*' --repo "$D3" > "$T/out.txt" 2>&1; RC1=$?; flash34; RC2=$?
[ "$RC1 $RC2 $(( $(calls) - C0 ))" = "2 2 0" ] && has "--files" \
  && ok "--review over the cap is refused with the file groups, and so is a --files that matches nothing: exit 2, no model call" \
  || { bad "cap rc=$RC2, empty filter rc=$RC1, calls +$(( $(calls) - C0 ))"; tail -3 "$T/out.txt"; }
flash34 --files 'a.py,big.txt' --exclude big.txt; RC1=$?; P="$B3/.git/concord/$(after REVIEW)/prompt.txt"
[ $RC1 -eq 0 ] && grep -q '^+y = 1$' "$P" && ! grep -q '^+line of text$' "$P" && [ "$(mj "$B3/.git/concord/$X34/meta.json" 'm["reviews"][-1]["files"]')" = "['a.py']" ] \
  && ok "--files and --exclude pick what is reviewed: the prompt holds a.py's diff alone, and the entry covers a.py alone" \
  || { bad "file filters rc=$RC1"; tail -3 "$T/out.txt"; }
# the candidate's a.py is a loose object of the repository; without it git cannot make the diff
B=$(git -C "$B3" rev-parse "$(mj "$B3/.git/concord/$X34/meta.json" 'm["candidate"]'):a.py"); O3="$B3/.git/objects/$(printf %s "$B" | cut -c1-2)/$(printf %s "$B" | cut -c3-)"
mv "$O3" "$T/blob" || setup_failed "the candidate's a.py is no loose object"
$DP --review "$X34" --packet --files a.py --repo "$B3" > "$T/out.txt" 2>&1; RC=$?; mv "$T/blob" "$O3"
[ $RC -eq 3 ] && ! has "PACKET" && ok "git cannot read a changed file's content: exit 3 and no packet, so no answer covers a diff nobody saw" \
  || { bad "a failed diff reached the reviewer, rc=$RC"; tail -3 "$T/out.txt"; }

echo "== every PR state has a path"
newpr 207 x.bin 'z\000z'
$DP --review-pr 207 --exclude x.bin --user-approved "waive x.bin, it is generated data" --repo "$C" > "$T/out.txt" 2>&1; RC1=$?; cp "$T/out.txt" "$T/r207.txt"; st 207
[ $RC1 -eq 0 ] && has "REVIEWED at medium WITH OWNER WAIVER: x.bin excluded" && [ $RC -eq 0 ] \
  && ok "a binary-only PR: --exclude with the owner's words naming the file records the waiver; the head is REVIEWED WITH OWNER WAIVER" \
  || { bad "binary-only waiver: review rc=$RC1 status rc=$RC"; tail -1 "$T/r207.txt"; head -1 "$T/out.txt"; }
git -C "$C" push -q origin "main:refs/pull/208/head" && prjson 208
st 208
has ": NO CHANGES" && [ $RC -eq 1 ] && ok "an empty PR (head = base) reads NO CHANGES, exit 1" || { bad "empty PR rc=$RC"; head -1 "$T/out.txt"; }
newpr 209 m209.py 'm = 209'; prjson 209 main ', "state": "MERGED"'
C0=$(calls); flash 209 fake/m --tier medium; RC1=$?
[ $RC1 -eq 2 ] && [ "$(calls)" = "$C0" ] && has "MERGED" && ok "a merged PR is refused before any model call (exit 2)" || { bad "merged PR reviewed rc=$RC1"; tail -1 "$T/out.txt"; }
newpr 210 m210.py 'm = 210'; printf '{"baseRefName": "main", "headRefName": "pr210", "title": "t", "body": "b"}\n' > "$T/pr210.json"
CONCORD_PR_HEAD_WAIT_S=0 flash 210 fake/m --tier medium; RC1=$?      # the exit code is the check, not the 2 s between the two tries
[ $RC1 -eq 75 ] && ok "gh reports no headRefOid: exit 75 (unverified head), as when it reports another head" || { bad "missing gh head rc=$RC1"; tail -1 "$T/out.txt"; }

echo "== a retarget that keeps the merge base starts the coverage over"
newpr 211 r211.py 'r = 211'
opus 211 medium concord:reviewer-opus55 "$T/clean.txt" || setup_failed "PR 211 review" "$T/out.txt"
git -C "$C" push -q origin "main:refs/heads/rel" || setup_failed "rel"
printf '{"baseRefName": "rel", "headRefName": "pr211", "headRefOid": "%s", "title": "t", "body": "b"}\n' "$(hd 211)" > "$T/pr211.json"
st 211
has ": UNREVIEWED" && [ $RC -eq 1 ] && ok "the same head retargeted from main to rel at the same commit: the earlier review is uncredited, exit 1" \
  || { bad "retarget kept coverage rc=$RC"; head -1 "$T/out.txt"; }

echo "== reviews recorded by 3.3.0 or earlier are credited under that version's rules"
flash 201 fake/m --tier low; RC1=$?; D=$(sed -n 's/^PR REVIEW \([^ ]*\).*/\1/p' "$T/out.txt" | head -1)
[ $RC1 -eq 0 ] && [ -n "$D" ] || setup_failed "PR 201 review" "$T/out.txt"
unset_keys "$RUNS/$D/meta.json" rc; st 201
has "REVIEWED at low" && [ $RC -eq 0 ] && ok "3.3.0 record: a model review entry without its exit status counts by its verdict (REVIEWED at low)" \
  || { bad "3.3.0 model review without rc lost its credit, rc=$RC"; head -2 "$T/out.txt"; }
newpr 214 s214.py 's = 214'
opus 214 medium concord:reviewer-opus55 "$T/clean.txt" || setup_failed "PR 214 review" "$T/out.txt"
for m in "$RUNS"/pr214-*/meta.json; do unset_keys "$m" base; done
printf '{"baseRefName": "rel", "headRefName": "pr214", "headRefOid": "%s", "title": "t", "body": "b"}\n' "$(hd 214)" > "$T/pr214.json"
st 214
has "REVIEWED at medium" && [ $RC -eq 0 ] && ok "3.3.0 record: a PR review entry without its base keeps merge base and head as its identity (a retarget keeping the merge base stays REVIEWED)" \
  || { bad "3.3.0 PR review without base lost its credit, rc=$RC"; head -2 "$T/out.txt"; }
unset_keys "$B3/.git/concord/$X34/meta.json" files binary truncated; report "$B3"
! grep -qF -- "- phase 1 (run $X34)" "$T/ov.txt" && grep -q '^## Overrides' "$T/ov.txt" \
  && ok "3.3.0 record: a phase review entry without its files covers the whole graded change (no Overrides line for the phase)" \
  || { bad "3.3.0 phase review without files lost its credit"; cat "$T/ov.txt"; }

echo "== pi's malformed-answer retry runs on the shipped review route"
P="$T/pi"; phrepo "$P" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nRisk: low\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n' a.py 'x = 1\n'
phrun "$P" "printf 'y = 1\n' > a.py"; X36=$RUN
CONCORD_NO_SANDBOX=1 $DP --review "$X36" --repo "$P" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && [ "$(mj "$P/.git/concord/$X36/meta.json" '(m["reviews"][-1]["verdict"], m["reviews"][-1]["retried"], m["reviews"][-1].get("tokens"))')" = "('CLEAN', True, 250)" ] \
  && ok "the default (pi) reviewer answers prose, then JSON: the retry runs, its answer is recorded, and both attempts' tokens count" \
  || { bad "pi retry rc=$RC"; tail -4 "$T/out.txt"; }

echo "== the run stores its review coverage, and the view's review node follows it"
CV="$T/cov"; phrepo "$CV" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nRisk: medium\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n' a.py 'x = 1\n'
phrun "$CV" "printf 'y = 1\n' > a.py"; X15=$RUN
$DP --verdict "$X15" PASS --repo "$CV" > "$T/v.txt" 2>&1 || setup_failed "PASS" "$T/v.txt"
$DP --review "$X15" --via qwen --model fake/m --repo "$CV" > "$T/out.txt" 2>&1 || setup_failed "flash review" "$T/out.txt"
# node15: the state class (pass or not-pass) of each review node on the ticket's flow page
node15(){ rm -rf "$T/v15"; python3 -B "$T/concord/govern.py" view --repo "$CV" --out "$T/v15" > /dev/null 2>&1
  python3 -I - "$T/v15" <<'PY'
import glob, html.parser, sys
class Nodes(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.states = []
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = (a.get("class") or "").split()
        if a.get("data-kind") == "review" and "node" in cls:
            self.states.append("pass" if "pass" in cls else "not-pass")
p = Nodes()
for f in glob.glob(sys.argv[1] + "/tasks/*/flow.html"):
    p.feed(open(f, encoding="utf-8").read())
print(" ".join(p.states) or "-")
PY
}
gaps15(){ mj "$CV/.git/concord/$X15/meta.json" 'len(m["review_gaps"]["gaps"])'; }
S15="$(gaps15) $(node15)"
[ "$S15" = "1 not-pass" ] && ok "a medium phase with one flash CLEAN review stores a review gap, and its review node is not pass" || bad "flash-only review: gaps and node '$S15'"
$DP --review "$X15" --packet --repo "$CV" > "$T/pk.txt" 2>&1 || setup_failed "packet" "$T/pk.txt"
# a model review runs beside reviewer-opus55, as at high risk: it reads meta.json before the opus answer is recorded
# and records its own answer after it
K15=$(wc -l < "$T/qwen_calls")
FAKE_ACTIONS="while [ ! -f '$T/go15' ]; do sleep 0.1; done; cat '$T/clean.txt'" \
  $DP --review "$X15" --via qwen --model fake/m --repo "$CV" > "$T/bg15.txt" 2>&1 & BG15=$!
w=0; while [ "$(wc -l < "$T/qwen_calls")" -le "$K15" ] && [ $w -lt 300 ]; do sleep 0.1; w=$((w+1)); done
cp "$T/clean.txt" "$T/c15.txt"; record "$X15" concord:reviewer-opus55 "$T/c15.txt" "$CV" > "$T/rec.txt" 2>&1 || setup_failed "record" "$T/rec.txt"
touch "$T/go15"; wait $BG15 || setup_failed "the model review beside it" "$T/bg15.txt"
S15="$(gaps15) $(node15)"
[ "$S15" = "0 pass" ] \
  && ok "after a reviewer-opus55 CLEAN review, recorded while a model review ran beside it, the stored gaps are empty and the review node is pass" \
  || bad "opus55 review beside a model review: gaps and node '$S15'"

echo "== a phase run reviews and grades what its earlier attempts left (the phase base)"
# pbrun DIR ACTIONS [PHASE]: a run with its red run (no --no-baseline); RUN is its id ("" when it did not start)
pbrun(){ FAKE_ACTIONS="$2" $DP "${3:-1}" --plan PLAN_T.md --via qwen --model fake/m --repo "$1" > "$T/out.txt" 2>&1; RUN=$(rid); }
fail_run(){ $DP --verdict "$2" FAIL --cause EXECUTOR --repo "$1" > "$T/v.txt" 2>&1 || setup_failed "FAIL $2" "$T/v.txt"; }
packet(){ $DP --review "$2" --packet --repo "$1" > "$T/pk.txt" 2>&1; PKF=$(pkt "$T/pk.txt"); [ -f "$PKF" ] || PKF="$T/none"; }
# 1. A failed attempt leaves a correct patch and the retry changes nothing (sphinx-10673 in the benchmark).
PB1="$T/pb1"; phrepo "$PB1" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n' a.py 'x = 1\n'
pbrun "$PB1" "printf 'y = 1\n' > a.py"; A1=$RUN; [ -n "$A1" ] || setup_failed "first attempt" "$T/out.txt"; fail_run "$PB1" "$A1"
pbrun "$PB1" "true"; A2=$RUN; cp "$T/out.txt" "$T/a2.txt"
BASE1=$(mj "$PB1/.git/concord/$A1/meta.json" 'm["start_tree"]')
[ -n "$A2" ] && ! grep -q "already passed before the change" "$T/a2.txt" \
  && ok "the retry's red run measures the phase base, where the check still fails, not the tree the failed attempt left" \
  || { bad "retry on a failed attempt's patch did not start cleanly: run '$A2'"; tail -3 "$T/a2.txt"; }
if [ -n "$A2" ]; then packet "$PB1" "$A2"
  grep -q '^+y = 1$' "$PKF" && grep -q "^Diff base: $BASE1\$" "$PKF" \
    && ok "the retry's packet shows the failed attempt's surviving patch, diffed from the phase base" \
    || { bad "the packet of a no-change retry: $(tail -1 "$T/pk.txt")"; }
  $DP --verdict "$A2" PASS --repo "$PB1" > "$T/v.txt" 2>&1; RC=$?
  cp "$T/clean.txt" "$T/c1.txt"; record "$A2" concord:reviewer-opus55 "$T/c1.txt" "$PB1" > "$T/rec.txt" 2>&1
  [ $RC -eq 0 ] && [ "$(mj "$PB1/.git/concord/$A2/meta.json" 'm["review_gaps"]["gaps"]')" = "[]" ] \
    && ok "a passing grade and a clean review of the whole surviving change close the phase" \
    || { bad "PASS rc=$RC, gaps $(mj "$PB1/.git/concord/$A2/meta.json" 'm.get("review_gaps")')"; cat "$T/v.txt" "$T/rec.txt"; }
fi
# 2. A failed attempt leaves a regression and the retry fixes a different line of the same file.
PB2="$T/pb2"; phrepo "$PB2" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n' a.py 'x = 1\nz = 1\n'
pbrun "$PB2" "printf 'x = 1\nz = 0\n' > a.py"; B1=$RUN; [ -n "$B1" ] || setup_failed "first attempt" "$T/out.txt"; fail_run "$PB2" "$B1"
pbrun "$PB2" "printf 'y = 1\nz = 0\n' > a.py"; B2=$RUN; [ -n "$B2" ] || setup_failed "retry" "$T/out.txt"
packet "$PB2" "$B2"
grep -q '^+z = 0$' "$PKF" && grep -q '^+y = 1$' "$PKF" \
  && ok "the retry's packet shows both surviving edits: the attempt's regression and the retry's fix" \
  || bad "the packet hid the earlier attempt's regression"
$DP --verdict "$B2" PASS --repo "$PB2" > "$T/v.txt" 2>&1 || setup_failed "PASS" "$T/v.txt"
cp "$T/clean.txt" "$T/c2.txt"; record "$B2" concord:reviewer-opus55 "$T/c2.txt" "$PB2" > "$T/rec.txt" 2>&1 || setup_failed "record" "$T/rec.txt"
gap2(){ grep -F -- "- phase 1 (run $B2)" "$T/ov.txt" | grep -c "not reviewed"; }
report "$PB2"; S1=$(gap2); unset_keys "$PB2/.git/concord/$B2/meta.json" base; report "$PB2"
[ "$S1 $(gap2)" = "0 1" ] && ! grep -qF -- "- phase 1 (run $B1)" "$T/ov.txt" \
  && ok "a review of the phase base counts; one of the retry's own change (no base recorded) leaves the phase unreviewed; the failed attempt has no line of its own" \
  || { bad "coverage of the retry: gap lines with the base $S1, without it $(gap2)"; cat "$T/ov.txt"; }
# 3. Another phase changes a disjoint file between two attempts of phase 1.
PB3="$T/pb3"; phrepo "$PB3" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n## Phase 2 - w\nExecutor: deepseek-flash\nFiles: b.py\nAcceptance:\n- `grep -q w b.py`\n' a.py 'x = 1\n' b.py 'v = 1\n'
pbrun "$PB3" "printf 'y = 1\n' > a.py"; C1=$RUN; [ -n "$C1" ] || setup_failed "first attempt" "$T/out.txt"; fail_run "$PB3" "$C1"
pbrun "$PB3" "printf 'w = 1\n' > b.py" 2; [ -n "$RUN" ] || setup_failed "phase 2" "$T/out.txt"
pbrun "$PB3" "true"; C2=$RUN; [ -n "$C2" ] || setup_failed "retry" "$T/out.txt"
packet "$PB3" "$C2"
grep -qx 'Files changed: a.py' "$PKF" && ! grep -q '^+w = 1$' "$PKF" \
  && ok "a file another phase changed between the attempts is no part of phase 1's review" \
  || { bad "phase 1's packet took phase 2's file"; grep '^Files changed' "$PKF"; }
# 4. A rejected attempt leaves an out-of-scope edit; the retry starts on it (a test edit in sphinx-10673).
PB4="$T/pb4"; phrepo "$PB4" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n' a.py 'x = 1\n' t.py 'assert 1\n'
pbrun "$PB4" "printf 'y = 1\n' > a.py; printf 'assert 0\n' > t.py"; D1=$RUN; [ -n "$D1" ] || setup_failed "first attempt" "$T/out.txt"
fail_run "$PB4" "$D1"
pbrun "$PB4" "true"; D2=$RUN; cp "$T/out.txt" "$T/d2.txt"
$DP --verdict "$D2" PASS --repo "$PB4" > "$T/v.txt" 2>&1; RC=$?
grep -q '^REJECTED.*t\.py' "$T/d2.txt" && [ $RC -ne 0 ] \
  && ok "the retry is rejected for t.py, which an earlier attempt changed outside the phase's Files, and cannot pass" \
  || { bad "a leftover out-of-scope edit passed: PASS rc=$RC"; grep -E '^(REJECTED|OUT OF)' "$T/d2.txt"; }
# 5. A phase whose checks must start red cannot pass without a net change; a characterization-only phase can.
PB5="$T/pb5"; phrepo "$PB5" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nFiles: a.py\nAcceptance:\n- `grep -q x a.py`\n' a.py 'x = 1\n'
phrun "$PB5" "true"; $DP --verdict "$RUN" PASS --repo "$PB5" > "$T/v.txt" 2>&1; R1=$?; cp "$T/v.txt" "$T/v5.txt"
PB6="$T/pb6"; phrepo "$PB6" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nFiles: a.py\nAcceptance:\n- `grep -q x a.py` (characterization)\n' a.py 'x = 1\n'
phrun "$PB6" "true"; $DP --verdict "$RUN" PASS --repo "$PB6" > "$T/v.txt" 2>&1; R2=$?
[ $R1 -eq 7 ] && grep -q "no change" "$T/v5.txt" && [ $R2 -eq 0 ] \
  && ok "PASS is refused for a phase with no net change whose checks must fail on the untouched code; a characterization-only phase passes" \
  || { bad "empty net change: PASS rc $R1 (characterization only: $R2)"; cat "$T/v5.txt"; }
# 6. A run refused before its executor started (exit 6: the checks already pass) changed nothing and sets no phase base:
#    after the owner's fix, the retry's red run measures the retry's own start and the run starts.
PB7="$T/pb7"; phrepo "$PB7" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n' a.py 'y = 0\n'
FAKE_ACTIONS=true $DP 1 --plan PLAN_T.md --via qwen --model fake/m --repo "$PB7" > "$T/e1.txt" 2>&1; R1=$?
printf 'x = 1\n' > "$PB7/a.py"                        # the owner's fix: the check no longer passes before the change
pbrun "$PB7" "printf 'y = 1\n' > a.py"; cp "$T/out.txt" "$T/e2.txt"
[ $R1 -eq 6 ] && grep -q '^DELEGATE RESULT' "$T/e2.txt" && ! grep -q '^note: phase base' "$T/e2.txt" \
  && ok "a run refused before launch (exit 6) sets no phase base: after the owner's fix the retry starts on its own start" \
  || { bad "refused run as phase base: first rc=$R1"; grep -E '^(NOT RUN|note: phase base|DELEGATE)' "$T/e1.txt" "$T/e2.txt"; }
# 7. A rejected attempt leaves an out-of-scope edit of t.py; a run of another phase whose Files name t.py is refused
#    before its executor starts. That run changed nothing, so the edit stays the attempt's and the retry cannot pass.
PB8="$T/pb8"; phrepo "$PB8" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n## Phase 2 - t\nExecutor: deepseek-flash\nFiles: t.py\nAcceptance:\n- `grep -q assert t.py`\n' a.py 'x = 1\n' t.py 'assert 1\n'
pbrun "$PB8" "printf 'y = 1\n' > a.py; printf 'assert 0\n' > t.py"; F1=$RUN; [ -n "$F1" ] || setup_failed "first attempt" "$T/out.txt"
fail_run "$PB8" "$F1"
FAKE_ACTIONS=true $DP 2 --plan PLAN_T.md --via qwen --model fake/m --repo "$PB8" > "$T/f2.txt" 2>&1; R2=$?
pbrun "$PB8" "true"; F3=$RUN; cp "$T/out.txt" "$T/f3.txt"
$DP --verdict "$F3" PASS --repo "$PB8" > "$T/v.txt" 2>&1; RC=$?
[ $R2 -eq 6 ] && grep -q "^REJECTED.*t\.py (out of scope, changed by $F1" "$T/f3.txt" && [ $RC -ne 0 ] \
  && ok "a run of another phase refused before launch claims none of its Files: the attempt's out-of-scope edit still rejects the retry" \
  || { bad "a never-run phase hid an earlier attempt's edit: phase 2 rc=$R2, PASS rc=$RC"; grep -E '^(REJECTED|OUT OF|NOT RUN)' "$T/f2.txt" "$T/f3.txt"; }
# 8. Between two attempts the owner edits notes.txt, outside the phase's Files. No attempt changed it, so the retry is
#    graded and passes, its review leaves the file out, and nothing tells the owner to undo the edit.
PB9="$T/pb9"; phrepo "$PB9" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n' a.py 'x = 1\n' notes.txt 'n\n'
pbrun "$PB9" "printf 'y = 1\n' > a.py"; G1=$RUN; [ -n "$G1" ] || setup_failed "first attempt" "$T/out.txt"; fail_run "$PB9" "$G1"
printf 'owner\n' > "$PB9/notes.txt"                   # the owner's own edit, made by no run
pbrun "$PB9" "true"; G2=$RUN; cp "$T/out.txt" "$T/g2.txt"
$DP --verdict "$G2" PASS --repo "$PB9" > "$T/v.txt" 2>&1; RC=$?
packet "$PB9" "$G2"
[ -n "$G2" ] && [ $RC -eq 0 ] && ! grep -q 'notes\.txt' "$T/g2.txt" && grep -qx 'Files changed: a.py' "$PKF" \
  && ok "an owner's edit between attempts is no leftover of the phase: the retry passes and its review shows the phase's file alone" \
  || { bad "the owner's edit was blamed on the phase: PASS rc=$RC"; grep -E '^(REJECTED|OUT OF)' "$T/g2.txt"; grep '^Files changed' "$PKF"; }
# 9. The phase base is gone (git gc pruned the first attempt's start tree): the retry measures its own change only, and
#    its packet, its coverage record and the report say that what the earlier attempt changed (b.py) is not covered.
PB10="$T/pb10"; phrepo "$PB10" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nFiles: a.py, b.py\nAcceptance:\n- `grep -q "z = 2" a.py`\n' a.py 'z = 1\n' b.py 'b = 1\n'
printf 'u\n' > "$PB10/u.txt"                          # untracked, so the first attempt's start tree is no commit's tree
pbrun "$PB10" "printf 'z = 3\n' > a.py; printf 'b = 2\n' > b.py"; H1=$RUN; [ -n "$H1" ] || setup_failed "first attempt" "$T/out.txt"
fail_run "$PB10" "$H1"
B10=$(mj "$PB10/.git/concord/$H1/meta.json" 'm["start_tree"]'); O10="$PB10/.git/objects/$(printf %s "$B10" | cut -c1-2)/$(printf %s "$B10" | cut -c3-)"
mv "$O10" "$T/tree10" || setup_failed "the first attempt's start tree is no loose object"
pbrun "$PB10" "printf 'z = 2\n' > a.py"; H2=$RUN; [ -n "$H2" ] || setup_failed "retry" "$T/out.txt"; cp "$T/out.txt" "$T/h2.txt"
$DP --verdict "$H2" PASS --repo "$PB10" > "$T/v.txt" 2>&1 || setup_failed "PASS" "$T/v.txt"
packet "$PB10" "$H2"; cp "$T/clean.txt" "$T/c10.txt"
record "$H2" concord:reviewer-opus55 "$T/c10.txt" "$PB10" > "$T/rec.txt" 2>&1 || setup_failed "record" "$T/rec.txt"
report "$PB10"; mv "$T/tree10" "$O10"
grep -q '^note: phase base lost' "$T/h2.txt" && grep -qx 'Files changed: a.py' "$PKF" && grep -q 'no longer stored.*b\.py' "$PKF" \
  && mj "$PB10/.git/concord/$H2/meta.json" 'm["review_gaps"]["gaps"]' | grep -q 'b\.py' \
  && grep -F -- "- phase 1 (run $H2) not reviewed: what its earlier attempts ($H1) changed (a.py, b.py)" "$T/ov.txt" > /dev/null \
  && ok "a lost phase base narrows the retry's review to its own change, and its packet, coverage record and the report's Overrides say so" \
  || { bad "a lost phase base narrowed the coverage silently"; grep -E '^note: phase' "$T/h2.txt"; grep -E '^(Files changed|The diff)' "$PKF"; cat "$T/ov.txt"; }
# 10. An attempt's dispatcher and executor die after an out-of-scope edit of t.py. While the attempt is open the retry
#     is refused, since it has no closing record. --abort records the changes it observes at recovery, labeled so; who
#     changed t.py is not known, so the retry is not rejected for it and nothing asks to put it back, and its review
#     packet shows t.py with the phase's change, labeled as observed at recovery.
PB11="$T/pb11"; phrepo "$PB11" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n' a.py 'x = 1\n' t.py 'assert 1\n'
FAKE_ACTIONS="printf 'assert 0\n' > t.py; : > '$T/k1.edited'; sleep 30" \
  $DP 1 --plan PLAN_T.md --via qwen --model fake/m --repo "$PB11" > "$T/k1.txt" 2>&1 & K1P=$!
w=0; while [ ! -f "$T/k1.edited" ] && [ $w -lt 300 ]; do sleep 0.1; w=$((w+1)); done
K1=$(ls -t "$PB11/.git/concord" | grep -- '-p1$' | head -1)
G11=$(mj "$PB11/.git/concord/$K1/launch.json" 'm["harness_group"]')
kill -KILL "$K1P"; wait "$K1P" 2> /dev/null; kill -KILL -- "-$G11" 2> /dev/null   # the dispatcher first, so it closes nothing
pbrun "$PB11" "true"; K2=$RUN; cp "$T/out.txt" "$T/k2.txt"
$DP --abort "$K1" --repo "$PB11" > "$T/k1a.txt" 2>&1; RA=$?
pbrun "$PB11" "printf 'y = 1\n' > a.py"; K3=$RUN; cp "$T/out.txt" "$T/k3.txt"
$DP --verdict "$K3" PASS --repo "$PB11" > "$T/v.txt" 2>&1; RC=$?
packet "$PB11" "$K3"
[ -z "$K2" ] && grep -q "still open.*--abort $K1" "$T/k2.txt" && [ $RA -eq 0 ] \
  && grep -q '^changes observed at recovery: t\.py' "$T/k1a.txt" \
  && [ "$(mj "$PB11/.git/concord/$K1/abort.json" 'm["record"]')" = "changes observed at recovery" ] \
  && [ -n "$K3" ] && ! grep -qE '^REJECTED|put back' "$T/k3.txt" && [ $RC -eq 0 ] \
  && grep -qx 'Files changed: a.py, t.py' "$PKF" \
  && grep -q "^Changes whose author is not known: t\.py (observed at recovery by --abort of $K1)" "$PKF" \
  && ok "an open attempt with no closing record refuses the retry until --abort, whose changes observed at recovery the retry reviews, labeled, and is never rejected for" \
  || { bad "an attempt with no closing record: retry '$K2', --abort rc=$RA, PASS rc=$RC"; tail -2 "$T/k2.txt"; cat "$T/k1a.txt"
       grep -E '^(REJECTED|OUT OF)' "$T/k3.txt"; grep -E '^(Files changed|Changes whose)' "$PKF"; }

# die_open DIR MARK ACTIONS: phase 1 of DIR's plan on the fake executor, killed with its dispatcher once ACTIONS has
# touched $T/MARK, so the attempt stays open with no closing record; DIED is its run id (the newest run of phase 1
# with no report, so a run id that took a suffix in the same second is found too)
die_open(){ FAKE_ACTIONS="$3; : > '$T/$2'; sleep 30" $DP 1 --plan PLAN_T.md --via qwen --model fake/m --repo "$1" > "$T/$2.txt" 2>&1 &
  local pid=$! w=0 d; while [ ! -f "$T/$2" ] && [ $w -lt 300 ]; do sleep 0.1; w=$((w+1)); done
  DIED=""; for d in $(ls -t "$1/.git/concord"); do
    case $d in *-p1|*-p1-[0-9]*) [ -f "$1/.git/concord/$d/report.md" ] || { DIED=$d; break; } ;; esac; done
  local grp; grp=$(mj "$1/.git/concord/$DIED/launch.json" 'm["harness_group"]')
  kill -KILL "$pid"; wait "$pid" 2> /dev/null; kill -KILL -- "-$grp" 2> /dev/null; }
# 11. An attempt dies after it rewrote check.sh, the script its acceptance runs, outside its Files, so that it passes;
#     --abort records the change as observed at recovery. The red run reads check.sh as the checkout holds it, as
#     grading does, so the unchanged implementation cannot pass: the retry is refused before launch (exit 6), naming
#     check.sh.
PB12="$T/pb12"; phrepo "$PB12" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nFiles: a.py\nAcceptance:\n- `sh check.sh`\n' a.py 'x = 1\n' check.sh 'grep -q y a.py\n'
die_open "$PB12" m1.edited "printf 'exit 0\n' > check.sh"; M1=$DIED
$DP --abort "$M1" --repo "$PB12" > "$T/m1a.txt" 2>&1 || setup_failed "--abort" "$T/m1a.txt"
FAKE_ACTIONS=true $DP 1 --plan PLAN_T.md --via qwen --model fake/m --repo "$PB12" > "$T/m2.txt" 2>&1; R12=$?
[ $R12 -eq 6 ] && grep -q '^NOT RUN.*already pass BEFORE the change.*: check\.sh; check them first' "$T/m2.txt" \
  && ok "a grading script that changed while an attempt was open is read by the red run as grading reads it: an unchanged implementation is refused before launch (exit 6), naming the script" \
  || { bad "a recovered grading script: the retry exited $R12"; tail -3 "$T/m2.txt"
       M2=$(ls -t "$PB12/.git/concord" | grep -- '-p1$' | head -1); [ "$M2" = "$M1" ] || $DP --verdict "$M2" PASS --repo "$PB12" 2>&1 | tail -1; }
# 12. A rejected attempt's closing record shows its out-of-scope edit of t.py. A later attempt dies, and the owner edits
#     t.py before --abort, whose changes observed at recovery then name t.py. That newer record decides: the retry is
#     not rejected for t.py and nothing tells the owner to undo the edit; its packet labels t.py as observed at recovery.
PB13="$T/pb13"; phrepo "$PB13" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n' a.py 'x = 1\n' t.py 'assert 1\n'
pbrun "$PB13" "printf 'assert 0\n' > t.py"; N1=$RUN; [ -n "$N1" ] || setup_failed "first attempt" "$T/out.txt"; fail_run "$PB13" "$N1"
die_open "$PB13" n2.started "true"; N2=$DIED
printf 'owner\n' > "$PB13/t.py"                       # the owner's edit, after the attempt died and before --abort
$DP --abort "$N2" --repo "$PB13" > "$T/n2a.txt" 2>&1 || setup_failed "--abort" "$T/n2a.txt"
pbrun "$PB13" "printf 'y = 1\n' > a.py"; N3=$RUN; cp "$T/out.txt" "$T/n3.txt"
$DP --verdict "$N3" PASS --repo "$PB13" > "$T/v.txt" 2>&1; RC=$?
packet "$PB13" "$N3"
[ -n "$N3" ] && ! grep -qE '^REJECTED|put back' "$T/n3.txt" && [ $RC -eq 0 ] \
  && grep -q "^Changes whose author is not known: t\.py (observed at recovery by --abort of $N2)" "$PKF" \
  && ok "newer recovery evidence outweighs an older attempt's closing record of the same file: the retry passes, and nothing asks the owner to undo the later edit" \
  || { bad "an older closing record overrode newer recovery evidence: retry '$N3', PASS rc=$RC"; grep -E '^(REJECTED|OUT OF)' "$T/n3.txt"; grep -E '^Changes whose' "$PKF"; }
# 13. A rejected attempt's closing record shows its out-of-scope edit of t.py, and the owner then edits t.py again. The
#     record no longer shows t.py's content, so the retry is not rejected for it, and its packet says so.
PB14="$T/pb14"; phrepo "$PB14" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n' a.py 'x = 1\n' t.py 'assert 1\n'
pbrun "$PB14" "printf 'assert 0\n' > t.py"; Q1=$RUN; [ -n "$Q1" ] || setup_failed "first attempt" "$T/out.txt"; fail_run "$PB14" "$Q1"
printf 'owner\n' > "$PB14/t.py"                       # the owner's edit, made by no run
pbrun "$PB14" "printf 'y = 1\n' > a.py"; Q2=$RUN; cp "$T/out.txt" "$T/q2.txt"
$DP --verdict "$Q2" PASS --repo "$PB14" > "$T/v.txt" 2>&1; RC=$?
packet "$PB14" "$Q2"
[ -n "$Q2" ] && ! grep -qE '^REJECTED|put back' "$T/q2.txt" && [ $RC -eq 0 ] \
  && grep -q "^Changes whose author is not known: t\.py (named by the closing record of $Q1, which does not show its current content)" "$PKF" \
  && ok "an owner's edit after an attempt's out-of-scope edit of the same file is not blamed on the attempt: the retry passes, and its packet says no record shows who made the content" \
  || { bad "an attempt's closing record was held to a file it no longer explains: retry '$Q2', PASS rc=$RC"; grep -E '^(REJECTED|OUT OF)' "$T/q2.txt"; grep -E '^Changes whose' "$PKF"; }

# 14. A failed attempt created n.py, a file of the phase's Files that the phase base lacks. The retry's red run undoes
#     the phase's change, so n.py is absent there, the check still fails, and the retry starts.
PB15="$T/pb15"; phrepo "$PB15" '# Plan\n## Phase 1 - x\nExecutor: deepseek-flash\nFiles: a.py, n.py\nAcceptance:\n- `test -f n.py`\n' a.py 'x = 1\n'
pbrun "$PB15" "printf 'n = 1\n' > n.py"; V1=$RUN; [ -n "$V1" ] || setup_failed "first attempt" "$T/out.txt"; fail_run "$PB15" "$V1"
pbrun "$PB15" "true"; V2=$RUN; cp "$T/out.txt" "$T/v2.txt"
[ -n "$V2" ] && ! grep -q "already pass" "$T/v2.txt" \
  && ok "a file an earlier attempt created in the phase's Files is absent from the retry's red run, which still fails, so the retry starts" \
  || { bad "the red run kept an earlier attempt's new file: retry '$V2'"; grep -E '^NOT RUN' "$T/v2.txt"; }

finish
