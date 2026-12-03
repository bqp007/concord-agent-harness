"""The diffs reviewers read: a file's text at a commit, the hunks, binary and cut files, and the exported head."""
import os
import re
import subprocess
import sys

from .base import PR_TIMEOUT, die, run_git
from .tree import path_matches, stored_trees


REVIEW_DIFF_CAP = 300_000


def review_diff(repo, meta, files, cap=REVIEW_DIFF_CAP):
    """The run's graded change: `git diff <start tree> <candidate> -- <files>` as the reviewer reads it (text forced, a
    binary file by name only), whatever the checkout holds now, cut at `cap` characters unless it is None."""
    start, cand = stored_trees(repo, meta)
    parts = []
    for f in files:
        if is_binary_change(repo, start, cand, f):
            parts.append(binary_diff_note(f))
            continue
        res = run_git(["--literal-pathspecs", "diff", *OPAQUE_DIFF, start, cand, "--", f], repo, text=False)
        text = res.stdout.decode("utf-8", errors="backslashreplace")
        blocks = re.split(r"(?m)^diff --git ", text)[1:]
        if len(blocks) > 1:         # a file that changed type: git writes one block per side, keep the hunks under one header
            text = (f"diff --git a/{f} b/{f}\n--- a/{f}\n+++ b/{f}\n"
                    + "".join(b[b.find("\n@@") + 1:] for b in blocks if "\n@@" in b))
        parts.append(text)
    diff = "".join(parts)
    if cap is not None and len(diff) > cap:
        diff = diff[:cap] + f"\n[diff truncated at {cap} characters; read the files for the rest]\n"
    return diff


def top_folder(path):
    """First path component, or "." for a file at the repository root (diff groups for the cap refusals)."""
    return path.split("/")[0] if "/" in path else "."


def diff_hunks(diff_text):
    """New-side line ranges per path from the `@@ -a[,b] +c[,d] @@` headers of a unified diff:
    {path: [(start, end), ...]} with end = c + max(d, 1) - 1. The path comes from the `+++ b/<path>`
    (or `+++ <path>`) header that follows a `--- ` line; a `/dev/null` old side (added file) is allowed."""
    hunks = {}
    path = None
    prev_minus = False
    left = 0                       # new-side lines still to come in the current hunk body
    for line in (diff_text or "").split("\n"):
        if left > 0:
            if not line.startswith("-"):
                left -= 1          # context or added line; removed lines do not count on the new side
            continue
        if line.startswith("--- "):
            prev_minus = True
            continue
        if line.startswith("+++ ") and prev_minus:
            spec = line[4:].split("\t", 1)[0].strip()
            if len(spec) > 1 and spec[0] == spec[-1] == '"':       # git C-quotes non-ASCII and special paths
                spec = spec[1:-1].encode("latin-1", "backslashreplace").decode("unicode_escape") \
                    .encode("latin-1").decode("utf-8", "replace")
            if spec.startswith(("a/", "b/")):
                spec = spec[2:]
            path = None if spec == "/dev/null" else spec
            prev_minus = False
            continue
        prev_minus = False
        m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
        if m and path:
            c = int(m.group(1))
            d = int(m.group(2)) if m.group(2) is not None else 1
            hunks.setdefault(path, []).append((c, c + max(d, 1) - 1))
            left = d
    return hunks


DIFF_TRUNCATED = "[diff truncated at"


def glob_list(value):
    return [g.strip() for g in (value or "").split(",") if g.strip()]


def filter_pr_files(all_files, only, exclude):
    """(kept, excluded) after `--files` (keep matching) and `--exclude` (drop matching, but record)."""
    files = all_files
    only_globs = glob_list(only)
    if only_globs:
        files = [f for f in files if path_matches(f, only_globs)]
    excluded = [f for f in files if path_matches(f, glob_list(exclude))]
    if excluded:
        drop = set(excluded)
        files = [f for f in files if f not in drop]
    return files, excluded


OPAQUE_DIFF = ("--no-color", "--text", "--no-textconv", "--no-ext-diff")


def reviewer_git_diff(repo, args, what):
    """The text of a reviewer-facing git diff: read as bytes (no newline translation), decoded as UTF-8 with backslash
    escapes for invalid bytes, so each byte is visible and two different bytes never look alike. Exit 3 on failure."""
    res = run_git(args, repo, timeout=PR_TIMEOUT, text=False)
    if res.returncode != 0:
        die(f"{what} failed: {res.stderr.decode(errors='replace').strip()}", code=3)
    return res.stdout.decode("utf-8", errors="backslashreplace")


def binary_diff_note(path):
    """What a reviewer sees of a binary file: its name, never its content (a review never covers it, D12)."""
    return f"diff --git a/{path} b/{path}\nBinary files a/{path} and b/{path} differ (content not shown)\n"


def diff_names(repo, revs, no_renames=False, fail_msg=None):
    """File names of `git diff revs` as a list: `-z` (NUL-separated, never C-quoted, so names with `"`, `\\` or
    control characters survive) and `core.quotePath=false`. Exit 3 when git fails, with `fail_msg` when given."""
    args = ["-c", "core.quotePath=false", "diff", "--name-only", "-z"]
    if no_renames:
        args.append("--no-renames")
    res = run_git([*args, *revs], repo, timeout=PR_TIMEOUT)
    if res.returncode != 0:
        die(fail_msg or f"git diff --name-only {' '.join(revs)} failed: {res.stderr.strip()}", code=3)
    return [f for f in res.stdout.split("\0") if f]


def pr_cap_exit(files, parts, total, subject="PR diff"):
    """Refuse an oversized diff: print the file groups (top folder, chars) and exit 2, no model call."""
    groups = {}
    for f in files:
        key = top_folder(f)
        chars, names = groups.get(key, (0, []))
        groups[key] = (chars + len(parts[f]), names + [f])
    print(f"delegate: {subject} is {total:,} chars, over the {REVIEW_DIFF_CAP:,} cap; review it one group per call "
          f"with --files GLOB[,GLOB]:", file=sys.stderr)
    for key, (chars, names) in sorted(groups.items()):
        print(f"  {key}: {chars:,} chars, {len(names)} file(s): {', '.join(names)}", file=sys.stderr)
    print("split the change, or use --packet for an Opus reviewer", file=sys.stderr)
    raise SystemExit(2)


def extract_head_tree(repo, head, run_dir, name="tree"):
    """Write the committed tree of `head` (a commit or a tree) from `repo` into <run_dir>/<name> and return that
    folder; the reviewer reads the reviewed code there whatever the checkout holds. The tree is exactly what is
    committed: git ls-tree lists it and one git cat-file --batch call supplies each blob's bytes, so export
    attributes, filters and eol conversion never apply. Mode 100755 is an executable file, 120000 a symlink whose
    target is the blob, 160000 (a submodule) an empty directory. A path that is absolute or has a `..` component is
    refused (PR content is untrusted).
    Dies with code 3 when git fails or a path is refused."""
    tree = run_dir / name
    tree.mkdir()
    res = run_git(["ls-tree", "-r", "-z", "--full-tree", head], repo, timeout=PR_TIMEOUT, text=False)
    if res.returncode != 0:
        die(f"git ls-tree {head[:8]} failed: {res.stderr.decode(errors='replace').strip()}", code=3)
    entries = []
    for rec in res.stdout.split(b"\0"):
        if not rec:
            continue
        meta, _, raw = rec.partition(b"\t")
        mode, _kind, sha = meta.decode().split()
        path = raw.decode("utf-8", "surrogateescape")
        if path.startswith("/") or ".." in path.split("/"):
            die(f"refused tree path {path!r} in {head[:8]}: absolute or with a '..' component", code=3)
        entries.append((mode, sha, path))
    blobs = [sha for mode, sha, _p in entries if mode != "160000"]
    try:
        out = subprocess.run(["git", "-C", str(repo), "cat-file", "--batch"], input="".join(f"{b}\n" for b in blobs).encode(),
                             capture_output=True, timeout=PR_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        die(f"git cat-file --batch failed: {exc}", code=3)
    if out.returncode != 0:
        die(f"git cat-file --batch failed: {out.stderr.decode(errors='replace').strip()}", code=3)
    data, pos = {}, 0
    for sha in blobs:
        eol = out.stdout.index(b"\n", pos)
        fields = out.stdout[pos:eol].split()
        if len(fields) != 3 or fields[1] != b"blob":
            die(f"git cat-file --batch: no blob {sha[:8]} in {head[:8]}", code=3)
        size = int(fields[2])
        data[sha] = out.stdout[eol + 1:eol + 1 + size]
        pos = eol + 1 + size + 1
    top = tree.resolve()
    for mode, sha, path in entries:
        dest = tree / path
        # a symlink an earlier entry wrote never carries a write out of the tree, and a path is written once
        if not dest.parent.resolve().is_relative_to(top) or os.path.lexists(dest):
            die(f"refused tree path {path!r} in {head[:8]}: it repeats a path or leads out through a symlink", code=3)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if mode == "160000":
            dest.mkdir(exist_ok=True)
        elif mode == "120000":
            # every link reads as its text, as git does with core.symlinks=false: no link of the copy, alone or through
            # another link, can lead a reader out of it
            dest.write_bytes(data[sha])
            dest.chmod(0o644)
        else:
            dest.write_bytes(data[sha])
            dest.chmod(0o755 if mode == "100755" else 0o644)
    return tree


def blob_text(repo, rev, path):
    """The UTF-8 text of `<rev>:<path>` via `git cat-file blob` (bytes). None when git fails (missing path,
    bad rev) or the bytes are not valid UTF-8. The path lives inside the `<rev>:<path>` object name, so a leading
    dash or spaces are literal, never options."""
    try:
        res = subprocess.run(["git", "-C", str(repo), "cat-file", "blob", f"{rev}:{path}"],
                             capture_output=True, timeout=PR_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0:
        return None
    try:
        return res.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return None


def blob_bytes(repo, rev, path):
    """The bytes of `<rev>:<path>`, or None when it does not exist there (an added or a deleted file)."""
    res = run_git(["cat-file", "blob", f"{rev}:{path}"], repo, timeout=PR_TIMEOUT, text=False)
    return res.stdout if res.returncode == 0 else None


def is_binary_change(repo, old_rev, new_rev, path):
    """D12: a file is binary when a NUL byte is in either version. The blobs decide, never a `-diff` attribute."""
    return any(b is not None and b"\0" in b for b in (blob_bytes(repo, old_rev, path), blob_bytes(repo, new_rev, path)))
