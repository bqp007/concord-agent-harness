"""--restore: the run's backed-up files put back where the checkout still holds the run's end state."""
import json
import os
import shutil
import time

from .base import die, file_identity, file_mode, repo_root, run_git
from .tree import leaves_checkout
from .store import checkout_reserved, find_run
from .verdicts import tree_entry_mode


def tracked_link(repo, head, f):
    """True when `f` is a symlink (mode 120000) in commit `head`: the only evidence an older run leaves of a link."""
    if not head:
        return False
    res = run_git(["--literal-pathspecs", "ls-tree", "-z", head, "--", f], repo, text=False)
    return res.returncode == 0 and tree_entry_mode(res.stdout, f) == "120000"


def cmd_restore(args):
    """--restore under this checkout's whole lock (checkout_reserved), so no run writes between a file's check and its
    restore. Exit 1 when the restore is partial (restore_run)."""
    with checkout_reserved(repo_root(args.repo or os.getcwd()), f"--restore {args.restore}"):
        return restore_run(args)


def restore_run(args):
    """Put the run's backed-up files back, in the checkout the run was recorded in, and only where the file still holds
    the run's end state (type, executable bit and content SHA-256 that the run records when it finishes; a symlink
    counts by its target text and is never written through) and the backup still matches its start hash. Any
    other file is listed as not restored and left as it is, so later work is never overwritten; a file that already
    holds its start state needs nothing. A backup path that leaves the repository (absolute, with a `..` part, or
    resolving outside it) is refused. Exit 0 when
    every path the run touched holds its start state afterwards; exit 1 (partial) when a backed-up file is not
    restored, a change has no backup, a created path is left in place or a deleted file is still missing."""
    repo = repo_root(args.repo or os.getcwd())
    run_dir = find_run(repo, args.restore, want="started")
    meta_path = run_dir / "meta.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else \
        json.loads((run_dir / "state.json").read_text())
    if str(meta.get("repo") or "") != str(repo):
        die(f"{run_dir.name} was recorded in {meta.get('repo') or 'an unknown checkout'}, not in {repo}; run --restore "
            "there", code=2)
    ends, starts = meta.get("end_hashes") or {}, meta.get("backup_hashes") or {}
    kinds, execs = meta.get("end_kinds") or {}, meta.get("end_exec") or {}
    start_kinds, start_exec = meta.get("start_kinds") or {}, meta.get("start_exec") or {}
    links = meta.get("backup_links") or {}        # a link's text at the run's start; absent in a run recorded before it existed
    modes = meta.get("end_modes") or {}          # absent in a run recorded before it existed: the old check stands
    top = repo.resolve()
    newest = 0
    for f in (meta.get("changed") or []) + (meta.get("created") or []):
        try:
            if os.path.isfile(repo / f):
                newest = max(newest, os.stat(repo / f).st_mtime)
        except OSError:
            continue
    target = max(time.time(), newest + 1)
    partial = False
    for f in meta.get("backed_up", []):
        dst = repo / f
        if leaves_checkout(f) or not (top / f).resolve().is_relative_to(top):   # a hand-edited record included
            print(f"{f}: not restored (its path leaves the repository)")
            partial = True
            continue
        if f not in ends or f not in starts or f not in kinds or f not in execs:
            print(f"{f}: not restored (the run's end state is not recorded (the run did not finish, or a version before 3.0 ran it))")
            partial = True
            continue
        now = file_identity(dst)
        if now != (kinds[f], execs[f], ends[f]):
            if f in start_kinds and f in start_exec and now == (start_kinds[f], start_exec[f], starts[f]):
                print(f"{f}: already holds its start state")
                continue
            what = ("its type, executable bit or content" if now[0] != kinds[f] or now[1] != execs[f] else "its content")
            print(f"{f}: not restored ({what} changed after the run ended; the file is left as it is)")
            partial = True
            continue
        if f in modes and file_mode(dst) != modes[f]:
            print(f"{f}: not restored (its permission mode changed after the run ended; the file is left as it is)")
            partial = True
            continue
        if kinds[f] not in ("file", "missing"):      # a file the run deleted and nobody made again is restored
            print(f"{f}: not restored (it is a {kinds[f]}, not a regular file; a restore never writes through a symlink)")
            partial = True
            continue
        if file_identity(run_dir / "backup" / f)[2] != starts[f]:     # a backed-up link is compared as the link
            print(f"{f}: not restored (the backup no longer matches the hash recorded at the run's start)")
            partial = True
            continue
        # a run recorded before backup_links existed: a path committed as a link at the run's start may have been one
        was_link = f in links or ("backup_links" not in meta and tracked_link(repo, meta.get("head_before"), f))
        if was_link and f not in links:
            print(f"{f}: not restored (it was a symlink and this run did not record its target; a restore never turns a link into a regular file)")
            partial = True
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if f in links:
                if os.path.lexists(dst):           # the regular file the run left in the link's place (checked above)
                    dst.unlink()
                os.symlink(links[f], dst)
                print(f"restored {f} (symlink to {links[f]})")
                continue
            shutil.copy2(run_dir / "backup" / f, dst)
            print(f"restored {f}")
            try:
                os.utime(dst, (target, target))
            except OSError as exc:
                print(f"note: mtime of {f} not updated: {exc.strerror or exc}")
        except OSError as exc:
            print(f"{f}: not restored ({exc.strerror or exc})")
            partial = True
    created = [p for p in meta.get("created", []) if os.path.lexists(repo / p)]     # a dangling link is a path left too
    if created:
        print("files created by the run (not removed; delete them yourself if unwanted): " + ", ".join(created))
    not_restored = [p for p in meta.get("out_of_scope", []) if p not in created] + \
                   [p for p in meta.get("changed", []) if p not in meta.get("backed_up", []) and p not in created]
    not_restored = sorted(set(not_restored))
    if not_restored:
        print("NOT restored (no backup; out of scope or not covered by Files:): " + ", ".join(not_restored)
              + "\n  inspect with `git diff -- <path>`; for tracked files `git checkout -- <path>` reverts "
                "ALL uncommitted changes in them, including yours")
    if meta.get("deleted"):
        print("deleted by the run (not restored unless listed above): " + ", ".join(meta["deleted"]))
    missing = [p for p in meta.get("deleted") or [] if not os.path.lexists(repo / p)]
    if partial or created or not_restored or missing:
        print(f"PARTIAL RESTORE of {run_dir.name}: not every path the run touched holds its start state (see above)")
        return 1
    return 0
