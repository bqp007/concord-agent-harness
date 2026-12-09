#!/bin/bash
# Install the Concord dispatcher into $CLAUDE_HOME (default ~/.claude). Re-runnable: code refreshed, dropped
# suites removed, user configs and hand-edited files kept, replaced files backed up first (never pruned).
# --link (default): dispatcher in concord/, commands, agents and skills symlinked in (skill <n> as skills/concord:<n>;
#   Claude Code names a linked skill after its folder, so it is /concord:<n> in both modes), the settings keys merged into
#   settings.json.
# --plugin: remove those links, print the marketplace commands.
# CLAUDE.md is the user's: no mode reads, backs up or writes it.
# --allow-git-network: add sandbox.excludedCommands entries so gh, git push, git fetch, git pull and git clone run outside
#   Claude Code's sandbox in every project.
# A run that stops after it wrote something names what it wrote (the backup folder keeps what it replaced).
# Usage: install.sh [--link|--plugin] [--dry-run] [--no-tests] [--repo DIR] [--allow-git-network]
set -euo pipefail
shopt -s nullglob

MODE=link; DRY=0; TESTS=1; REPO=""; GITNET=0; NL=$'\n'
usage() { echo "usage: install.sh [--link|--plugin] [--dry-run] [--no-tests] [--repo DIR] [--allow-git-network]" >&2; exit 2; }
err() { echo "error: $*" >&2; exit 2; }

[ -n "${CLAUDE_HOME:-}" ] || [ -n "${HOME:-}" ] || err "HOME and CLAUDE_HOME are both unset"
DEST="${CLAUDE_HOME:-$HOME/.claude}"
case "$DEST" in /*) ;; *) DEST="$PWD/${DEST#./}" ;; esac   # a relative CLAUDE_HOME resolves from here, before any use
while [ $# -gt 0 ]; do
  case $1 in
    --link) MODE=link ;;
    --plugin) MODE=plugin ;;
    --dry-run) DRY=1 ;;
    --no-tests) TESTS=0 ;;
    --allow-git-network) GITNET=1 ;;
    --repo) if [ $# -ge 2 ] && [ -n "$2" ]; then REPO=$2; shift; else usage; fi ;;
    *) usage ;;
  esac
  shift
done

SRC="$(cd "$(dirname "$0")" && pwd -P)"; A="$SRC/adapters/claude-code";
[ -f "$SRC/concord/concord.py" ] || err "concord/concord.py not found in $SRC; run install.sh from the Concord checkout"
[ -z "$REPO" ] || [ -d "$REPO" ] || err "--repo $REPO is not an existing directory"
command -v python3 >/dev/null 2>&1 && python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1 \
  || err "python3 >= 3.9 required"
command -v git >/dev/null 2>&1 || err "git required"
command -v opencode >/dev/null 2>&1 \
  || echo "warning: opencode not on PATH; OpenCode executors will not run until it is installed" >&2
AGENTS="implementer implementer-opus48 reviewer-opus55 reviewer-delta plan-verifier"
SKILLS=""; for d in "$A"/skills/*/; do [ -f "${d}SKILL.md" ] && SKILLS="$SKILLS $(basename "$d")"; done   # every shipped skill directory

# Every write is logged in WROTE as the line it prints (say) or, for the link manifest, silently (wrote). A run that exits
# non-zero after a write names those writes on stderr, the files copied into $DEST/concord counted rather than listed.
WROTE=""; FINISHED=0
wrote() { WROTE="$WROTE$1$NL"; }
say() { echo "$1"; wrote "$1"; }
report_exit() { local rc=$?
  [ "$rc" != 0 ] && [ -n "$WROTE" ] || return 0
  if [ "$FINISHED" = 1 ]; then echo "error: the install is complete, but Concord's test suites failed in the installed copy (exit $rc)" >&2
  else echo "error: install.sh stopped (exit $rc) after it wrote:" >&2
    printf '%s' "$WROTE" | awk -v d="copy $DEST/concord/" 'index($0, d) == 1 {n++; next} {print "  " $0}
      END {if (n) print "  copy " n " files into " substr(d, 6)}' >&2; fi; }
trap report_exit EXIT

BK=""   # one timestamped backup dir per run, created the first time something is backed up
ensure_bk() { [ -n "$BK" ] && return 0
  BK="$DEST/concord/backup/$(date +%Y%m%d-%H%M%S)-pre-install"; [ -e "$BK" ] && BK="$BK.$$"
  if [ "$DRY" = 1 ]; then echo "would backup $BK"; return 0; fi
  mkdir -p "$BK"; say "backup $BK"; }
backup_into() { [ -e "$1" ] || return 0; ensure_bk; [ "$DRY" = 1 ] && return 0
  mkdir -p "$(dirname "$BK/$2")"
  if [ -L "$1" ] && [ -f "$1" ]; then cp -pL "$1" "$BK/$2"; else cp -Rp "$1" "$BK/$2"; fi; }  # a symlinked file: back up its content
put() { if [ "${3:-}" = keep ] && [ -e "$2" ]; then
    if [ "$DRY" = 1 ]; then echo "would keep $2"; else echo "keep $2"; fi; return 0; fi
  if [ "$DRY" = 1 ]; then echo "would copy $2"; return 0; fi
  mkdir -p "$(dirname "$2")"; cp -p "$1" "$2"; say "copy $2"; }

# Nothing is written before settings.json merges: a refusal leaves the installation as it was. A settings file the merge
# cannot read (not a JSON object, or `hooks` or another merged key of another shape than the merge reads) stops the install
# here. This run only validates; install_settings merges again from the file as it is at write time, so an edit made in
# between is kept, and stops with the same message if the edit broke the file.
settings_py() {   # $1 = check (validate and report kept hooks) or write (merge and replace settings.json)
python3 -B -I - "$1" "$DEST/settings.json" "$A/settings.snippet.json" "$DEST" "$GITNET" <<'PY'
import json, os, re, shutil, sys
mode, settings, snippet, dest, gitnet = sys.argv[1:6]
def refuse(msg):
    if mode == "write":
        sys.exit(f"error: {settings} {msg}; settings.json was left as it was; fix or move it, then run install.sh again")
    sys.exit(f"error: {settings} {msg}; fix or move it, then run install.sh again (nothing written)")
base = {}
if os.path.exists(settings):
    try:
        with open(settings) as f:
            base = json.load(f)
    except (OSError, ValueError) as exc:
        refuse(f"does not parse ({exc})")
    if not isinstance(base, dict):
        refuse(f"is not a JSON object (it holds a {type(base).__name__})")
if os.path.exists(snippet):
    with open(snippet) as f: snip = json.load(f)
    # The token sits inside single quotes in an sh command: a single quote in the path is closed, escaped and reopened.
    # The substitution runs on the parsed strings, so json.dump escapes the path for the JSON file.
    home = dest.replace("'", "'\\''")
    def fill(v):
        if isinstance(v, str): return v.replace("@CONCORD_HOME@", home)
        if isinstance(v, list): return [fill(x) for x in v]
        if isinstance(v, dict): return {k: fill(x) for k, x in v.items()}
        return v
    snip = fill(snip)
    if gitnet != "1":    # the sandbox exclusions are opt-in: a default install adds none and leaves an existing list as it is
        sandbox = snip.get("sandbox")
        if isinstance(sandbox, dict):
            sandbox.pop("excludedCommands", None)
            if not sandbox: snip.pop("sandbox")
    def merge(b, a, path):
        for k, v in a.items():
            if k not in b: b[k] = v
            elif isinstance(v, dict):
                if not isinstance(b[k], dict):
                    refuse(f"holds {path}{k} as a {type(b[k]).__name__}; the merge reads an object there")
                merge(b[k], v, f"{path}{k}.")
            elif isinstance(v, list):    # a list (sandbox.excludedCommands) keeps its entries and gains Concord's missing ones
                if not isinstance(b[k], list):
                    refuse(f"holds {path}{k} as a {type(b[k]).__name__}; the merge reads a list there")
                b[k] += [x for x in v if x not in b[k]]
    hooks = snip.pop("hooks", {})
    have_hooks = base.get("hooks", {})
    if not isinstance(have_hooks, dict):
        refuse(f"holds hooks as a {type(have_hooks).__name__}; the merge reads an object of event lists")
    for event, entries in have_hooks.items():
        if not isinstance(entries, list) or not all(isinstance(e, dict) and isinstance(e.get("hooks", []), list)
                                                     and all(isinstance(h, dict) for h in e.get("hooks", []))
                                                     for e in entries):
            refuse(f"holds hooks.{event} in another shape than a list of {{\"hooks\": [{{...}}]}} entries")
    for event, entries in have_hooks.items():
        for e in entries:
            for h in e.get("hooks", []):
                if "command" in h and not isinstance(h["command"], str):
                    refuse(f"holds a hook in hooks.{event} whose command is a {type(h['command']).__name__}, not a string "
                           f"(entry {json.dumps(h)})")
    merge(base, snip, "")
    # A hook is replaced only when its whole command equals one this installer ships or shipped before:
    # `python3 "$HOME/.claude/concord/concord.py" --drift-hook 2>/dev/null || true` (or --lessons-hook), or
    # `sh '<home>/concord/drift_hook.sh' 2>/dev/null || true` (double quotes before; the quoted path holds no quote, so a
    # user's command before the shipped one is no part of it), or the exact command this run writes, whatever its home
    # path holds. A user's own hook stays, and so does a shipped command with anything added; the installer names each
    # such kept hook.
    TAIL = r" 2>/dev/null \|\| true"
    SHIPPED = re.compile(r'^(python3 "\$HOME/\.claude/concord/concord\.py" --(drift|lessons)-hook|'
                         r'sh (["\'])[^"\']*/concord/drift_hook\.sh\3)' + TAIL + "$")
    CONTAINS = re.compile(r'python3 "\$HOME/\.claude/concord/concord\.py" --(drift|lessons)-hook\b|/concord/drift_hook\.sh')
    OWN = {h.get("command") for entries in hooks.values() for e in entries for h in e.get("hooks", [])}
    def shipped(h): return h.get("command") in OWN or bool(SHIPPED.match(h.get("command", "")))
    # Each snippet hook joins its event's existing list once, replacing the shipped hooks that stand there.
    for event, entries in hooks.items():
        have = base.setdefault("hooks", {}).setdefault(event, [])
        for e in have:
            e["hooks"] = [h for h in e.get("hooks", []) if not shipped(h)]
        base["hooks"][event] = [e for e in have if e.get("hooks")] + entries
    for event, entries in list(base.get("hooks", {}).items()):      # a retired hook of an event the snippet no longer names
        for e in entries:
            e["hooks"] = [h for h in e.get("hooks", []) if not (shipped(h) and event not in hooks)]
        base["hooks"][event] = [e for e in entries if e["hooks"]]
    kept = [h["command"] for entries in base.get("hooks", {}).values() for e in entries for h in e["hooks"]
            if isinstance(h.get("command"), str) and CONTAINS.search(h["command"]) and not shipped(h)]
    if mode == "check":
        for c in kept:
            print(f"keep hook {c} (a shipped Concord command with additions; left as it is)")
    else:
        # The temporary file sits beside the real file (a symlinked settings.json is written through) and takes its mode.
        real = os.path.realpath(settings)
        tmp = f"{real}.concord-{os.getpid()}"
        try:
            with open(tmp, "w") as f:
                json.dump(base, f, indent=2); f.write("\n"); f.flush(); os.fsync(f.fileno())
            if os.path.exists(real): shutil.copymode(real, tmp)
            os.replace(tmp, real)
        except OSError as exc:
            if os.path.exists(tmp): os.unlink(tmp)
            refuse(f"could not be written ({exc.strerror or exc})")
PY
}
settings_py check || exit 2

# Back up every concord file this install would overwrite (never backup/ itself or runs.jsonl).
if [ -d "$DEST/concord" ]; then
  for f in "$DEST"/concord/*.py "$DEST"/concord/*.md "$DEST"/concord/*.conf "$DEST"/concord/*.sb "$DEST"/concord/*.sh "$DEST"/concord/LICENSE; do backup_into "$f" "$(basename "$f")"; done
  [ -d "$DEST/concord/tests" ] && backup_into "$DEST/concord/tests" tests
  [ -d "$DEST/concord/repo-notes" ] && backup_into "$DEST/concord/repo-notes" repo-notes
  [ -d "$DEST/concord/concordlib" ] && backup_into "$DEST/concord/concordlib" concordlib
fi
for f in "$SRC"/concord/*.py "$SRC"/concord/*.md "$SRC"/concord/*.sb "$SRC"/concord/*.sh; do [ -e "$f" ] && put "$f" "$DEST/concord/$(basename "$f")"; done
while IFS= read -r f; do put "$f" "$DEST/${f#"$SRC"/}"; done \
  < <(find "$SRC/concord/concordlib" -type f ! -path '*/__pycache__/*' | LC_ALL=C sort)   # modules, style sheets, scripts
put "$SRC/LICENSE" "$DEST/concord/LICENSE"   # the MIT notice travels with the installed copy
for f in "$SRC"/concord/tests/*.sh "$SRC"/concord/tests/*.py; do put "$f" "$DEST/concord/tests/$(basename "$f")"; done
RETIRED_SUITES="acclint card fixreview harmony lean lessons map reuse slim worktree_locks codex_A codex_B codex_C codex_D codex_E govern_flow govern_live govern_steer govern_view"   # suites Concord shipped and retired; any other suite in tests/ is the user's
RETIRED_MODULES="govern.py concordlib/decisions.py concordlib/view"   # files Concord shipped and removed: a leftover makes --check report a differing dispatcher
remove_retired() { [ -e "$1" ] || return 0
  if [ "$DRY" = 1 ]; then echo "would remove $1"; else rm -r "$1"; say "remove $1"; fi; }
if [ -n "${BK:-}" ]; then   # the backup above keeps them
  for n in $RETIRED_SUITES; do remove_retired "$DEST/concord/tests/${n}_test.sh"; done
  for n in $RETIRED_MODULES; do remove_retired "$DEST/concord/$n"; done
fi
for f in "$SRC"/concord/models.conf "$SRC"/concord/executors.conf "$SRC"/concord/worktrees.conf \
    "$SRC"/concord/style.conf "$SRC"/concord/repo-notes/README.md; do
  [ -e "$f" ] && put "$f" "$DEST/concord/${f#"$SRC"/concord/}" keep
done

# commands, agents and skills: symlink into the checkout in --link (edits are live; an existing non-link file is kept and
# reported), remove the links in --plugin that point into this checkout (any other link of the name is kept and reported).
# One ownership rule for both: a link is Concord's when it points to this checkout's source for that name, or when the
# manifest ($MAN: link path and target, one per line, written by each install) lists it with its current target (a moved
# or deleted checkout). A link the manifest does not list (made before 3.0.5) is Concord's only when it ends in the same
# path inside a Concord checkout that exists (a moved checkout); the suffix alone proves a layout, not an owner. Any other
# link is kept and reported.
MAN="$DEST/concord/links.tsv"; TAB=$'\t'
TOUCHED="$NL"; ADDED=""   # manifest paths this run drops, and the lines it adds
ours() { local t rel="${2#"$SRC"/}" e root; t="$(readlink "$1")"; [ "$t" = "$2" ] && return 0
  if [ -f "$MAN" ]; then e="$(P="$1" awk -F'\t' '$1 == ENVIRON["P"] {print $2; exit}' "$MAN")"
    [ -z "$e" ] || { [ "$t" = "$e" ]; return; }; fi
  case "$t" in */"$rel") root="${t%/"$rel"}"; [ -f "$root/install.sh" ] && [ -f "$root/concord/concord.py" ];; *) false;; esac; }
keep_note() { echo "keep $1 (a link to $(readlink "$1"), not made by Concord; left as is)"; }
link_one() { if [ -e "$2" ] && [ ! -L "$2" ]; then echo "keep $2 (not a link; left as is)"; return 0; fi
  if [ -L "$2" ] && ! ours "$2" "$1"; then keep_note "$2"; return 0; fi
  TOUCHED="$TOUCHED$2$NL"; ADDED="$ADDED$2$TAB$1$NL"
  if [ "$DRY" = 1 ]; then echo "would link $2"; return 0; fi
  mkdir -p "$(dirname "$2")"; ln -sfn "$1" "$2"; say "link $2"; }
rm_link() { if [ "$DRY" = 1 ]; then echo "would remove link $1"; else rm -f "$1"; say "remove link $1"; fi; }
unlink_one() { [ -L "$1" ] || return 0
  ours "$1" "$2" || { keep_note "$1"; return 0; }
  TOUCHED="$TOUCHED$1$NL"; rm_link "$1"; }
# 3.0 and 3.1 linked the design-review skill as skills/concord-design-review; 3.2.0 names every skill link concord:<n>.
# In both modes that old link is removed when the ownership rule above makes it Concord's (its source then was
# skills/concord-design-review), and the manifest drops it; any other link of that name is left as it is.
retire() { local l="$DEST/skills/concord-design-review"
  if [ -L "$l" ] && ours "$l" "$A/skills/concord-design-review"; then TOUCHED="$TOUCHED$l$NL"; rm_link "$l"; fi; }
# The manifest keeps its other lines, drops the links this run made again or removed, and adds the links it made.
write_manifest() { [ "$DRY" = 1 ] && return 0
  local tmp="$MAN.$$" l; mkdir -p "$DEST/concord"; : > "$tmp"
  if [ -f "$MAN" ]; then while IFS= read -r l; do
    case "$TOUCHED" in *"$NL${l%%"$TAB"*}$NL"*) ;; *) echo "$l" >> "$tmp";; esac; done < "$MAN"; fi
  printf '%s' "$ADDED" >> "$tmp"; mv "$tmp" "$MAN"; wrote "update $MAN"; }
if [ "$MODE" = link ]; then
  link_one "$A/commands" "$DEST/commands/concord"; for n in $AGENTS; do link_one "$A/agents/$n.md" "$DEST/agents/$n.md"; done
  for n in $SKILLS; do link_one "$A/skills/$n" "$DEST/skills/concord:$n"; done
else
  unlink_one "$DEST/commands/concord" "$A/commands"; for n in $AGENTS; do unlink_one "$DEST/agents/$n.md" "$A/agents/$n.md"; done
  for n in $SKILLS; do unlink_one "$DEST/skills/concord:$n" "$A/skills/$n"; done
fi
retire
write_manifest

# settings.json: merge the snippet into the file as it is now (its missing keys added, every existing value kept, the
# hooks this installer shipped replaced); back the file up first.
install_settings() { local s="$DEST/settings.json" snip="$A/settings.snippet.json"
  [ -f "$snip" ] || return 0
  if [ "$DRY" = 1 ]; then echo "would update $s"; return 0; fi
  mkdir -p "$DEST"; [ -e "$s" ] && backup_into "$s" settings.json
  settings_py write || exit 2
  say "update $s"; }
install_settings

if [ "$MODE" = plugin ]; then
  echo "next: in Claude Code run /plugin marketplace add bqp007/concord-agent-harness (or the path of this clone)"
  echo "next: then run /plugin install concord@concord"
fi
if [ -n "$REPO" ]; then
  for f in "$SRC"/adapters/claude-code/hookify/*.md; do put "$f" "$REPO/.claude/hookify.$(basename "$f" .md).local.md" keep; done
  echo "note: add .claude/hookify.*.local.md to $REPO/.git/info/exclude unless it is already ignored"
fi
FINISHED=1
if [ "$DRY" = 0 ] && [ "$TESTS" = 1 ]; then bash "$DEST/concord/tests/run_all.sh"; fi
