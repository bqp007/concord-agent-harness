#!/bin/bash
# Run every *_test.sh and *_test.py of Concord in parallel (each suite uses its own temp dir and fake HOME). The longest
# suites run in parts, each part a job of its own that is given its sections as arguments (see parts below), so the
# whole run takes about as long as the longest job instead of the longest suite. Before anything runs, each split
# suite's parts are checked against the sections it lists with --sections: every section in exactly one part.
# Prints one summary line per job with its seconds and its SKIP lines (a check that cannot run here, such as one that
# needs local port binding in a sandbox), then each failing job's FAIL lines, or the last lines of its log when it has
# no FAIL line (a suite that stopped before its checks, or crashed). A job fails when its suite fails, prints
# no summary line, or runs no check without saying why in a SKIP line. Exit 0 only when every job passed; exit 2 when
# the parts do not cover a suite.
# Run: bash ~/.claude/concord/tests/run_all.sh
set -u
DIR="$(cd "$(dirname "$0")" && pwd -P)"
OUT="$(mktemp -d "${TMPDIR:-/tmp}/run-all.XXXXXX")"
trap 'rm -rf "$OUT"' EXIT
# parts SUITE: the suite's parts, separated by "|", each a list of its sections; nothing for a suite that runs whole.
# Sections that share fixtures stay in one part (prgate's 16 reads PR 113 of its 13).
parts(){ case $1 in
  cpptools_test) echo "3|4 8 3b 2";;
  prgate_test) echo "1 2 3 4 5 7 9 21|8 11 12|13 14 15 16 17 18 19 20|22 23";;
  papers_test) echo "N F A S R H|G|P";;
  govern_live_test) echo "D|S L O R";;
  govern_steer_test) echo "A B|C F|S J R D P V|W";;
  worktree_test) echo "N F B L|G O C";;
  delta_test) echo "S E C F N W|D Q B X L R Y";;
  guards_test) echo "I E F V R K P S U C|D N H X T";;
esac; }
for t in "$DIR"/*_test.sh; do
  n=$(basename "$t" .sh); p=$(parts "$n"); [ -n "$p" ] || continue
  want=$(bash "$t" --sections | tr ' ' '\n' | grep . | sort | tr '\n' ' ')
  got=$(printf '%s' "$p" | tr '| ' '\n\n' | grep . | sort | tr '\n' ' ')
  [ -n "$want" ] && [ "$want" = "$got" ] || { echo "run_all.sh: the parts of $n name '$got'; the suite's sections are '$want'"; exit 2; }
done
start=$(date +%s)
JOBS=()
for t in "$DIR"/*_test.sh "$DIR"/*_test.py; do
  n=$(basename "${t%.*}"); p=$(parts "$n")
  if [ -z "$p" ]; then JOBS+=("$n"); else IFS='|' read -r -a ps <<< "$p"; for s in "${ps[@]}"; do JOBS+=("$n:$s"); done; fi
done
i=0
for j in "${JOBS[@]}"; do
  i=$((i + 1)); n=${j%%:*}; secs=""; [ "$n" = "$j" ] || secs=${j#*:}
  run=(bash "$DIR/$n.sh"); [ -f "$DIR/$n.sh" ] || run=(python3 "$DIR/$n.py")
  # $secs is split into one argument per section on purpose
  ( s=$(date +%s); "${run[@]}" $secs > "$OUT/$i.log" 2>&1; echo "$? $(( $(date +%s) - s ))" > "$OUT/$i.rc" ) &
done
wait
rc_all=0; i=0
for j in "${JOBS[@]}"; do
  i=$((i + 1)); read -r rc took < "$OUT/$i.rc"; name=${j%%:*}; [ "$name" = "$j" ] || name="$name [${j#*:}]"
  summary=$(grep -E '^passed [0-9]+, failed [0-9]+' "$OUT/$i.log" | tail -1); skips=$(grep -c '^  SKIP' "$OUT/$i.log")
  note=""; [ "$skips" = 0 ] || note="  ($skips SKIP)"
  case "$summary" in
    "") [ "$rc" != 0 ] || rc=1;;
    "passed 0, failed 0"*) [ "$skips" != 0 ] || { [ "$rc" != 0 ] || rc=1; note="  (no check ran)"; };;
  esac
  echo "$rc $took" > "$OUT/$i.rc"; [ "$rc" = 0 ] || rc_all=1
  printf '%-40s %s  %4ss%s%s\n' "$name" "${summary:-no summary line}" "$took" "$note" "$([ "$rc" = 0 ] || echo "  (exit $rc)")"
done
i=0
for j in "${JOBS[@]}"; do
  i=$((i + 1)); read -r rc took < "$OUT/$i.rc"; name=${j%%:*}; [ "$name" = "$j" ] || name="$name [${j#*:}]"
  [ "$rc" = 0 ] && continue
  echo "== $name failures"
  if grep -qE '^  FAIL' "$OUT/$i.log"; then grep -E '^  FAIL' "$OUT/$i.log" | head -20
  else echo "  (no FAIL line; the log ends:)"; tail -15 "$OUT/$i.log" | sed 's/^/  | /'; fi
done
echo "all suites: $([ $rc_all = 0 ] && echo PASS || echo FAIL) in $(( $(date +%s) - start ))s"
exit $rc_all
