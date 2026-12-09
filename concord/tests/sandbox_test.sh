#!/bin/bash
# concord.py (PLAN_kit-opencode-sandbox): the OpenCode launch is wrapped in macOS sandbox-exec with a minimal
# Seatbelt profile. W = wiring (the dry-run command carries sandbox-exec, and the off-switches remove it);
# P = the generated profile text (open network, write-confinement, credential deny-reads); F = the profile
# actually blocks (functional — needs a real sandbox-exec, so SKIPped when nested Seatbelt refuses apply, as it
# does inside the Claude Code sandbox). No network, no real OpenCode binary.
# E = the executor's environment: an allow-list of names, not the parent's whole environment.
# Run: bash ~/.claude/concord/tests/sandbox_test.sh [W P S F E]   (exit 0 = every selected check passed).
. "$(dirname "$0")/lib.sh"; sections "W P S F E" "$@"; fixture '*.sb'
mkdir "$T/octmp"
# A fake opencode binary so build_command resolves a path in --dry-run (never executed here).
printf '#!/bin/sh\necho fake-opencode\n' > "$T/bin/opencode"; chmod +x "$T/bin/opencode"
# Keep OpenCode's temp allowance narrow and OUTSIDE the suite's own tmp, so the "write outside" target ($HOME)
# is not transitively allowed by a broad $TMPDIR write rule.
export TMPDIR="$T/octmp"
skip=0
skp(){ skip=$((skip+1)); echo "  SKIP $1"; }
# Parse the JSON argv printed on the `cmd: ` line of a --dry-run.
cmdjson(){ sed -n 's/^cmd: //p' "$T/out.txt" | tail -1; }
pyarr(){ cmdjson | python3 -I -c "import json,sys$1" 2>/dev/null; }
has_sbx(){ pyarr "
a=json.load(sys.stdin)
print('Y' if any(x.endswith('sandbox-exec') for x in a) else 'N')"; }

mkdir -p "$R" && ( cd "$R" && git init -q
  printf 'x = 1\n' > a.py; printf '.claude/\n' > .gitignore
  cat > PLAN_OC.md <<'P'
# Plan
## Phase 1 - oc
Executor: opencode
Files: a.py
Acceptance:
- `grep -q x a.py`
P
  git add -A && git commit -qm init ) || setup_failed "the repository"
approve PLAN_OC.md "$R"

dry(){ $DP 1 --plan PLAN_OC.md --via opencode --model opencode/flash --dry-run --no-baseline --repo "$R" "$@" > "$T/out.txt" 2>&1; }
# drykeep KEY [ARGS]: the dry run with ARGS, made once per KEY and shared by every section that reads it (the same
# command on the same repository, executors.conf and environment gives the same output; the rendered profile is the
# same text in each run's folder). Leaves its output in $T/dry.KEY, its exit code in DRC_KEY, Y or N (wrapped in
# sandbox-exec) in SBX_KEY and the -f profile path in SB_KEY ("" when there is none).
drykeep(){ local k=$1; shift; eval "[ -n \"\${DRC_$k:-}\" ]" && return 0
  dry "$@"; eval "DRC_$k=$?"; mv "$T/out.txt" "$T/dry.$k"
  { read -r "SBX_$k"; IFS= read -r "SB_$k"; } <<< "$(sed -n 's/^cmd: //p' "$T/dry.$k" | tail -1 | python3 -I -c "
import json, sys
a = json.load(sys.stdin)
print('Y' if any(x.endswith('sandbox-exec') for x in a) else 'N'); print(a[a.index('-f') + 1] if '-f' in a else '')" 2> /dev/null)"; }

# The wrapper (and every check that needs it active) only applies where sandbox-exec can apply: not under a nested
# Seatbelt, as inside the Claude Code sandbox. lib.sh sets CONCORD_NO_SANDBOX=1 so the launches of the other suites run
# unsandboxed; this suite unsets it, and where the wrapper cannot apply its dependent checks SKIP (run the suite outside
# the sandbox to exercise them).
SBX_ACTIVE=0
if command -v sandbox-exec >/dev/null 2>&1 && sandbox-exec -p '(version 1)(allow default)' /usr/bin/true >/dev/null 2>&1; then SBX_ACTIVE=1; fi
unset CONCORD_NO_SANDBOX

if sel W; then echo "== W. dry-run command carries sandbox-exec; off-switches remove it"
if [ "$SBX_ACTIVE" = 1 ]; then
  drykeep def
  [ "$DRC_def" -eq 0 ] && [ "$SBX_def" = Y ] && ok "W.1 default run: argv is wrapped in sandbox-exec" || { bad "W.1 not wrapped (rc=$DRC_def)"; grep '^cmd: ' "$T/dry.def"; }
  SB="$SB_def"
  [ -n "$SB" ] && case "$SB" in *.sb) true;; *) false;; esac && ok "W.2 wrapper passes -f <profile>.sb" || bad "W.2 no -f <.sb> in argv: '${SB:-none}'"
else
  skp "W.1/W.2 wrapper inactive here (nested Seatbelt or no sandbox-exec); run outside the Claude Code sandbox"
fi
drykeep nos --no-sandbox
[ "$SBX_nos" = N ] && ok "W.3 --no-sandbox: argv is the bare OpenCode command" || { bad "W.3 --no-sandbox still wrapped"; grep '^cmd: ' "$T/dry.nos"; }
CONCORD_NO_SANDBOX=1 $DP 1 --plan PLAN_OC.md --via opencode --model opencode/flash --dry-run --no-baseline --repo "$R" > "$T/out.txt" 2>&1
[ "$(has_sbx)" = N ] && ok "W.4 CONCORD_NO_SANDBOX=1: not wrapped" || { bad "W.4 env off-switch ignored"; cmdjson; }
if [ "$SBX_ACTIVE" = 1 ]; then
  CONCORD_NO_SANDBOX=0 $DP 1 --plan PLAN_OC.md --via opencode --model opencode/flash --dry-run --no-baseline --repo "$R" > "$T/out.txt" 2>&1
  [ "$(has_sbx)" = Y ] && ok "W.4b CONCORD_NO_SANDBOX=0 is not an off-switch: the run is still sandboxed" || { bad "W.4b CONCORD_NO_SANDBOX=0 turned the sandbox off"; cmdjson; }
else
  skp "W.4b CONCORD_NO_SANDBOX=0 stays sandboxed: wrapper inactive here (nested Seatbelt or no sandbox-exec); run outside the Claude Code sandbox"
fi
# executors.conf opencode.sandbox = no
sed -i.bak 's/^opencode.model =.*/&\nopencode.sandbox = no/' "$T/concord/executors.conf" 2>/dev/null || \
  printf '\nopencode.sandbox = no\n' >> "$T/concord/executors.conf"
dry
[ "$(has_sbx)" = N ] && ok "W.5 executors.conf opencode.sandbox=no: not wrapped" || { bad "W.5 conf off-switch ignored"; cmdjson; }
# restore conf
sed -i.bak '/^opencode.sandbox = no/d' "$T/concord/executors.conf" 2>/dev/null
# A sandbox that cannot start (here: no profile) refuses the launch, unless executors.conf turns it off by name.
mv "$T/concord/opencode.sandbox.sb" "$T/sb.away"
dry; RC=$?
[ $RC -ne 0 ] && grep -qF "opencode.sandbox = no" "$T/out.txt" && ! grep -q '^cmd: ' "$T/out.txt" \
  && ok "W.6 a sandbox that cannot start refuses the launch and names opencode.sandbox = no" || { bad "W.6 no profile: rc=$RC"; tail -2 "$T/out.txt"; }
printf '\npi.sandbox = no\n' >> "$T/concord/executors.conf"
dry --via pi --model opencode-go/x; RC=$?
STATE=$(cat "$(dirname "$(sed -n 's/^prompt: //p' "$T/out.txt" | tail -1)")/sandbox.state" 2> /dev/null)
[ $RC -eq 0 ] && [ "$(has_sbx)" = N ] && [ "$STATE" = "off (pi.sandbox = no)" ] \
  && ok "W.7 pi.sandbox = no launches a pi run unsandboxed where the sandbox cannot start, and the run records why" \
  || { bad "W.7 pi.sandbox = no: rc=$RC, sandbox.state '$STATE'"; tail -2 "$T/out.txt"; }
sed -i.bak '/^pi.sandbox = no/d' "$T/concord/executors.conf"; mv "$T/sb.away" "$T/concord/opencode.sandbox.sb"
fi

if sel P; then echo "== P. generated profile text"
if [ "$SBX_ACTIVE" != 1 ]; then skp "P.* wrapper inactive here (nested Seatbelt); run outside the Claude Code sandbox";
elif drykeep def; SB="$SB_def"; [ -z "$SB" ] || [ ! -f "$SB" ]; then bad "P.0 no generated profile file to inspect (SB='${SB:-none}')";
else
  grep -qF '(allow network*)' "$SB" && ok "P.1 network left open (Seatbelt cannot filter by host; Q1=A)" || { bad "P.1 no open-network stanza"; grep -i network "$SB" | head; }
  # P.2 (the worktree is a write-allow subpath) is F.1's: "F.1 write inside the worktree: allowed"
  grep -q "$HOME/.local/share/opencode" "$SB" && ok "P.3 OpenCode data dir (db) is writable" || { bad "P.3 data dir not write-allowed"; grep -i opencode "$SB" | head; }
  # P.4 (~/.ssh is a read-deny) is F.3's: "F.3 ~/.ssh read: blocked"
  grep -q "$HOME/.aws" "$SB" && ok "P.5 ~/.aws is a read-deny" || bad "P.5 aws not denied"
  # Finding 1: foreign stores and Claude Code's data (config, transcripts, the Concord install, its temporary folder and
  # the desktop app's folder) must be read-denied.
  miss=""; for p in "$HOME/.cache/huggingface/token" "$HOME/.kube" "$HOME/Library/Keychains" "$HOME/.claude.json" \
      "$HOME/.claude/projects" "$HOME/.claude/concord" "/tmp/claude-$(id -u)" "$HOME/Library/Application Support/Claude"
  do grep -qF "$p" "$SB" || miss="$miss $p"; done
  [ -z "$miss" ] && ok "P.6 HF token, ~/.kube, Keychains and Claude Code's config, transcripts, Concord install, temporary folder and app folder read-denied" || bad "P.6 missing read-deny:$miss"
  # OpenCode's OWN creds must stay readable (it needs them to auth to Go/Zen; denying breaks every run).
  ! grep -qF "$HOME/.config/opencode/service.json" "$SB" && ! grep -qF "concord-keys" "$SB" \
    && ok "P.8 OpenCode's own creds (service.json, concord-keys) are NOT denied (readable; accepted limit)" \
    || bad "P.8 an OpenCode-own credential is read-denied, which breaks inference"
  # ~/.claude must NOT be blanket-denied to OpenCode, which stops before its first model call without it; pi reads
  # nothing there, so a pi run's profile denies the whole folder. (The profile holds resolved paths: match the tail.)
  grep -qF "$HOME/.claude\"))" "$SB" && bad "P.9 ~/.claude is blanket read-denied (breaks OpenCode)" \
    || ok "P.9 ~/.claude is not blanket-denied to OpenCode (only its sensitive data is)"
  printf '#!/bin/sh\n' > "$T/bin/pi"; chmod +x "$T/bin/pi"
  drykeep pi --via pi --model opencode-go/x
  grep -qF "$HOME/.claude\"))" "$SB_pi" && ok "P.10 a pi run's profile denies all of ~/.claude" \
    || bad "P.10 ~/.claude is not read-denied to pi (profile: ${SB_pi:-none})"
  # Finding 2: the OpenCode config dir must NOT be in the write allow-list (planted plugins = persistent escape). F.5
  # writes only into plugins/; this reads the whole folder (package.json and node_modules are the same escape).
  awk '/\(allow file-write\*/{w=1} w&&/opencode/&&!/local\/share|\.cache/{print} /^\)|\)\)$/{if(w)w=0}' "$SB" \
    | grep -q "$HOME/.config/opencode" && bad "P.7 OpenCode config dir is WRITABLE (plugin escape)" \
    || ok "P.7 OpenCode config dir is not in the write allow-list"
fi
fi

if sel S; then echo "== S. the run reports whether the sandbox is on"
if [ "$SBX_ACTIVE" = 1 ]; then
  drykeep def
  grep -q '^sandbox: ' "$T/dry.def" && ok "S.1 dry-run reports the sandbox state" || { bad "S.1 no 'sandbox:' line"; grep -i sandbox "$T/dry.def" | head; }
else
  skp "S.1 wrapper inactive here (nested Seatbelt or no sandbox-exec); run outside the Claude Code sandbox"
fi
drykeep nos --no-sandbox
grep -qE '^sandbox: off \(.*no-sandbox' "$T/dry.nos" && ok "S.2 --no-sandbox is reported as off, with the reason" || { bad "S.2 off-state not reported"; grep -i sandbox "$T/dry.nos" | head; }
fi

if sel F; then echo "== F. the profile actually blocks (functional)"
if [ "$SBX_ACTIVE" != 1 ]; then skp "F.* sandbox-exec absent or nested Seatbelt refuses apply (run outside the Claude Code sandbox)"
else
  drykeep def; SB="$SB_def"
  if [ -z "$SB" ] || [ ! -f "$SB" ]; then bad "F.0 no generated profile file";
  else
    mkdir -p "$HOME/.ssh"; printf 'SECRET\n' > "$HOME/.ssh/id_rsa"
    sandbox-exec -f "$SB" /bin/sh -c "echo hi > '$R/inside.txt'" >/dev/null 2>&1 && ok "F.1 write inside the worktree: allowed" || bad "F.1 worktree write blocked"
    sandbox-exec -f "$SB" /bin/sh -c "echo hi > '$HOME/evil.txt'" >/dev/null 2>&1 && bad "F.2 write outside the worktree was ALLOWED" || ok "F.2 write outside the worktree: blocked"
    sandbox-exec -f "$SB" /bin/sh -c "cat '$HOME/.ssh/id_rsa'" >/dev/null 2>&1 && bad "F.3 ~/.ssh read was ALLOWED" || ok "F.3 ~/.ssh read: blocked"
    sandbox-exec -f "$SB" /bin/sh -c "cat '$R/a.py'" >/dev/null 2>&1 && ok "F.4 read inside the worktree: allowed" || bad "F.4 worktree read blocked"
    mkdir -p "$HOME/.config/opencode/plugins"
    sandbox-exec -f "$SB" /bin/sh -c "echo x > '$HOME/.config/opencode/plugins/evil.js'" >/dev/null 2>&1 && bad "F.5 write into OpenCode plugins was ALLOWED (persistent escape)" || ok "F.5 write into OpenCode config/plugins: blocked"
    printf 'tok\n' > "$HOME/.cache/huggingface/token" 2>/dev/null || { mkdir -p "$HOME/.cache/huggingface"; printf 'tok\n' > "$HOME/.cache/huggingface/token"; }
    sandbox-exec -f "$SB" /bin/sh -c "cat '$HOME/.cache/huggingface/token'" >/dev/null 2>&1 && bad "F.6 HF token read was ALLOWED" || ok "F.6 HF token read: blocked"
    printf '{}' > "$HOME/.claude.json"
    sandbox-exec -f "$SB" /bin/sh -c "cat '$HOME/.claude.json'" >/dev/null 2>&1 && bad "F.7 ~/.claude.json read was ALLOWED" || ok "F.7 ~/.claude.json read: blocked"
    # 3.1.0: the grading evidence is out of the executor's reach: no write into the git folder (hooks, config, index, the
    # runs' records) and none into the run folder, which lives in it
    sandbox-exec -f "$SB" /bin/sh -c "echo x > '$R/.git/evil'" >/dev/null 2>&1 && bad "F.8 write into the git folder was ALLOWED" || ok "F.8 write into the git folder: blocked"
    sandbox-exec -f "$SB" /bin/sh -c "echo x > '$(dirname "$SB")/evil'" >/dev/null 2>&1 && bad "F.9 write into the run folder was ALLOWED" || ok "F.9 write into the run folder: blocked"
  fi
fi
fi

if sel E; then echo "== E. the executor's environment is an allow-list"
# each stub also changes a.py: a PASS needs a change, since the phase's acceptance is not marked (characterization)
printf '#!/bin/sh\nenv > "$T/seen_qwen"\necho "# q" >> a.py\n' > "$T/bin/qwen"; printf '#!/bin/sh\nenv > "$T/seen_pi"\necho "# q" >> a.py\n' > "$T/bin/pi"; chmod +x "$T/bin/qwen" "$T/bin/pi"
AWS_SECRET_ACCESS_KEY=leak-aws-7 MY_PRIVATE_TOKEN=leak-tok-8 LC_ALL=C XDG_CACHE_HOME="$T/xdg" \
  $DP 1 --plan PLAN_OC.md --via qwen --model fake/m --no-baseline --repo "$R" > "$T/out.txt" 2>&1
grep -q '^DELEGATE RESULT' "$T/out.txt" && [ -f "$T/seen_qwen" ] || setup_failed "the qwen run did not start" "$T/out.txt"
RQ=$(rid)
! grep -q 'leak-aws-7\|leak-tok-8' "$T/seen_qwen" && ok "E.1 an executor started with AWS_SECRET_ACCESS_KEY and another secret in the parent does not see either" || bad "E.1 the executor saw a parent secret: $(grep -c 'leak-' "$T/seen_qwen") line(s)"
miss=""; for want in PATH HOME LC_ALL XDG_CACHE_HOME; do grep -q "^$want=" "$T/seen_qwen" || miss="$miss $want"; done
[ -z "$miss" ] && ok "E.2 it still sees the base names (PATH, HOME, LC_*, XDG_*)" || bad "E.2 base names missing:$miss"
( cd "$R" && git checkout -q -- . ) 2> /dev/null
$DP 1 --plan PLAN_OC.md --via pi --model opencode-go/x --no-baseline --no-sandbox --repo "$R" > "$T/out.txt" 2>&1
[ -f "$T/seen_pi" ] && grep -q '^PI_OFFLINE=1$' "$T/seen_pi" && grep -q '^PI_CODING_AGENT_DIR=' "$T/seen_pi" \
  && ok "E.3 a pi executor still sees the names concord.py sets for pi (PI_OFFLINE, PI_CODING_AGENT_DIR)" || { bad "E.3 pi names missing"; tail -3 "$T/out.txt"; cat "$T/seen_pi" 2> /dev/null | head -3; }
# E.4: the report lists a run of a harness with no sandbox wrapper (the stub qwen) beside a pi run started with --no-sandbox
RP=$(rid)
for r in "$RQ" "$RP"; do $DP --verdict "$r" PASS --repo "$R" > "$T/v.txt" 2>&1 || setup_failed "PASS of run '$r'" "$T/v.txt"; done
$DP --report --plan PLAN_OC.md --repo "$R" > "$T/rep.txt" 2>&1; REP=$(after report: "$T/rep.txt"); [ -f "$REP" ] || setup_failed "--report" "$T/rep.txt"
OV=$(sed -n '/^## Overrides/,/^## [^O]/p' "$REP")
echo "$OV" | grep -F "$RP" | grep -qi "unsandboxed executor run" || { echo "setup failed: the pi --no-sandbox run is not listed under Overrides"; echo "$OV"; exit 1; }
echo "$OV" | grep -F "$RQ" | grep -qi "unsandboxed executor run" \
  && ok "E.4 a run of a harness with no sandbox wrapper (qwen) is listed under Overrides as an unsandboxed executor run" || { bad "E.4 the qwen run is missing from Overrides"; echo "$OV"; }
fi

echo "passed $pass, failed $fail, skipped $skip"
[ $fail -eq 0 ]
