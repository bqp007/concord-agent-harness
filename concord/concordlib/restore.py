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


def restore_refusal(repo, run_dir, meta, f):
    """Why the backed-up file `f` is not put back, "" when it already holds its start state, None when it may be put
    back."""
    ends, starts = meta.get("end_hashes") or {}, meta.get("backup_hashes") or {}
    kinds, execs = meta.get("end_kinds") or {}, meta.get("end_exec") or {}
    start_kinds, start_exec = meta.get("start_kinds") or {}, meta.get("start_exec") or {}
    modes = meta.get("end_modes") or {}          # absent in a run recorded before it existed: the old check stands
    top = repo.resolve()
    if leaves_checkout(f) or not (top / f).resolve().is_relative_to(top):   # a hand-edited record included
        return "its path leaves the repository"
    if f not in ends or f not in starts or f not in kinds or f not in execs:
        return "the run's end state is not recorded (the run did not finish, or a version before 3.0 ran it)"
    now = file_identity(repo / f)
    if now != (kinds[f], execs[f], ends[f]):
        if f in start_kinds and f in start_exec and now == (start_kinds[f], start_exec[f], starts[f]):
            return ""
        what = "its type, executable bit or content" if now[0] != kinds[f] or now[1] != execs[f] else "its content"
        return f"{what} changed after the run ended; the file is left as it is"
    if f in modes and file_mode(repo / f) != modes[f]:
        return "its permission mode changed after the run ended; the file is left as it is"
    if kinds[f] not in ("file", "missing"):      # a file the run deleted and nobody made again is restored
        return f"it is a {kinds[f]}, not a regular file; a restore never writes through a symlink"
    if file_identity(run_dir / "backup" / f)[2] != starts[f]:     # a backed-up link is compared as the link
        return "the backup no longer matches the hash recorded at the run's start"
    # a run recorded before backup_links existed: a path committed as a link at the run's start may have been one
    if "backup_links" not in meta and tracked_link(repo, meta.get("head_before"), f):
        return ("it was a symlink and this run did not record its target; a restore never turns a link into a regular "
                "file")
    return None


def put_back(repo, run_dir, f, link, mtime):
    """Write the backup of `f` back with the time `mtime`, or the link it was (`link`, its target text). Returns the
    error's text when that fails."""
    dst = repo / f
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        if link is not None:
            if os.path.lexists(dst):           # the regular file the run left in the link's place (restore_refusal)
                dst.unlink()
            os.symlink(link, dst)
            print(f"restored {f} (symlink to {link})")
            return None
        shutil.copy2(run_dir / "backup" / f, dst)
        print(f"restored {f}")
        try:
            os.utime(dst, (mtime, mtime))
        except OSError as exc:
            print(f"note: mtime of {f} not updated: {exc.strerror or exc}")
    except OSError as exc:
        return exc.strerror or str(exc)
    return None


def print_left(repo, meta):
    """List the run's changes that no backup covers; returns whether one of them still stands."""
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
    return bool(created or not_restored or [p for p in meta.get("deleted") or [] if not os.path.lexists(repo / p)])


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
    newest = 0
    for f in (meta.get("changed") or []) + (meta.get("created") or []):
        try:
            if os.path.isfile(repo / f):
                newest = max(newest, os.stat(repo / f).st_mtime)
        except OSError:
            continue
    mtime, links, partial = max(time.time(), newest + 1), meta.get("backup_links") or {}, False
    for f in meta.get("backed_up", []):
        why = restore_refusal(repo, run_dir, meta, f)
        if why == "":
            print(f"{f}: already holds its start state")
            continue
        why = why or put_back(repo, run_dir, f, links.get(f), mtime)
        if why:
            print(f"{f}: not restored ({why})")
            partial = True
    if print_left(repo, meta) or partial:
        print(f"PARTIAL RESTORE of {run_dir.name}: not every path the run touched holds its start state (see above)")
        return 1
    return 0
