#!/bin/bash
# concord.py fix-round review cost: a fix commit is reviewed as a delta whatever files it touches, with the touched
# functions as context instead of each file's full PR change; a file the fix rewrites for the most part stays out of the
# delta and needs a full review of its own. No network: fake gh, bare origin, fake qwen reviewer.
# Run: bash ~/.claude/concord/tests/fixreview_test.sh   (exit 0 = all passed).
. "$(dirname "$0")/lib.sh"; fixture
# gen.py NAME COUNT PREFIX: a file of COUNT lines "PREFIX_0000 = 0"
printf '%s\n' 'import sys' 'n, k, p = sys.argv[1], int(sys.argv[2]), sys.argv[3]' \
  "open(n, 'w').write(''.join('%s_%04d = 0\\n' % (p, i) for i in range(k)))" > "$T/gen.py"
. "$SRC/tests/lib_pr.sh"; origin '
  printf "x = 1\n" > a.py; printf "t1 = 1\nt2 = 2\nt3 = 3\n" > t.py; python3 "$T/gen.py" r.py 60 r
  printf "def one():\n    a = 1\n    b = 2\n    c = 3\n    d = 4\n    e = 5\n    return a\n\n\ndef two():\n    return 2\n" > f.py
  mkdir tests; printf "def test_a():\n    assert True\n" > tests/test_a.py'
# review N: a clean full review of PR N by an Opus reviewer (the base of a delta)
review(){ opus "$1" medium concord:reviewer-opus55 "$T/clean.txt" || setup_failed "review of PR $1" "$T/out.txt"; }
# delta N: a delta review of PR N by the fake reviewer; sets RC and RD (its run dir)
delta(){ flash "$1" fake/m --delta --tier medium; RC=$?; RD="$RUNS/$(prid)"; }

echo "== a fix touching files no finding names is a delta, with the touched function as context"
newpr 21 "sed -i.bak 's/return 2/return 3/' f.py && rm f.py.bak; printf 'x = 2\n' > a.py"; A0=$(hd 21)
review 21
pushpr 21 "sed -i.bak 's/a = 1/a = 10/' f.py && rm f.py.bak; printf 'def test_f():\n    assert True\n' > tests/test_f.py"; A1=$(hd 21)
C0=$(calls); delta 21; D="$RD"
[ $RC -eq 0 ] && [ "$(mj "$D/meta.json" '(m["since"], m["delta_files"])')" = "('$A0', ['f.py', 'tests/test_f.py'])" ] && [ "$(calls)" = $((C0 + 1)) ] \
  && ok "--delta accepted: since, both files, one model call" || { bad "delta rc=$RC: $(mj "$D/meta.json" '(m.get("since"), m.get("delta_files"))')"; tail -3 "$T/out.txt"; }
P="$D/prompt.txt"
grep -q "^Changed since the last reviewed head ${A0:0:8}" "$P" && grep -q '^+    a = 10$' "$P" && grep -q '^     return a$' "$P" \
  && ok "delta prompt: the fix diff carries the touched function as context" || bad "function context: $(grep -n '^[-+ @]' "$P" | head -20)"
! grep -q '^+    return 3$' "$P" && ! grep -q '^-    return 2$' "$P" \
  && ok "delta prompt: no full PR change of the touched file" || bad "full PR change still in the delta prompt"
grep -qE "^Full PR change of a file, when the function context is not enough: git diff [0-9a-f]{40}\.\.\.${A1} -- <file>$" "$P" \
  && ok "delta prompt: names the command for a file's full PR change" || bad "no full-change pointer: $(grep -n 'Full PR' "$P")"

echo "== only a file that the fix rewrites for the most part needs a full review"
newpr 22 "printf 'x = 3\n' > a.py"; B0=$(hd 22); review 22
pushpr 22 "sed -i.bak '1,40s/= 0/= 1/' r.py && rm r.py.bak; python3 $T/gen.py n.py 100 n"
C0=$(calls); delta 22
[ $RC -eq 0 ] && has "r.py rewritten since ${B0:0:8} (40+/40- of 60 lines)" && [ "$(mj "$RD/meta.json" 'm["delta_files"]')" = "['n.py']" ] \
  && [ "$(calls)" = $((C0 + 1)) ] && ok "--delta: 40 of 60 lines of r.py rewritten -> the delta leaves r.py out, names it and reads the rest" \
  || { bad "rewrite rc=$RC: $(mj "$RD/meta.json" 'm["delta_files"]')"; tail -3 "$T/out.txt"; }
newpr 23 "printf 'x = 5\n' > a.py"; review 23
pushpr 23 "sed -i.bak '1,15s/= 0/= 2/' r.py && rm r.py.bak; printf 'u1 = 1\nu2 = 2\nu3 = 3\n' > t.py; python3 $T/gen.py n.py 100 n"
delta 23
[ $RC -eq 0 ] && [ "$(mj "$RD/meta.json" 'm["delta_files"]')" = "['n.py', 'r.py', 't.py']" ] \
  && ok "--delta accepts 15 of 60 lines, a fully changed 3-line file and a new file" || { bad "small edits rc=$RC"; tail -3 "$T/out.txt"; }

echo "== function context falls back to 10 lines; an oversized fix still refuses"
newpr 30 "python3 $T/gen.py big.py 2000 v; printf 's = 1\n' > s.py"; review 30
pushpr 30 "sed -i.bak 's/^v_1999 = 0/v_1999 = 1/' big.py && rm big.py.bak"; delta 30; P="$RD/prompt.txt"
[ $RC -eq 0 ] && grep -q '^+v_1999 = 1$' "$P" && grep -q '^ v_1989 = 0$' "$P" && ! grep -q 'v_0000' "$P" \
  && grep -q '^\[function context of big.py over 12,000 chars; 10 lines of context shown\]$' "$P" \
  && ok "--delta: function context over 12,000 chars -> 10 lines of context, marked" || { bad "fallback rc=$RC: $(grep -n 'function context\|^@@' "$P" | head)"; tail -3 "$T/out.txt"; }
pushpr 30 "python3 $T/gen.py huge.py 30000 h"; delta 30
[ $RC -eq 2 ] && has "fix diff since" && has "over the 300,000 cap; run a full review" \
  && ok "--delta: a fix diff over the cap refuses (exit 2)" || { bad "huge fix rc=$RC"; tail -3 "$T/out.txt"; }

echo "== the 12,000-char cap is on a file's function context, not on the file; C/C++ use the cpp driver"
cat > "$T/genfn.py" <<'EOF'
import sys
n, k = sys.argv[1], int(sys.argv[2])
fn = lambda i: "def fn_%d(x):\n%s    return v15\n" % (i, "".join("    v%d = x + %d\n" % (j, j) for j in range(16)))
open(n, "w").write("\n\n".join(fn(i) for i in range(k)))
EOF
newpr 31 "python3 $T/genfn.py p.py 45"; review 31
pushpr 31 "sed -i.bak '116s/= x + 14$/= x + 140/' p.py && rm p.py.bak"; delta 31; P="$RD/prompt.txt"
[ $RC -eq 0 ] && grep -q '^+    v14 = x + 140$' "$P" && grep -q '^ def fn_5(x):$' "$P" && ! grep -q '^ def fn_4(x):$' "$P" \
  && ! grep -q 'function context of p.py' "$P" \
  && ok "--delta: a 12,723-char file with a small touched function keeps -W, no marker" || { bad "big file -W rc=$RC: $(grep -n 'function context\|^@@' "$P" | head)"; tail -3 "$T/out.txt"; }
newpr 32 "printf 'int f(int x)\n{\n  int y = 0;\nretry:\n  y++;\n  if (y < x) goto retry;\n  return y;\n}\n' > m.c"; review 32
pushpr 32 "sed -i.bak 's/  return y;/  return y + 1;/' m.c && rm m.c.bak; printf 'int b;\n' > n.c"; delta 32; P="$RD/prompt.txt"
[ $RC -eq 0 ] && ! has "Traceback" && [ "$(mj "$RD/meta.json" 'm["delta_files"]')" = "['m.c', 'n.c']" ] \
  && ok "--delta: a fix that adds a new C file beside a change to an old one: no crash, both in the delta" || { bad "new file rc=$RC: $(mj "$RD/meta.json" 'm.get("delta_files")')"; tail -3 "$T/out.txt"; }
[ $RC -eq 0 ] && grep -q '^+  return y + 1;$' "$P" && grep -q '^ int f(int x)$' "$P" \
  && ok "--delta: a C function with a label keeps its signature as context (diff=cpp)" || { bad "cpp driver rc=$RC: $(grep -n '^[-+ @]' "$P" | head -12)"; tail -3 "$T/out.txt"; }

finish
