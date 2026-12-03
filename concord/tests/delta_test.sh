#!/bin/bash
# concord.py delta reviews: `--review-pr N --delta` reviews only the fix (the delta with function context, the open
# findings and the hunks, numbered) and a cheap delta can close a finding and cover a file. A finding closes only by a
# resolution (fixed yes, with evidence) of a review of a later head; a hunk is covered only when it is explained by a
# finding the same answer closes (closure follows the finding, not the file). No network: fake gh, bare origin, fake qwen.
#   D  a delta of a fix commit: meta, prompt, packet; refused with nothing new, with --files/--exclude, on a rebuilt branch
#   Q  the delta prompt: no color codes, a quoted file name, a byte that is not UTF-8; a pathspec-looking name is literal
#   S  a finding closes only by a resolution; a hunk is covered only when a closed finding explains it (also at high tier)
#   F  a cheap delta closes F1 and leaves F2 open; a later full review covers the file and closes nothing
#   B  the fix block is the whole delta context of a big file; a rewritten file needs a full review of its own while the
#      delta covers the others, and another reviewer's finding, entered with --findings, explains the fix it asked for
#   C  a delta chain: a delta that raises a new HIGH, then a delta that resolves it
#   E  a hunk starts at a hunk header only, not at a changed line that holds the text of a header
#   X  a delta that deletes a file shows its removed lines
#   L  a low-tier delta review is approve-only; a full review holds the newest approved plan once, a delta holds none
#   N  a delta covers only a file that was covered at its base
#   R  a rename lists both paths; a head missing from this clone gets a status
#   Y  credit never passes through a head where the file was binary
#   W  the context of a delta: the touched function whole, C signatures; a file the fix rewrites for the most part stays
#      out; a fix over the cap is refused
# Each section builds its own PRs, so any set of sections runs alone; run_all.sh starts the suite in parts this way.
# After the selected sections, one check finds no temporary ref left by the reviews and status calls they ran.
# Run: bash ~/.claude/concord/tests/delta_test.sh [D|Q|S|F|B|C|E|X|L|N|R|Y|W]...   (no letter = every section; exit 0 =
# every selected check passed)
. "$(dirname "$0")/lib.sh"; sections "D Q S F B C E X L N R Y W" "$@"; fixture
. "$SRC/tests/lib_pr.sh"; origin 'printf "x = 1\n" > a.py; printf "q = 1\n" > b.py'
# full N [ANSWER [ARGS]]: a full review of PR N at medium by an Opus reviewer, CLEAN without an ANSWER
full(){ local n=$1 ans=${2:-$T/clean.txt}; shift; [ $# = 0 ] || shift
  opus "$n" medium concord:reviewer-opus55 "$ans" "$@" || setup_failed "the full review of PR $n" "$T/rec.txt"; }
# parts of a delta answer: yes F1 F2 resolves each finding; by H1=F1 H2= names each hunk's explaining finding (none for H2)
yes(){ local f s=""; for f in "$@"; do s="$s, {\"finding\": \"$f\", \"fixed\": \"yes\", \"evidence\": \"its line is fixed\"}"; done; echo "[${s#, }]"; }
by(){ local h s=""; for h in "$@"; do s="$s, {\"hunk\": \"${h%%=*}\", \"explained_by\": \"${h#*=}\"}"; done; echo "[${s#, }]"; }
dans(){ printf 'REVIEW-JSON\n{"findings": [%s], "clauses": [], "tests": [], "verdict": "CLEAN", "resolutions": %s, "hunks": %s}\nEND-REVIEW-JSON\n' "${3:-}" "$1" "$2" > "$T/d.txt"; }
# delta N TIER RESOLUTIONS HUNKS [FINDINGS]: a delta packet of PR N, answered so by reviewer-delta, and the gate after it
delta(){ dans "$3" "$4" "${5:-}"; opus "$1" "$2" reviewer-delta "$T/d.txt" --delta || setup_failed "the delta of PR $1" "$T/rec.txt"; gate "$1"; }
entry(){ mj "$(dirname "$PK")/meta.json" '(m["reviews"][-1]["closed"], m["reviews"][-1]["explained_files"])'; }     # what the newest answer to PK closed and explained
# gate N: the gate's answer for PR N as it stored it, G: exit code, word, open findings; cov FILE...: each file's coverage
gate(){ st "$1"; tail -1 "$RUNS/ledger/pr$1.status.jsonl" > "$T/ev.json"; G="$RC $(mj "$T/ev.json" '" ".join([m["word"], *m["open_findings"]])')"; }
cov(){ mj "$T/ev.json" "', '.join(m['files'].get(f, 'no line') for f in '$*'.split())"; }

if sel D; then
echo "== a delta of a fix commit: meta, prompt, packet"
newpr 7 a.py 'x = 2' c.py 'c = 3'; H0=$(hd 7); full 7
pushpr 7 a.py 'x = 3'; C0=$(calls)
flash 7 fake/m --delta --tier medium; RC=$?; D1="$RUNS/$(prid)"; P="$D1/prompt.txt"
[ "$RC $(( $(calls) - C0 )) $(mj "$D1/meta.json" '(m["since"], m["delta_files"], m["head"])')" = "0 1 ('$H0', ['a.py'], '$(hd 7)')" ] \
  && ok "--delta: meta carries since/delta_files, one model call" || { bad "delta rc=$RC: $(mj "$D1/meta.json" 'm' | head -c 300)"; tail -3 "$T/out.txt"; }
grep -q "^+x = 3$" "$P" && grep -q "^diff --git a/a.py" "$P" && ! grep -q "^diff --git a/c.py" "$P" \
  && ok "delta prompt: fix-commit diff, only the touched file" || bad "delta prompt: $(grep -n 'Delta\|^diff --git' "$P" | head)"
$DP --review-pr 7 --delta --packet --repo "$R" > "$T/out.txt" 2>&1; RC=$?; PK=$(pkt)
[ $RC -eq 0 ] && grep -q "^+x = 3$" "$PK" && ! grep -q "^diff --git a/c.py" "$PK" && grep -q '^H1 a.py @@' "$PK" \
  && ok "--delta --packet writes a delta packet for an Opus reviewer: the fix diff, its hunk numbered H1" || { bad "delta packet rc=$RC"; tail -2 "$T/out.txt"; }
full 7; $DP --review-pr 7 --delta --packet --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ "$RC$(pkt)" = 2 ] && ok "--delta with nothing changed since the reviewed head: exit 2, no packet" || { bad "no-change delta rc=$RC"; tail -2 "$T/out.txt"; }
pushpr 7 a.py 'x = 6'; RCS=""
for flt in "--files a.py" "--exclude c.py"; do $DP --review-pr 7 --delta --packet $flt --repo "$R" > "$T/out.txt" 2>&1; RCS="$RCS$?$(pkt) "; done
[ "$RCS" = "2 2 " ] && ok "--delta with --files or --exclude: exit 2, no packet (a delta covers every changed file)" || { bad "--delta with a filter: $RCS"; tail -2 "$T/out.txt"; }
newpr 7 a.py 'x = 9'; C0=$(calls); flash 7 fake/m --delta; RC=$?
[ "$RC $(( $(calls) - C0 ))" = "2 0" ] && ok "--delta on a rebuilt branch (no reviewed ancestor): exit 2, no model call" || { bad "rebuilt delta rc=$RC"; tail -2 "$T/out.txt"; }
fi

if sel Q; then
echo "== the delta prompt keeps no color codes, a quoted file name, a byte that is not UTF-8 and a pathspec-looking file name"
newpr 13 "printf 't = 1\n' > 'q\"t.py'"; full 13
pushpr 13 "printf 't = 2\ncaf\351\n' > 'q\"t.py'"
git -C "$R" config color.diff always; git -C "$R" config color.ui always
flash 13 fake/m --delta --tier medium; RC=$?; P="$RUNS/$(prid)/prompt.txt"
git -C "$R" config --unset color.diff; git -C "$R" config --unset color.ui
[ $RC -eq 0 ] && ! grep -q "$(printf '\033')" "$P" && grep -q '^+t = 2$' "$P" && grep -qxF '+caf\xe9' "$P" \
  && ok "delta: a file name with a double quote keeps its diff, a Latin-1 byte shows as \\xe9, and the prompt has no color codes under color.ui=always" \
  || { bad "quoted name, byte or color rc=$RC"; tail -2 "$T/out.txt"; }
newpr 17 ':(top)a.py' 'evil = 1'; full 17
grep -q '^+evil = 1$' "$PK" && ok "a PR file named ':(top)a.py' is diffed literally (no pathspec magic)" || bad "pathspec magic hid a file from the review"
gate 17; [ "$G" = "0 REVIEWED" ] || setup_failed "PR 17 is not REVIEWED after a clean Opus review" "$T/out.txt"
pushpr 17 ':(top)a.py' 'evil = 2'; gate 17
[ "$G, $(cov ':(top)a.py')" = "1 UNREVIEWED, needs medium" ] \
  && ok "a file named ':(top)a.py' changed after its reviewed head needs a new review (no pathspec magic carries coverage)" || { bad "pathspec magic carried coverage: $G"; tail -3 "$T/out.txt"; }
fi

if sel S; then
echo "== a delta closes a finding only by a resolution; a hunk is covered only when a closed finding explains it"
OLD='policy(retries=2, timeout=10)'; NEW='policy(retries=3, timeout=60)'
newpr 81 a.py "$OLD" b.py "$OLD" c.py "$OLD" d.py "$OLD"
answer "$T/f.txt" "$(finding HIGH a.py), $(finding HIGH b.py), $(finding HIGH c.py), $(finding HIGH d.py)"; full 81 "$T/f.txt"
pushpr 81 a.py "$NEW" b.py "$NEW" c.py "$NEW" d.py "$NEW"
$DP --review-pr 81 --packet --delta --tier medium --repo "$R" > "$T/out.txt" 2>&1; PK=$(pkt); [ -n "$PK" ] || setup_failed "the delta packet of PR 81" "$T/out.txt"
# ans RESOLUTIONS HUNKS: one more answer to the packet PK; prints what its entry closed and explained
ans(){ dans "$1" "$2"; sign "$T/d.txt" "$PK"
  $DP --review-record "$(basename "$(dirname "$PK")")" --reviewer reviewer-delta --file "$T/d.txt" --repo "$R" > "$T/rec.txt" 2>&1; entry; }
S81=""; for r in '[]' '[{"finding": "F1", "fixed": "yes", "evidence": "a.py:1 ok"}, {"finding": "F1", "fixed": "no", "evidence": "a.py:1 the timeout moved"}]' \
  '[{"finding": "F1", "fixed": "unsure", "evidence": "a.py:1 maybe"}]' '[{"finding": "F1", "fixed": "yes", "evidence": ""}]'; do S81="$S81 $(ans "$r" "$(by H1=F1)")"; done
gate 81
[ "$S81, $G, $(cov a.py)" = " ([], []) ([], []) ([], []) ([], []), 1 FINDINGS OPEN F1 F2 F3 F4, needs medium" ] \
  && ok "no resolution, two that disagree, an unsure one and one without evidence: F1 stays open, and the hunk that names it is unexplained" \
  || { bad "closed and explained:$S81; gate $G; a.py $(cov a.py)"; tail -4 "$T/out.txt"; }
S81=$(ans "$(yes F1 F2 F3 F4)" '[{"hunk": "H1", "explained_by": "", "change": "timeout 10 to 60"}, {"hunk": "H3", "explained_by": "F3"}, {"hunk": "H3", "explained_by": ""}, {"hunk": "H4", "explained_by": "F4"}]')
gate 81
[ "$S81, $G, $(cov a.py b.py c.py d.py)" = "(['F1', 'F2', 'F3', 'F4'], ['d.py']), 1 UNREVIEWED, needs medium, needs medium, needs medium, medium by reviewer-opus55" ] \
  && ok "the four findings close; a hunk left unexplained, one the answer omits and one it lists twice leave their files uncovered, the explained one covers its file" \
  || { bad "closed and explained: $S81; gate $G; $(cov a.py b.py c.py d.py)"; tail -4 "$T/out.txt"; }
newpr 87 a.py "$OLD" b.py "$OLD"; answer "$T/f.txt" "$(finding HIGH a.py), $(finding MEDIUM b.py)"; full 87 "$T/f.txt"
pushpr 87 a.py "$NEW" b.py "$NEW"; delta 87 medium "$(yes F1 F2)" "$(by H1=F1 H2=F2)"
[ "$G" = "0 REVIEWED" ] && ok "a delta that resolves an open HIGH and an open MEDIUM, each explaining the hunk of its fix: both files are covered (REVIEWED, exit 0)" \
  || { bad "explained fixes: $G, $(entry)"; tail -4 "$T/out.txt"; }
# a high-tier file also needs a review from another model family; a reviewer-delta (Claude) delta carries that one too
printf -- '- Risk floor high: a.py\n' > "$T/concord/repo-notes/clone.md"
newpr 89 a.py "$OLD"; answer "$T/f.txt" "$(finding HIGH a.py)"
opus 89 high concord:reviewer-opus55 "$T/f.txt" && flash 89 fake/m --tier high || setup_failed "the reviews of PR 89" "$T/out.txt"
pushpr 89 a.py "$NEW"; delta 89 high "$(yes F1)" "$(by H1=F1)"
[ "$G $(mj "$T/ev.json" 'm["tier"]')" = "0 REVIEWED high" ] && ok "high tier: a delta that explains the fix carries the flash review of the reviewed head as well (REVIEWED at high, exit 0)" \
  || { bad "high-tier carry: $G"; tail -4 "$T/out.txt"; }
rm -f "$T/concord/repo-notes/clone.md"
fi

if sel F; then
echo "== a cheap delta closes F1 and leaves F2 open; a later full review covers the file but closes nothing"
newpr 88 f.py 'retries = 2\ntimeout = 10' g.py 'g = 1'; answer "$T/f.txt" "$(finding HIGH f.py 1), $(finding HIGH f.py 2)"; full 88 "$T/f.txt"
pushpr 88 f.py 'retries = 3\ntimeout = 99'; delta 88 medium "$(yes F1)" "$(by H1=)"; full 88 "$T/clean.txt" --files f.py; gate 88
[ "$G, $(cov f.py)" = "1 FINDINGS OPEN F2, medium by reviewer-opus55" ] \
  && ok "F1 stays closed and F2 open after a later full review of f.py at the same head, which covers the file at its tier" || { bad "two findings: $G, $(cov f.py)"; tail -5 "$T/out.txt"; }
fi

if sel B; then
echo "== the fix block is the whole delta context; a rewritten file needs a full review of its own; an outside finding"
printf '%s\n' "open('big.py', 'w').write(''.join('v_%04d = %r\\n' % (i, 'x' * 30) for i in range(2000)))" > "$T/gen.py"
newpr 9 "python3 $T/gen.py; printf 's = 1\\n' > s.py"; full 9
pushpr 9 "sed -i.bak 's/^v_1999 = .*/v_1999 = 0/' big.py && rm big.py.bak"
flash 9 fake/m --delta --dry-run --tier medium; RC=$?; P=$(after "DRY RUN PR REVIEW"); P="$RUNS/${P%:}/prompt.txt"
[ $RC -eq 0 ] && grep -q "^+v_1999 = 0$" "$P" && grep -q "^ v_1998 = " "$P" && grep -qE '^H1 big.py @@' "$P" && [ "$(grep -c '^diff --git a/big.py' "$P")" = 1 ] && [ "$(grep -c '^[+ ]v_' "$P")" -lt 100 ] \
  && ok "big PR file: one prompt, the fix block alone with its numbered hunk and a few lines of context, not the file's whole change" \
  || { bad "fix block rc=$RC, $(grep -c '^[+ ]v_' "$P") lines of big.py"; tail -3 "$T/out.txt"; }
pushpr 9 "sed -i.bak 's/x/y/g' big.py && rm big.py.bak"; C0=$(calls); flash 9 fake/m --delta --tier medium; RC=$?
[ "$RC $(( $(calls) - C0 ))" = "2 0" ] && has "big.py" && ok "every line of big.py rewritten: --delta refuses (exit 2), no model call" || { bad "rewrite rc=$RC"; tail -3 "$T/out.txt"; }
pushpr 9 s.py 's = 2'          # the fix of another reviewer's finding, beside the rewritten big.py
printf '[{"path": "other.py", "severity": "HIGH", "problem": "s must be 2", "repro": "python3 s.py"}]' > "$T/fi.json"
$DP --review-pr 9 --delta --packet --findings "$T/fi.json" --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ "$RC $(mj "$RUNS/ledger/pr9.json" 'm["findings"]')" = "2 []" ] && has "other.py" \
  && ok "--findings with a path outside the PR diff: exit 2, no ledger entry" || { bad "outside path rc=$RC"; tail -3 "$T/out.txt"; }
sed 's/other.py/s.py/' "$T/fi.json" > "$T/fi2.json"
for _ in 1 2; do $DP --review-pr 9 --delta --packet --findings "$T/fi2.json" --reviewer codex --repo "$R" > "$T/out.txt" 2>&1; done
[ "$(mj "$RUNS/ledger/pr9.json" '[(f["id"], f["severity"], f["path"], f["reviewer"]) for f in m["findings"]]')" = "[('F1', 'HIGH', 's.py', 'codex')]" ] \
  && ok "--findings enters the outside finding in the PR's ledger under its reviewer, once over a retried command" || { bad "ledger: $(mj "$RUNS/ledger/pr9.json" 'm["findings"]' | head -c 300)"; tail -3 "$T/out.txt"; }
delta 9 medium "$(yes F1)" "$(by H1=F1)"
[ "$G, $(cov s.py big.py)" = "1 UNREVIEWED, medium by reviewer-opus55, needs medium" ] \
  && ok "the delta covers s.py, its fix explained by the outside finding; the rewritten big.py alone still needs medium" || { bad "delta beside a rewrite: $G, $(cov s.py big.py)"; tail -4 "$T/out.txt"; }
full 9 "$T/clean.txt" --files big.py; gate 9
[ "$G" = "0 REVIEWED" ] && ok "a full review of big.py alone then makes the head REVIEWED (exit 0)" || { bad "full review of the rewrite: $G"; tail -4 "$T/out.txt"; }
newpr 9 b.py 'b = 1' t.py 't = 1'      # a rebuilt history without s.py
$DP --review-pr 9 --packet --tier medium --files b.py --repo "$R" > "$T/out.txt" 2>&1; PK=$(pkt)
grep 'F1 \[HIGH\] s.py' "$PK" 2>/dev/null | grep -qF 'input python3 s.py' \
  && ok "after a force-push that drops s.py, a review of any file lists the outside finding, with its text reproduction" || { bad "carried outside finding"; tail -3 "$T/out.txt"; }
fi

if sel C; then
echo "== a delta chain: a delta that raises a new HIGH, then a delta that resolves it"
newpr 91 a.py 'policy(retries=2)'; answer "$T/f.txt" "$(finding HIGH a.py)"; full 91 "$T/f.txt"
pushpr 91 a.py 'policy(retries=3)'; delta 91 medium "$(yes F1)" "$(by H1=F1)" "$(finding HIGH a.py 1 "no timeout at all")"
[ "$G" = "1 FINDINGS OPEN F2" ] && ok "a delta answer that closes F1 and raises a new HIGH: FINDINGS OPEN naming the new finding (F2), not F1" || { bad "new HIGH in a delta: $G"; tail -4 "$T/out.txt"; }
pushpr 91 a.py 'policy(retries=3, timeout=30)'; delta 91 medium "$(yes F2)" "$(by H1=F2)"
[ "$G" = "0 REVIEWED" ] \
  && ok "full review at H0, a delta at H1 and a delta at H2, each explaining every hunk by a finding it closes: REVIEWED at H2 (exit 0)" || { bad "delta chain: $G"; tail -4 "$T/out.txt"; }
fi

if sel E; then
echo "== hunks split on header lines only: a changed line may hold the text of a header, also after a form feed or a lone CR"
cat > "$T/gen_h.py" <<'PY'
import sys
fix = sys.argv[1:] == ["fix"]
for name, before in (("h1.py", ""), ("h2.py", "\f"), ("h3.py", "\r")):
    lines = ["def f():", f"    s = '{before + 'diff --git a/x b/x' if fix else 'old'}'", "    return s", "", "def h():"]
    lines += [f"    v{i} = {i}" for i in range(30)] + ["    return 0", "", "def g():", f"    t = '{before + '@@ -1 +1 @@' if fix else 'old'}'", "    return t", ""]
    open(name, "w", newline="").write("\n".join(lines))
PY
newpr 95 "python3 $T/gen_h.py"; answer "$T/f.txt" "$(finding HIGH h1.py 2)"; full 95 "$T/f.txt"
pushpr 95 "python3 $T/gen_h.py fix"; delta 95 medium "$(yes F1)" "$(by H1=F1)"
[ "$(mj "$(dirname "$PK")/meta.json" '" ".join(v["file"] for v in m["hunks"].values())')" = "h1.py h1.py h2.py h2.py h3.py h3.py" ] \
  && ok "a changed line that holds 'diff --git a/x b/x' or '@@ -1 +1 @@', alone, after a form feed or after a lone CR, does not split the fix block: both hunks of each file are numbered" \
  || bad "hunks: $(mj "$(dirname "$PK")/meta.json" 'm["hunks"]' | head -c 400)"
[ "$(entry), $G, $(cov h1.py)" = "(['F1'], []), 1 UNREVIEWED, needs medium" ] \
  && ok "an answer that explains one of a file's two hunks leaves the file uncovered (UNREVIEWED, exit 1)" || { bad "H1-only answer: $(entry), $G, $(cov h1.py)"; tail -3 "$T/out.txt"; }
fi

if sel X; then
echo "== a delta that deletes a file shows its removed lines"
newpr 98 keep.py 'k = 1' gone.py 'g = 1\ng2 = 2'; full 98
pushpr 98 "git rm -q gone.py; printf 'k = 2\n' > keep.py"
$DP --review-pr 98 --delta --packet --repo "$R" > "$T/out.txt" 2>&1; RC=$?; PK=$(pkt)
[ "$RC $(mj "$(dirname "$PK")/meta.json" 'sorted(m["delta_files"])')" = "0 ['gone.py', 'keep.py']" ] && grep -qx -- '-g = 1' "$PK" && grep -qx -- '-g2 = 2' "$PK" \
  && ok "the delta packet shows the lines a deleted file lost (the reviewer sees what was removed)" || { bad "deleted file's lines missing from the delta packet, rc=$RC"; tail -3 "$T/out.txt"; }
fi

if sel L; then
echo "== a low-tier delta review is approve-only like a low-tier full review; one plan text per full review, none per delta"
VERDICT=PASS runpr 99 low a.py "printf 'x = 99\n' > a.py"
opus 99 low concord:reviewer-opus55 "$T/clean.txt" || setup_failed "PR 99 low review" "$T/out.txt"
# the fix commit is a second low run that passed, so the runs account for a.py's whole change and the needed tier stays low;
# it follows the plan's second revision
( set -e; cd "$R"; git fetch -q origin refs/pull/99/head; git checkout -qb pr99 FETCH_HEAD; sed -i.bak 's/PLAN-MARK-99/PLAN-MARK-NEW/' .claude/PLAN_99.md ) || setup_failed "branch pr99 fix"
approve .claude/PLAN_99.md "$R"
FAKE_ACTIONS='printf "x = 100\n" > a.py' $DP 1 --plan .claude/PLAN_99.md --via qwen --model fake/m --no-baseline --repo "$R" > "$T/out.txt" 2>&1
$DP --verdict "$(rid)" PASS --repo "$R" > "$T/v99.txt" 2>&1 || setup_failed "the fix run for PR 99 and its PASS" "$T/v99.txt"
( set -e; cd "$R"; git add -A; git commit -qm "fix 99"; git push -q origin HEAD:refs/pull/99/head; git checkout -q main; git branch -qD pr99 ) || setup_failed "commit fix 99"
prjson 99; answer "$T/medium.txt" "$(finding MEDIUM a.py)"
FAKE_JSON=$T/medium.txt flash 99 fake/m --delta --tier low; RC=$?; RD="$RUNS/$(prid)"
[ "$RC $(mj "$RD/meta.json" '(m["tier"], bool(m["since"]), m["reviews"][-1]["verdict"], m["reviews"][-1]["mediums"])')" = "0 ('low', True, 'CLEAN', 0)" ] \
  && grep -q '^\[NOTE\] a.py:L1: wrong constant' "$(mj "$RD/meta.json" 'm["reviews"][-1]["report"]')" \
  && ok "a low-tier delta review's MEDIUM is kept as a note and the verdict is CLEAN" || { bad "low-tier delta MEDIUM: rc=$RC $(mj "$RD/meta.json" 'm["reviews"]' | head -c 400)"; tail -3 "$T/out.txt"; }
$DP --review-pr 99 --packet --tier low --repo "$R" > "$T/out.txt" 2>&1; PK=$(pkt)
[ -f "$PK" ] && [ "$(grep -c 'PLAN-MARK-NEW' "$PK")" = 1 ] && ! grep -q 'PLAN-MARK-99' "$PK" && ! grep -q 'PLAN-MARK' "$RD/prompt.txt" \
  && ok "a full review of two runs' work holds their plan once, at its newest approved revision; the delta held no plan text" \
  || { bad "plan texts: full $(grep -o 'PLAN-MARK-[A-Z0-9]*' "$PK" | tr '\n' ' '), delta $(grep -o 'PLAN-MARK-[A-Z0-9]*' "$RD/prompt.txt" | tr '\n' ' ')"; }
fi

if sel N; then
echo "== a delta covers only a file that was covered at its base"
# b.py was in the PR when only a.py was read, n.py is new in the fix; F2 names no file of the PR, so it can explain any hunk
newpr 100 a.py 'a = 1' b.py 'q = 2'; answer "$T/f.txt" "$(finding HIGH a.py), $(finding HIGH elsewhere.py)"; full 100 "$T/f.txt" --files a.py
pushpr 100 a.py 'a = 2' b.py 'q = 3' n.py 'n = 1'; delta 100 medium "$(yes F1 F2)" "$(by H1=F1 H2=F2 H3=F2)"
[ "$(entry), $G, $(cov a.py b.py n.py)" = "(['F1', 'F2'], ['a.py', 'b.py', 'n.py']), 1 UNREVIEWED, medium by reviewer-opus55, needs medium, needs medium" ] \
  && ok "every hunk explained by a closed finding: a.py, covered at H0, stays covered; b.py, which no review read, and n.py, new since H0, still need medium" \
  || { bad "files uncovered at the delta's base: $(entry), $G, $(cov a.py b.py n.py)"; cat "$T/out.txt"; }
full 100 "$T/clean.txt" --files 'b.py,n.py'; gate 100
[ "$G" = "0 REVIEWED" ] && ok "a full review of b.py and n.py at medium covers them: REVIEWED (exit 0)" || { bad "review of the two files: $G"; cat "$T/out.txt"; }
fi

if sel R; then
echo "== a rename lists both paths; a head missing from this clone still gets a status"
newpr 20 b.py 'q = 2'; full 20; pushpr 20 "git mv b.py bb.py"; gate 20
[ "$(mj "$T/ev.json" 'sorted(m["files"])')" = "['b.py', 'bb.py']" ] \
  && ok "--no-renames: a rename lists the old and the new path, each with its own status line" || { bad "rename status lines"; cat "$T/out.txt"; }
newpr 14 m14.py 'm = 14'
mkdir -p "$RUNS/pr14-deadbeef-gone"; printf 'VERDICT: CLEAN\n' > "$RUNS/pr14-deadbeef-gone/report.md"
printf '{"kind": "pr-review", "pr": 14, "head": "%s", "tier": "medium", "run_id": "pr14-deadbeef-gone", "reviews": [%s]}\n' \
  "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef" '{"reviewer": "reviewer-opus55", "verdict": "CLEAN", "blockers": 0, "highs": 0,
  "report": "'"$RUNS/pr14-deadbeef-gone/report.md"'", "at": "2999-01-01T00:00:00+00:00"}' > "$RUNS/pr14-deadbeef-gone/meta.json"
gate 14
[ "$G" = "1 UNREVIEWED" ] && ok "--pr-status: a reviewed head missing from this clone gets a status (UNREVIEWED, exit 1)" || { bad "missing head: $G"; cat "$T/out.txt"; }
fi

if sel Y; then
echo "== credit never passes through a head where the file was binary: text, then binary, then text with an explained delta"
newpr 101 t101.txt 'v = 1'; answer "$T/f.txt" "$(finding HIGH t101.txt)"; full 101 "$T/f.txt"
pushpr 101 "printf 'v\\0\\n' > t101.txt"; full 101
pushpr 101 t101.txt 'v = 2'; delta 101 medium "$(yes F1)" "$(by H1=F1)"
[ "$(entry), $G, $(cov t101.txt)" = "(['F1'], ['t101.txt']), 1 UNREVIEWED, needs medium" ] \
  && ok "a delta that explains every hunk of a file that was binary at the reviewed head below it: the file gets no credit (UNREVIEWED, exit 1)" \
  || { bad "credit passed through the binary head: $(entry), $G, $(cov t101.txt)"; cat "$T/out.txt"; }
fi

if sel W; then
echo "== the context of a delta; a file that the fix rewrites for the most part stays out of it; the cap of a fix"
cat > "$T/gen_w.py" <<'PY'
import sys
fix = sys.argv[1:] == ["fix"]
def put(name, text):
    open(name, "w").write(text)
def fn(i):              # 45 of these are over 12,000 characters; the fix changes one line of fn_5
    return f"def fn_{i}(x):\n" + "".join(f"    v{j} = x + {j}{'0' if fix and (i, j) == (5, 14) else ''}\n" for j in range(16)) + "    return v15\n"
def rows(name, changed):
    put(name, "".join(f"w_{i:04d} = {int(fix and i < changed)}\n" for i in range(60)))
put("f.py", f"def one():\n    a = {10 if fix else 1}\n    b = 2\n    c = 3\n    d = 4\n    e = 5\n    return a\n\n\ndef two():\n    return 2\n")
put("p.py", "\n\n".join(fn(i) for i in range(45)))
put("m.c", f"int f(int x)\n{{\n  int y = 0;\nretry:\n  y++;\n  if (y < x) goto retry;\n  return y{' + 1' if fix else ''};\n}}\n")
put("t.py", "u1 = 1\nu2 = 2\nu3 = 3\n" if fix else "t1 = 1\nt2 = 2\nt3 = 3\n")
rows("r.py", 40); rows("q.py", 15)
if fix:
    put("n.c", "int b;\n"); rows("n.py", 0)
PY
newpr 31 "python3 $T/gen_w.py"; full 31; pushpr 31 "python3 $T/gen_w.py fix"; C0=$(calls)
flash 31 fake/m --delta --tier medium; RC=$?; RD="$RUNS/$(prid)"; P="$RD/prompt.txt"
[ "$RC $(( $(calls) - C0 )) $(mj "$RD/meta.json" '" ".join(m["delta_files"])')" = "0 1 f.py m.c n.c n.py p.py q.py t.py" ] \
  && ok "--delta leaves out r.py alone, 40 of whose 60 lines the fix rewrote; 15 of 60 lines, a whole 3-line file and new files stay in it" \
  || { bad "rewritten files rc=$RC: $(mj "$RD/meta.json" 'm["delta_files"]')"; tail -3 "$T/out.txt"; }
grep -q '^+    a = 10$' "$P" && grep -q '^     return a$' "$P" && ! grep -q '^[+ ]    return 2$' "$P" && [ "$(grep -c '^diff --git a/f.py' "$P")" = 1 ] \
  && grep -qE "git diff [0-9a-f]{40}\.\.\.$(hd 31) -- " "$P" \
  && ok "delta prompt: the fix diff carries the touched function as context, not the file's full PR change, whose command it names" || bad "function context: $(grep -n '^[-+ @]' "$P" | head -20)"
grep -q '^+    v14 = x + 140$' "$P" && grep -q '^ def fn_5(x):$' "$P" && ! grep -q '^ def fn_4(x):$' "$P" \
  && ok "a small touched function of a file over 12,000 characters is shown whole, the function before it is not" || bad "function of a big file: $(grep -n '^ def fn' "$P" | head)"
grep -q '^+  return y + 1;$' "$P" && grep -q '^ int f(int x)$' "$P" && ok "a C function with a label keeps its signature as context (diff=cpp)" || bad "cpp driver: $(grep -n '^[-+ @]' "$P" | head -12)"
full 31 "$T/clean.txt" --files r.py; pushpr 31 "python3 -c \"open('huge.py', 'w').write(''.join('h_%05d = 0\\\\n' % i for i in range(30000)))\""; C0=$(calls)
flash 31 fake/m --delta --tier medium; RC=$?
[ "$RC $(( $(calls) - C0 ))" = "2 0" ] && ok "--delta: a fix diff over the cap refuses (exit 2), no model call" || { bad "huge fix rc=$RC"; tail -3 "$T/out.txt"; }
fi

# every review and status call of the selected sections deletes its temporary refs
[ -z "$(git -C "$R" for-each-ref refs/review/)" ] && ok "no temp refs left behind by status or delta reviews" || bad "refs left: $(git -C "$R" for-each-ref refs/review/)"

finish
