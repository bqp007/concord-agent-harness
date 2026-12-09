#!/bin/bash
# The suites' shared fixture. A suite sources it first, names its sections when it has any, and makes its fixture:
#   . "$(dirname "$0")/lib.sh"; sections "A B C" "$@"; fixture
# Its last line is `finish`. Nothing here depends on how the dispatcher stores plan approvals or review answers.
set -u
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"     # the concord folder the suite belongs to
pass=0; fail=0
ok(){ pass=$((pass+1)); echo "  ok   $1"; }
bad(){ fail=$((fail+1)); echo "  FAIL $1"; }
finish(){ echo "passed $pass, failed $fail"; [ "$fail" = 0 ]; }
setup_failed(){ echo "setup failed: $1"; shift; [ $# = 0 ] || cat "$@"; exit 1; }            # WHAT [FILE to show...]

# sections "A B C" [SECTION...]: this call runs the named sections (all of them when none is named); sel S: whether S is
# one of them. --sections prints them all; an unknown one exits 2.
sections(){ local all=$1 s; shift; [ "${1:-}" != --sections ] || { echo "$all"; exit 0; }
  SEL=" ${*:-$all} "
  for s in $SEL; do case " $all " in *" $s "*) ;; *) echo "unknown section $s (sections: $all)" >&2; exit 2;; esac; done; }
sel(){ case "$SEL" in *" $1 "*) return 0;; esac; return 1; }

# fixture [ARGS of copy_concord.sh]: a temporary folder T, removed at the end, with a copy of Concord, so the real
# runs.jsonl and configuration stay untouched; an empty home with a git identity; the real git and python3 first on PATH;
# and a fake `qwen`. DP and WT are the copy's dispatcher and worktree commands; R is the repository a suite makes first.
fixture(){
  T="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/concord-test.XXXXXX")" && pwd -P)"; export T      # -P: git reports /private/tmp
  trap 'rm -rf "$T"' EXIT
  mkdir -p "$T/bin" "$T/home/.claude"
  printf '[user]\n\tname = t\n\temail = t@t\n[init]\n\tdefaultBranch = main\n' > "$T/home/.gitconfig"
  # git 2.47 and later run auto-maintenance in the background after a commit; its lock files break a suite's cp -R
  printf '[maintenance]\n\tauto = false\n' >> "$T/home/.gitconfig"
  bash "$SRC/tests/copy_concord.sh" "$T/concord" "$@" || setup_failed "copy of $SRC"
  rm -f "$T/concord/runs.jsonl"                                                             # an installed copy holds one
  # /usr/bin/git and /usr/bin/python3 are xcrun shims, which print cache warnings inside the macOS sandbox
  local xdev; xdev="$(xcode-select -p 2>/dev/null)/usr/bin"
  [ -x "$xdev/git" ] && [ -x "$xdev/python3" ] && PATH="$xdev:$PATH"
  export PATH="$T/bin:$PATH" HOME="$T/home"; unset CLAUDE_HOME OPENCODE_API_KEY      # a real key never reaches a suite
  # An executor launch is refused where the sandbox cannot apply (Linux, a nested sandbox, no profile in the copy) unless it
  # is off: the suites run those launches unsandboxed, and the sandbox suite and U.7 of keyproxy unset this where they test it
  export CONCORD_NO_SANDBOX=1
  DP="python3 $T/concord/concord.py"; WT="python3 $T/concord/wt.py"
  R="$T/repo"; RUNS="$R/.git/concord"; export R
  answer "$T/clean.txt"
  # With FAKE_ACTIONS the fake model runs them, as an executor does. Without them it answers as a reviewer: with the file
  # FAKE_JSON names, or with CLEAN. Each call leaves a line in qwen_calls, its prompt and its folder.
  cat > "$T/bin/qwen" <<'Q'
#!/bin/sh
echo ran >> "$T/qwen_calls"; printf '%s\n' "$1" > "$T/last_prompt.txt"; pwd -P > "$T/qwen_cwd"
if [ -n "${FAKE_ACTIONS:-}" ]; then sh -c "$FAKE_ACTIONS"; exit "${FAKE_RC:-0}"; fi
cat "${FAKE_JSON:-$T/clean.txt}"; exit "${FAKE_RC:-0}"
Q
  chmod +x "$T/bin/qwen"
  [ ! -f "$T/concord/executors.conf" ] || fake_env; }
# The fake executors read FAKE_* variables and $T; an executor only inherits allow-listed names, so list them. Call it
# again after a suite copies a fresh executors.conf.
fake_env(){ local h; for h in opencode qwen pi dsh kimi; do printf '%s.env = FAKE_* T R\n' "$h" >> "$T/concord/executors.conf"; done; }
calls(){ [ -f "$T/qwen_calls" ] && wc -l < "$T/qwen_calls" | tr -d ' ' || echo 0; }          # how often the fake model ran

# gitrepo DIR CMD: a new repository at DIR whose first commit holds an ignored .claude/ and what CMD makes
gitrepo(){ mkdir -p "$1" && ( cd "$1" && git init -q && printf '.claude/\n' > .gitignore && sh -ec "$2" && git add -A && git commit -qm init ) \
  || setup_failed "repository $1"; }

# answer FILE [FINDINGS [CLAUSES [VERDICT]]]: a reviewer's answer; FINDINGS and CLAUSES are JSON list items
answer(){ printf 'REVIEW-JSON\n{"findings": [%s], "clauses": [%s], "tests": [], "verdict": "%s"}\nEND-REVIEW-JSON\n' \
  "${2:-}" "${3:-}" "${4:-$([ -n "${2:-}" ] && echo FIX || echo CLEAN)}" > "$1"; }
# finding SEVERITY PATH [LINE [PROBLEM]]: a finding with a reproduction, as a JSON list item
finding(){ printf '{"severity": "%s", "path": "%s", "line": %s, "problem": "%s", "fix": "use 2", "repro": {"input": "x", "expected": "2", "actual": "1"}}' \
  "$1" "$2" "${3:-1}" "${4:-wrong constant}"; }

# Readers of the last command's output, $T/out.txt, and of the records
has(){ grep -F -- "$1" "$T/out.txt" > /dev/null; }                                            # a literal text anywhere in it
line(){ grep "^$1" "${3:-$T/out.txt}" | grep -F -- "$2" > /dev/null; }                        # START TEXT [FILE]
after(){ sed -n "s|^$1 \([^ ]*\).*|\1|p" "${2:-$T/out.txt}" | head -1; }                      # START [FILE]: the word after it
rid(){ after "DELEGATE RESULT" "${1:-$T/out.txt}"; }                                          # the run a report names
bid(){ after BEGIN "${1:-$T/out.txt}"; }                                                      # the run --begin opened
pkt(){ after PACKET "${1:-$T/out.txt}"; }                                                     # the packet --packet wrote
mj(){ python3 -I -c 'import json,sys; m=json.load(open(sys.argv[1])); print(eval(sys.argv[2], {"m": m}))' "$1" "$2" 2>&1; }   # FILE EXPR of m
meta(){ mj "$RUNS/$1/meta.json" "m.get('$2')"; }                                              # RUN FIELD
sha(){ shasum -a 256 "$1" | cut -d' ' -f1; }

# pkg [ARG...] <<'PY': Python with the copy's package importable (from concordlib import plan)
pkg(){ python3 -I -B -c 'import sys; sys.path.insert(0, sys.argv.pop(1)); exec(compile(sys.stdin.read(), "block", "exec"))' "$T/concord" "$@"; }
# unit NAME [ARG...] <<'PY': one check, a block of assertions on the package
unit(){ local name=$1 out; shift; if out=$(pkg "$@" 2>&1); then ok "$name"; else bad "$name"; printf '%s\n' "$out" | tail -4; fi; }
# vhash FILE: the hash a plan-verifier quotes for a plan file, computed by the dispatcher under test
vhash(){ pkg "$1" <<'PY'
from concordlib.plan import verified_hash
print(verified_hash(open(sys.argv[1], errors="replace").read()))
PY
}

# approve PLAN [REPO] [PHASE]: record a plan-verifier APPROVE for the plan text as it stands now. Run it after the last
# edit of the plan: the approval binds to the text the verifier read. REPO defaults to $R, PHASE to 1.
approve(){ local plan=$1 repo=${2:-${R:-}} ph=${3:-1}
  $DP --lint "$ph" --plan "$plan" --repo "$repo" > "$T/approve.lint" 2>&1 || setup_failed "--lint $plan" "$T/approve.lint"
  # the plan read --lint wrote is <runs root>/plan-reads/<PLAN-HASH>.md: quote the hash the dispatcher just computed
  printf 'VERDICT: APPROVE\nPLAN-HASH: %s\n' "$(sed -n 's|^PLAN-READ: .*/\([0-9a-f]*\)\.md$|\1|p' "$T/approve.lint")" > "$T/approve.txt"
  $DP --plan-verdict "$T/approve.txt" --plan "$plan" --repo "$repo" > "$T/approve.out" 2>&1 || setup_failed "--plan-verdict $plan" "$T/approve.out"; }

# sign ANSWER PACKET: quote the packet's hash in ANSWER (free text and truncated JSON stay as they are)
sign(){ setsha "$1" "$(pksha "$2")"; }
# pksha PACKET: SHA-256 of the packet's bytes after its first line (of the whole file when the first line is not a
# PACKET-SHA line)
pksha(){ python3 -I -B -c '
import hashlib, sys
raw = open(sys.argv[1], "rb").read()
first, _, rest = raw.partition(b"\n")
print(hashlib.sha256(rest if first.startswith(b"PACKET-SHA:") else raw).hexdigest())' "$1"; }
# setsha ANSWER SHA: put "packet_sha": SHA into the REVIEW-JSON block of ANSWER
setsha(){ python3 -I -B - "$1" "$2" <<'PY'
import json, re, sys
ans, sha = sys.argv[1:3]
txt = open(ans).read()
m = re.search(r"REVIEW-JSON\n(.*?)\nEND-REVIEW-JSON", txt, re.S)
if m:
    try:
        obj = json.loads(m.group(1))
    except ValueError:
        sys.exit(0)
    obj["packet_sha"] = sha
    open(ans, "w").write(txt[:m.start(1)] + json.dumps(obj) + txt[m.end(1):])
PY
}
# lastpacket RUN [REPO]: path of the newest review packet of a run ("" when it has none)
lastpacket(){ python3 -I -B -c '
import glob, re, sys
fs = sorted(glob.glob(sys.argv[1] + "/review-packet-*.md"), key=lambda p: int(re.search(r"-(\d+)\.md$", p).group(1)))
print(fs[-1] if fs else "")' "${2:-${R:-}}/.git/concord/$1"; }
# record RUN REVIEWER ANSWER [REPO] [ARGS...]: --review-record with the answer signed against the run's newest
# packet (one is written first when the run has none and is a phase run)
record(){ local run=$1 rev=$2 ans=$3 repo=${4:-${R:-}} pk; [ $# -ge 4 ] && shift 4 || shift 3
  pk=$(lastpacket "$run" "$repo")
  [ -n "$pk" ] || { $DP --review "$run" --packet --repo "$repo" > "$T/record.pk" 2>&1; pk=$(pkt "$T/record.pk"); }
  [ -z "$pk" ] || sign "$ans" "$pk"
  $DP --review-record "$run" --reviewer "$rev" --file "$ans" --repo "$repo" "$@"; }
