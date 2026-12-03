#!/bin/bash
# --restore puts back only what the run left, in the checkout the run belongs to. A file that changed after the run ended, a
# recorded path that leaves the checkout and a link the run recorded no target of stay as they are and are listed; such a
# restore is partial (exit 1). No network: fake qwen executor.
# Run: bash ~/.claude/concord/tests/restore_test.sh   (exit 0 = all passed)
. "$(dirname "$0")/lib.sh"; fixture
# mkrepo FILES [CMD]: a repository with a.py and what CMD makes, and an approved plan whose phase 1 lists FILES
mkrepo(){ rm -rf "$R"; gitrepo "$R" "printf 'x = 1\n' > a.py; ${2:-}"
  printf '# Plan\n## Phase 1 - change a\nExecutor: deepseek-flash\nRisk: low\nFiles: %s\nAcceptance:\n- `grep -q y a.py`\n' "$1" > "$R/PLAN_T.md"; approve PLAN_T.md "$R"; }
# run ACTIONS: phase 1 runs them; G is its run
run(){ FAKE_ACTIONS="$1" $DP 1 --plan PLAN_T.md --via qwen --model fake/m --no-baseline --repo "$R" > "$T/out.txt" 2>&1; G=$(rid); [ -n "$G" ] || setup_failed "run" "$T/out.txt"; }
restore(){ $DP --restore "$G" --repo "${1:-$R}" > "$T/out.txt" 2>&1; RC=$?; }
left(){ [ $RC -eq 1 ] && line "$1:" "not restored" && ! has "Traceback"; }          # PATH is listed as not restored
islink(){ [ -L "$R/$1" ] && [ "$(readlink "$R/$1")" = "$2" ]; }
edit(){ python3 -I -c 'import json,sys; p = sys.argv[1]; m = json.load(open(p)); exec(sys.argv[2]); json.dump(m, open(p, "w"))' "$RUNS/$G/meta.json" "$1"; }   # edit m
show(){ bad "$1 rc=$RC"; ls -la "$R"; cat "$T/out.txt"; }

# Each of these starts from the checkout exactly as one run left it: a copy of the repository with its run folder is put back
# at the same path, which the run recorded.
mkrepo a.py; run "echo y >> a.py"; AY=$(cat "$R/a.py"); cp -Rp "$R" "$T/saved" || setup_failed "copy of the run's repository"
fresh(){ rm -rf "$R" && cp -Rp "$T/saved" "$R" || setup_failed "the run's repository"; }
echo "z = 9" >> "$R/a.py"; EDITED=$(cat "$R/a.py"); restore
left a.py && [ "$(cat "$R/a.py")" = "$EDITED" ] && ok "a hand edit made after the run stays, and a.py is listed as not restored" || show "later edit"
fresh; restore; R1=$RC; A1=$(cat "$R/a.py"); echo "later = 1" >> "$R/a.py"; A2=$(cat "$R/a.py"); restore
[ $R1 -eq 0 ] && [ "$A1" = "x = 1" ] && [ "$(cat "$R/a.py")" = "$A2" ] && ok "an untouched run restores a.py; a second --restore after a new edit changes nothing" || show "second restore"
fresh; git -C "$R" worktree add -q "$T/other" -b other > /dev/null 2>&1 || setup_failed "worktree"; B1=$(cat "$T/other/a.py"); restore "$T/other"
[ $RC -eq 2 ] && [ "$(cat "$T/other/a.py")" = "$B1" ] && ok "a run of another checkout is refused (exit 2), this checkout untouched" || show "another checkout's run"
# a hand-edited record: ../escape.txt is outside the checkout, ../repo/a.py resolves back to a.py; both hold a.py's recorded
# states, and the files that stand for their backups match them
fresh; cp "$R/a.py" "$T/escape.txt"; mkdir "$RUNS/$G/repo"; printf 'planted\n' | tee "$RUNS/$G/repo/a.py" > "$RUNS/$G/escape.txt"
edit 'import hashlib
for f in ("../escape.txt", "../repo/a.py"):
    for k in ("end_hashes", "end_kinds", "end_exec", "start_kinds", "start_exec"): m[k][f] = m[k]["a.py"]
    m["backup_hashes"][f] = hashlib.sha256(b"planted\n").hexdigest(); m["backed_up"].insert(0, f)'
restore
left ../escape.txt && left ../repo/a.py && [ "$(cat "$T/escape.txt")" = "$AY" ] && [ "$(cat "$R/a.py")" = "x = 1" ] \
  && ok "a recorded path with a .. part is not restored, whether it leaves the checkout or resolves back inside it" || show ".. paths"
fmode(){ python3 -c 'import os, sys; print("%o" % (os.stat(sys.argv[1]).st_mode & 0o7777))' "$1"; }   # BSD and GNU stat disagree on flags
fresh; chmod 600 "$R/a.py"; restore
left a.py && [ "$(cat "$R/a.py")" = "$AY" ] && [ "$(fmode "$R/a.py")" = 600 ] && ok "a chmod 600 after the run: bytes and mode stay, and a.py is listed" || show "later chmod"
fresh; mv "$R/a.py" "$R/same.py"; ln -s same.py "$R/a.py"; restore
left a.py && islink a.py same.py && [ "$(cat "$R/same.py")" = "$AY" ] && ok "a.py replaced by a link to the same bytes: the link and its target stay, and a.py is listed" || show "link to the same bytes"
fresh; edit 'm.pop("end_hashes")'; restore
left a.py && [ "$(cat "$R/a.py")" = "$AY" ] && ok "a run with no recorded end state (it did not finish, or ran before 3.0): a.py stays and is listed" || show "no end state"

mkrepo "a.py, made.txt"; run "echo y >> a.py; ln -s nowhere made.txt"; echo "x = 3" > "$R/a.py"; restore
left a.py && [ "$(cat "$R/a.py")" = "x = 3" ] && islink made.txt nowhere && has "made.txt" && has "PARTIAL RESTORE of $G" \
  && ok "a refused file and a dangling link the run made: --restore names both and is partial (exit 1)" || show "partial restore"
mkrepo "a.py, b.py, local.cfg" "printf 'keep = 1\n' > b.py; printf 'local.cfg\n' >> .gitignore; printf 'secret = 1\n' > local.cfg"
run "echo y >> a.py; rm b.py local.cfg"; { [ ! -e "$R/b.py" ] && [ ! -e "$R/local.cfg" ]; } || setup_failed "a run that deletes b.py and local.cfg"; restore
[ $RC -eq 0 ] && [ "$(cat "$R/b.py" "$R/local.cfg" 2>/dev/null)" = "$(printf 'keep = 1\nsecret = 1')" ] \
  && ok "a tracked file and an ignored in-scope file the run deleted come back from the backup" || show "deleted files"

LINK="ln -s a.py l.py"
# old_record: the run as a version before backup_links recorded it, with the target's bytes as the link's backup
old_record(){ rm "$RUNS/$G/backup/l.py"; cp "$R/a.py" "$RUNS/$G/backup/l.py"
  edit 'import hashlib; m.pop("backup_links"); m["backup_hashes"]["l.py"] = hashlib.sha256(b"x = 1\n").hexdigest()'; }
mkrepo l.py "$LINK"; run "rm l.py"; cp "$RUNS/$G/meta.json" "$T/meta.keep"; restore
[ $RC -eq 0 ] && islink l.py a.py && ok "a link the run deleted comes back as a link with the same target" || show "deleted link"
rm -f "$R/l.py"; cp "$T/meta.keep" "$RUNS/$G/meta.json"; old_record; restore
left l.py && [ ! -e "$R/l.py" ] && [ ! -L "$R/l.py" ] && ok "a deleted link in a run that recorded no link targets stays absent and is listed, never written as a regular file" || show "deleted link without a target"
mkrepo l.py "$LINK"; run "rm l.py && echo plain > l.py"; restore
[ $RC -eq 0 ] && islink l.py a.py && [ "$(readlink "$RUNS/$G/backup/l.py")" = a.py ] \
  && ok "a link the run replaced with a regular file comes back as the link; its backup is a link too, not the target's bytes" || show "replaced link"
rm -f "$R/l.py"; echo plain > "$R/l.py"; old_record; restore
left l.py && [ ! -L "$R/l.py" ] && [ "$(cat "$R/l.py")" = plain ] && ok "a replaced link in a run that recorded no link targets: the run's file stays and is listed" || show "replaced link without a target"
mkrepo l.py "$LINK"; rm "$R/l.py"; echo mine > "$R/l.py"; run "rm l.py"; restore
[ ! -L "$R/l.py" ] && [ "$(cat "$R/l.py" 2>/dev/null)" = mine ] && ok "a file the run deleted where the commit holds a link: the file it backed up comes back" || show "file over a committed link"

finish
