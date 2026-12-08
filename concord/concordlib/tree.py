"""The checkout as data: the paths in a write scope and the generated ones, the snapshot before and after a run, the
tree objects a run is graded on, the grading copies, and the files outside the checkout that the tamper watch hashes."""
import contextlib
import fnmatch
import glob
import hashlib
import os
import re
import shutil
import tempfile
from pathlib import Path

from .base import HERE, NOTES_DIR, branch_of, die, file_hash, git, is_main_checkout, repo_name, run_git


# Linked-folder scan noise: interpreter and tool caches a concurrent process may touch; never reported.
LINK_NOISE_GLOBS = ("__pycache__", "*.pyc", "*.pyo", ".DS_Store", ".pytest_cache", ".mypy_cache",
                    ".ruff_cache", ".hypothesis")
BACKUP_CAP_FILES = 5000
BACKUP_CAP_BYTES = 200 * 1024 * 1024

# Git metadata an executor must never touch (hooks run as the user on the next commit).
GIT_INTERNAL_FILES = ("config", "info/exclude", "info/attributes")

# Out-of-scope paths that are build, cache or runtime output: reported separately and not counted.
# A path is generated only when it is untracked or gitignored AND its basename or any parent directory
# name matches one of these globs (executors.conf `generated =` adds more), or when it is gitignored below
# a BUILD_GLOBS folder. Tracked files always count, and so does any gitignored file that is not build output
# (local configs, data, model files, payloads).
GENERATED_GLOBS = (
    "*.pyc", "*.pyo", "*.o", "*.obj", "*.a", "*.so", "*.dylib", "*.dll", "*.class", "*.log", "*.tmp", "*.swp",
    "*.orig", "*.rej", ".DS_Store", "Thumbs.db", ".coverage", ".coverage.*", "coverage.xml", "*.lcov",
    "__pycache__", "node_modules", ".venv", "venv", ".tox", ".nox", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".hypothesis", ".cache", "htmlcov", ".eggs", "*.egg-info", ".gradle", "cmake-build-*", "CMakeFiles",
    "DerivedData", ".build", "Pods",
)
# Folder names that hold build output in some projects and source in others (bin/ scripts, a tmp/ package): a path
# below one is generated only when .gitignore ignores it.
BUILD_GLOBS = ("build", "dist", "out", "target", "bin", "obj", "logs", "tmp", "temp")
# Never classed as generated: secrets and credentials always count.
PROTECTED_GLOBS = (".env", ".env.*", ".netrc", ".npmrc", ".pypirc", "*.pem", "*.key", "*.p12", "*.pfx",
                   "id_rsa*", "id_ed25519*", "*secret*", "*credential*")
# An ignored compiled Python cache is a module's bytecode, not a credential file: its name does not protect it.
BYTECODE_GLOBS = ("*.pyc", "*.pyo")


def path_matches(path, patterns):
    """Case-insensitive glob match against the full path or its basename."""
    full = path.lower()
    base = Path(path).name.lower()
    return any(fnmatch.fnmatch(full, p.lower()) or fnmatch.fnmatch(base, p.lower()) for p in patterns)


def generated_globs(conf):
    """Built-in generated globs plus executors.conf `generated = a, b` extras."""
    extra = re.split(r"[,\s]+", (conf or {}).get("generated", "").strip())
    return GENERATED_GLOBS + tuple(g for g in extra if g)


def is_generated(path, globs):
    """Basename or any parent directory name matches a generated glob (case-insensitive)."""
    parts = path.lower().split("/")
    return any(fnmatch.fnmatch(part, g.lower()) for part in parts for g in globs)


def is_protected(path, ignored=False):
    """Named like a secret or credential, unless it is an ignored compiled Python cache."""
    return path_matches(path, PROTECTED_GLOBS) and not (ignored and path_matches(path, BYTECODE_GLOBS))


def split_out_of_scope(paths, post, globs=GENERATED_GLOBS, pre=None):
    """Split out-of-scope paths into (source, generated). Generated = untracked or gitignored AND named like build or
    cache output (`globs`), or gitignored below a BUILD_GLOBS folder, in each snapshot that lists the path: `post` and,
    when given, `pre`, so a cache file the run deleted is classed like one it created or rewrote. Tracked files,
    secrets and credentials always count as source; an ignored bytecode cache is not protected by its name."""
    source, generated = [], []
    named = lambda status: globs + BUILD_GLOBS if status == "!!" else globs
    for p in paths:
        sides = [snap[p][0] for snap in (pre or {}, post) if p in snap] or [""]
        gen = not is_protected(p, all(status == "!!" for status in sides)) and all(
            status in ("!!", "??") and is_generated(p, named(status)) for status in sides)
        (generated if gen else source).append(p)
    return sorted(source), sorted(generated)


def edit_patterns(repo, files):
    """OpenCode `permission.edit` allow-patterns for the phase's Files: entries, in relative and absolute
    form. A directory covers its contents: an entry that ends with `/` gets its child patterns whether or not it
    exists yet, as does an entry that is a directory on disk. Everything else is denied for the edit/write/patch
    tools."""
    pats = []
    for entry in files:
        f = entry.rstrip("/")
        forms = [f, f + "/*", f + "/**"] if entry.endswith("/") or (repo / f).is_dir() else [f]
        for form in forms:
            pats += [form, str(repo / form)]
    return pats


def in_scope(path, files):
    for f in files:
        f = f.rstrip("/")
        if path == f or path.startswith(f + "/") or fnmatch.fnmatch(path, f):
            return True
    return False


def leaves_checkout(path):
    """Whether a path that a plan declares or a run record holds, read relative to the checkout, would leave it: an
    absolute path, or one with a `..` part. Such a path is refused where it enters, before a file operation joins it
    to the checkout, the backup, the pinned grading inputs or a grading copy."""
    return os.path.isabs(path) or ".." in Path(path).parts


def expand_scope(repo, files):
    """Concrete existing files covered by Files: entries (for backup), with a size/count cap."""
    out, seen, total = [], set(), 0
    for f in files:
        p = repo / f
        if p.is_file():
            cands = [f]
        elif p.is_dir():
            cands = sorted(str(q.relative_to(repo)) for q in p.rglob("*")
                           if q.is_file() and ".git" not in q.relative_to(repo).parts)
        elif any(ch in f for ch in "*?["):
            cands = []
            for m in sorted(glob.glob(os.path.join(glob.escape(str(repo)), f), recursive=True)):
                rel = os.path.relpath(m, repo)
                if rel.startswith("..") or not os.path.isfile(m):
                    continue
                cands.append(rel)
            # in_scope's `*` crosses `/` (a/*.py scopes a/sub/b.py) where glob's does not: the tracked and untracked
            # files it scopes are backed up too.
            listed = run_git(["ls-files", "-z", "-co", "--exclude-standard"], repo).stdout.split("\0")
            cands += sorted(n for n in listed if n and n not in cands and in_scope(n, [f]) and (repo / n).is_file())
        else:
            cands = []
        for c in cands:
            if c in seen:
                continue
            seen.add(c)
            size = (repo / c).stat().st_size
            if len(out) >= BACKUP_CAP_FILES or total + size > BACKUP_CAP_BYTES:
                return out, (f"backup capped at {BACKUP_CAP_FILES} files / {BACKUP_CAP_BYTES // 2**20} MB; "
                             "some in-scope files are not backed up")
            out.append(c)
            total += size
    return out, ""


def nested_worktrees(repo):
    """Other worktrees inside this checkout (.claude/worktrees/<TICKET>/), as relative prefixes. Their files belong to
    other ticket sessions, so they never count as changes of a run here."""
    res = run_git(["worktree", "list", "--porcelain"], repo)
    here, out = Path(repo).resolve(), []
    for line in res.stdout.splitlines():
        if line.startswith("worktree "):
            p = Path(line[9:]).resolve()
            if p != here and here in p.parents:
                out.append(p.relative_to(here).as_posix() + "/")
    return tuple(out)


def snapshot(repo, track_ignored=True):
    raw = run_git(["status", "--porcelain=v1", "-z", "-uall", "--no-renames",
                   *(["--ignored=traditional"] if track_ignored else [])], repo, text=False).stdout
    nested = nested_worktrees(repo)
    entries = {}
    for rec in raw.split(b"\0"):
        if len(rec) < 4:
            continue
        status = rec[:2].decode()
        path = rec[3:].decode("utf-8", "surrogateescape")
        if nested and path.startswith(nested):
            continue
        try:
            st = os.lstat(repo / path)       # a worktree's linked folder is a symlink: sign the link, not its target
            sig = [st.st_size, st.st_mtime_ns, st.st_mode]     # chmod leaves size and mtime alone
        except FileNotFoundError:
            sig = None
        entries[path] = [status, sig]
    return entries


def compare(pre, post, repo):
    changed, created, deleted = set(), set(), set()
    for path, (status, sig) in post.items():
        if path not in pre:
            if status.strip() == "D":
                deleted.add(path)
            elif status in ("??", "!!"):
                created.add(path)
            else:
                changed.add(path)
        elif [status, sig] != pre[path]:
            (deleted if sig is None else changed).add(path)
    for path in pre:
        if path not in post:
            (changed if (repo / path).exists() else deleted).add(path)
    return sorted(changed), sorted(created), sorted(deleted)


def tracked_modes(repo):
    """Permission bits (st_mode & 0o7777, read without following links) of every tracked file that exists. `git
    status` shows only the executable bit, so a run's report needs this record to see any other permission change."""
    res = run_git(["ls-files", "-z"], repo, text=False)
    modes = {}
    for raw in res.stdout.split(b"\0"):
        if raw:
            name = raw.decode("utf-8", "surrogateescape")
            with contextlib.suppress(FileNotFoundError):
                modes[name] = os.lstat(Path(repo) / name).st_mode & 0o7777
    return modes


def mode_changes(repo, before):
    """Tracked files whose permission bits differ from the `before` record (tracked_modes at the run's start), for a
    file that still exists. A state recorded before the record existed (None) reports nothing."""
    if before is None:
        return []
    return sorted(p for p, mode in tracked_modes(repo).items() if p in before and before[p] != mode)


def staged(repo):
    """Paths with changes in the index (a `git add` hides them from plain `git diff`)."""
    res = run_git(["diff", "--cached", "--name-only", "-z"], repo, text=False)
    return sorted(p.decode("utf-8", "surrogateescape") for p in res.stdout.split(b"\0") if p)


def index_entries(repo):
    """{path: "<mode> <blob> <stage>"} of every index entry as `git ls-files -s` lists it (the entries of a path in a
    merge conflict joined by "; "): the index a run's start and end compare entry by entry."""
    res = run_git(["ls-files", "-s", "-z"], repo, text=False)
    out = {}
    for rec in res.stdout.split(b"\0"):
        entry, tab, name = rec.partition(b"\t")
        if tab:
            path = name.decode("utf-8", "surrogateescape")
            out[path] = f"{out[path]}; {entry.decode()}" if path in out else entry.decode()
    return out


def index_changes(repo, st):
    """The paths whose index entries (mode, blob, stage) differ from a run's start (`st`, its state or meta), sorted: a
    path staged, restaged, unstaged or removed from the index, and both ends of a rename, whatever was staged before
    the run. A state recorded by 3.3.0 or earlier kept only the paths with staged changes, and is compared by those."""
    if "index_before" not in st:
        return sorted(set(staged(repo)) - set(st.get("staged_before") or []))
    before, now = st["index_before"], index_entries(repo)
    return sorted(p for p in set(before) | set(now) if before.get(p) != now.get(p))


def git_internals(repo):
    """sha256 of the git metadata an executor must never touch: config, info/exclude, info/attributes and
    every hook, in the repository's git dir and (for worktrees) the common dir."""
    out, dirs = {}, []
    for flag in ("--git-dir", "--git-common-dir"):
        d = Path(git(repo, "rev-parse", flag).strip())
        d = d if d.is_absolute() else (repo / d).resolve()
        if d not in dirs:
            dirs.append(d)
    for d in dirs:
        paths = [d / rel for rel in GIT_INTERNAL_FILES]
        if (d / "hooks").is_dir():
            paths += sorted((d / "hooks").iterdir())
        for p in paths:
            if p.is_file():
                out[os.path.relpath(p, repo)] = file_hash(p)
    return out


class TreeError(Exception):
    """git could not capture the checkout's tree (an unreadable or special file, for example); the text is git's."""


@contextlib.contextmanager
def temporary_index(repo, seed=None):
    """A function that runs git in `repo` on a temporary index (a copy of the index file `seed`, else an empty one) and
    returns its output; it raises TreeError when git fails. The real index and every ref stay as they are."""
    with tempfile.TemporaryDirectory(prefix="concord-tree-") as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": os.path.join(tmp, "index")}
        if seed:
            # copy2 keeps the index's mtime: git re-reads a file whose mtime is not older than the index (racily clean),
            # and a fresh mtime would pass a file rewritten in the index's second, at the same size, as unchanged
            shutil.copy2(seed, env["GIT_INDEX_FILE"])

        def run(*args, stdin=None):
            res = run_git(args, repo, text=not isinstance(stdin, bytes), stdin=stdin, env=env)
            if res.returncode != 0:
                err = res.stderr if isinstance(res.stderr, str) else res.stderr.decode(errors="replace")
                raise TreeError(err.strip() or f"git exited {res.returncode}")
            return res.stdout

        yield run


def capture_tree(repo, globs=GENERATED_GLOBS, keep=frozenset()):
    """The tree grading compares: the checkout's files as `git add -A` sees them (tracked and untracked, ignored ones
    left out), without the top-level PLAN_*.md plans (revisions govern a plan, grading does not) and without untracked
    cache output: an untracked path named like it (`globs`, the rule that keeps such output out of OUT OF SCOPE) that is
    no protected file and not in `keep` (a run's own and grading files). So `.gitignore` and the `generated` setting
    declare the writable build output. The tree is built in a temporary index seeded from the real one, without its
    assume-unchanged bits and without the skip-worktree bits of files the checkout holds, which would hide a changed
    file (a skip-worktree path the checkout lacks, as in a sparse checkout, keeps its index entry); build output is
    never read. Raises TreeError when git fails."""
    index = git(repo, "rev-parse", "--path-format=absolute", "--git-path", "index").strip()
    with temporary_index(repo, index) as run:
        listed = run("ls-files", "-v", "-z").split("\0")
        unwatched = [e[2:] for e in listed if e[:1].islower()]
        if unwatched:
            run("update-index", "--no-assume-unchanged", "-z", "--stdin", stdin="\0".join(unwatched))
        skipped = [e[2:] for e in listed if e[:1] in "Ss" and os.path.lexists(os.path.join(repo, e[2:]))]
        if skipped:
            run("update-index", "--no-skip-worktree", "-z", "--stdin", stdin="\0".join(skipped))
        run("add", "-u", "--", ".", ":(exclude,glob)PLAN_*.md")
        new = [p for p in run("ls-files", "--others", "--exclude-standard", "-z").split("\0")
               if p and not ("/" not in p and fnmatch.fnmatch(p, "PLAN_*.md"))
               and (p in keep or not is_generated(p, globs) or path_matches(p, PROTECTED_GLOBS))]
        if new:
            run("--literal-pathspecs", "-c", "advice.addEmbeddedRepo=false", "add", "--pathspec-from-file=-",
                "--pathspec-file-nul", stdin="\0".join(new))
        run("rm", "--cached", "-q", "--ignore-unmatch", "--", ":(glob)PLAN_*.md")
        return run("write-tree").strip()


def head_tree(repo, head):
    """The tree of commit `head` without the top-level PLAN_*.md plans, the way capture_tree leaves them out, so it can
    be compared with a graded candidate."""
    try:
        with temporary_index(repo) as run:
            run("read-tree", head)
            run("rm", "--cached", "-q", "--ignore-unmatch", "--", ":(glob)PLAN_*.md")
            return run("write-tree").strip()
    except TreeError as exc:
        die(f"cannot read the tree of {head}: {exc}")


def graded_tree(repo, rec):
    """capture_tree under a run's rule (`rec`, its state or meta): its generated globs and the files it keeps."""
    return capture_tree(repo, tuple(rec.get("generated_globs") or GENERATED_GLOBS), frozenset(rec.get("tree_keep") or ()))


def trees_stored(repo, *trees):
    """Whether git still holds these tree objects (nothing references them, so git gc prunes them after
    gc.pruneExpire)."""
    return all(run_git(["cat-file", "-e", t], repo).returncode == 0 for t in trees)


def tree_paths(repo, old, new, diff_filter=None):
    """The files that differ between two trees (`diff_filter`: git's --diff-filter, D for the files `new` lacks)."""
    flags = [f"--diff-filter={diff_filter}"] if diff_filter else []
    return sorted(p for p in git(repo, "diff-tree", "-r", "--name-only", "-z", *flags, old, new).split("\0") if p)


def read_blobs(repo, shas, timeout=None):
    """{object id: content} of the blobs, from one `git cat-file --batch`. Raises TreeError when git fails or a blob is
    not stored."""
    shas = list(dict.fromkeys(shas))
    if not shas:
        return {}
    res = run_git(["cat-file", "--batch"], repo, timeout=timeout, text=False,
                  stdin="".join(f"{s}\n" for s in shas).encode())
    if res.returncode != 0:
        raise TreeError(res.stderr.decode(errors="replace").strip() or f"git cat-file exited {res.returncode}")
    blobs, pos = {}, 0
    for sha in shas:                           # "<sha> blob <size>\n<bytes>\n" per blob
        eol = res.stdout.index(b"\n", pos)
        fields = res.stdout[pos:eol].split()
        if len(fields) != 3 or fields[1] != b"blob":
            raise TreeError(f"no blob {sha[:8]}")
        end = eol + 1 + int(fields[2])
        blobs[sha] = res.stdout[eol + 1:end]
        pos = end + 1
    return blobs


def raw_diff(repo, old, new):
    """[(path, old mode, old object id, new mode, new object id)] for each file that differs between two trees; a tree
    that lacks the file gives mode 000000 and the null object id. Raises TreeError when git fails."""
    res = run_git(["diff-tree", "-r", "--raw", "--no-renames", "--no-abbrev", "-z", old, new], repo, text=False)
    if res.returncode != 0:
        raise TreeError(res.stderr.decode(errors="replace").strip() or f"git diff-tree exited {res.returncode}")
    entries, tokens, i = [], res.stdout.split(b"\0"), 0
    while i + 1 < len(tokens):                 # ":<mode> <mode> <sha> <sha> <status>", then the path
        rec = tokens[i]
        if not rec.startswith(b":"):
            i += 1
            continue
        old_mode, new_mode, old_sha, new_sha, _status = rec[1:].decode().split()
        entries.append((tokens[i + 1].decode("utf-8", "surrogateescape"), old_mode, old_sha, new_mode, new_sha))
        i += 2
    return entries


def revert_to(repo, tree, base, pick):
    """`tree` with each file that differs from `base` and that `pick(path)` selects as `base` holds it (left out where
    `base` lacks it). Raises TreeError when git fails."""
    entries = [e for e in raw_diff(repo, tree, base) if pick(e[0])]
    if not entries:
        return tree
    with temporary_index(repo) as run:
        run("read-tree", tree)
        run("update-index", "-z", "--index-info",
            stdin="".join(f"{mode} {sha}\t{path}\0" for path, _old_mode, _old_sha, mode, sha in entries))
        return run("write-tree").strip()


def files_as_left(repo, tree, left):
    """The paths of `left` ({path: the tree a run left}) that `tree` holds as that run left them: the same mode and
    object, or absent from both. A path whose left tree is unknown or no longer stored is not one of them. Raises
    TreeError when git fails."""
    def entries(t, paths):
        res = run_git(["--literal-pathspecs", "ls-tree", "-r", "-z", t, "--", *paths], repo, text=False)
        if res.returncode != 0:
            raise TreeError(res.stderr.decode(errors="replace").strip() or f"git ls-tree exited {res.returncode}")
        found = {}
        for rec in filter(None, res.stdout.split(b"\0")):   # "<mode> <type> <object>\t<path>"
            fields, path = rec.split(b"\t", 1)
            mode, _type, sha = fields.decode().split()
            found[path.decode("utf-8", "surrogateescape")] = (mode, sha)
        return found
    if not left:
        return set()
    now, held = entries(tree, sorted(left)), set()
    for t in {t for t in left.values() if t and trees_stored(repo, t)}:
        paths = sorted(p for p, lt in left.items() if lt == t)
        then = entries(t, paths)
        held.update(p for p in paths if now.get(p) == then.get(p))
    return held


def tree_states(repo, old, new):
    """{path: [start hash, start mode, end hash, end mode]} for each file that differs between two trees: the SHA-256 of
    its content (a symlink's is its target text, as file_identity hashes a link) and its Git mode, "missing" with no
    mode where a tree lacks the file, "other" for an entry that is no file or link. Raises TreeError when git fails."""
    entries = raw_diff(repo, old, new)
    digest = {sha: hashlib.sha256(data).hexdigest() for sha, data in
              read_blobs(repo, [sha for _p, om, osha, nm, nsha in entries for mode, sha in ((om, osha), (nm, nsha))
                                if mode in ("100644", "100755", "120000")]).items()}

    def state(mode, sha):
        if mode == "000000":
            return ["missing", None]
        return [digest[sha], mode] if mode in ("100644", "100755", "120000") else ["other", mode]
    return {p: state(om, osha) + state(nm, nsha) for p, om, osha, nm, nsha in entries}


def beside(rec):
    """A predicate for the files of a run that held the lock beside this one (`rec`: its state or meta with
    `concurrent_files`): their changes are that run's work. This run's own Files: and its grading files stay its own."""
    concurrent, own, graders = rec.get("concurrent_files") or [], rec["files"], set(rec.get("grading_files") or [])
    return lambda p: in_scope(p, concurrent) and not in_scope(p, own) and p not in graders


class TreeWatch:
    """The graded tree across the post-run commands: after(command) captures it again (`capture`) and records in
    `changed` each path that command changed, except a path `skip` accepts (beside), and each pinned grading input
    (`pins`, files the tree does not hold) whose content or executable bit it changed. A capture that fails is
    recorded as a change: the results would describe an unknown tree."""

    def __init__(self, repo, tree, capture, skip, pins=()):
        self.repo, self.tree, self.capture, self.skip, self.changed = repo, tree, capture, skip, []
        self.pins = {f: pin_identity(Path(repo) / f) for f in pins}

    def after(self, command):
        for f, was in self.pins.items():
            if (now := pin_identity(Path(self.repo) / f)) != was:
                self.changed.append({"path": f, "command": command})
                self.pins[f] = now
        try:
            now = self.capture()
        except TreeError as exc:
            self.changed.append({"path": f"(the tree could not be captured: {exc})", "command": command})
            return
        if now != self.tree:
            self.changed += [{"path": p, "command": command} for p in tree_paths(self.repo, self.tree, now)
                             if not self.skip(p)]
            self.tree = now


WT_CONF = HERE / "worktrees.conf"      # wt.py's settings, beside concord.py


def grading_links(repo):
    """[(rel, target)] of the folders a grading copy links in, the untracked inputs that live outside the tree: the
    folders worktrees.conf shares for this repository (`<repo>.links`) and those wt.py linked into this worktree,
    each one the checkout holds as a folder or a link to one."""
    names = []
    with contextlib.suppress(OSError):
        for raw in WT_CONF.read_text().splitlines():
            key, eq, value = raw.split("#", 1)[0].partition("=")
            if eq and key.strip() == f"{repo_name(repo)}.links":
                names += value.split()
    names += [rel for rel, _target in linked_targets(repo)]
    return [(rel, (Path(repo) / rel).resolve()) for rel in dict.fromkeys(n.strip("/") for n in names if n.strip("/"))
            if not leaves_checkout(rel) and (Path(repo) / rel).is_dir()]


def pin_identity(path):
    """(sha256, executable) of the file a pinned grading input names, a link followed; ("missing", False) when no
    readable regular file is there."""
    try:
        st = os.stat(path)
    except OSError:
        return "missing", False
    if st.st_mode & 0o170000 != 0o100000:       # not a regular file
        return "missing", False
    return file_hash(path), bool(st.st_mode & 0o100)


def pin_grading_inputs(repo, run_dir, files, tree):
    """({path: sha256}, {path: executable}) of the grading files whose bytes the start tree `tree` does not hold (an
    ignored file, or a link whose target is outside the tree), each copied as the run starts to
    <run_dir>/grading-inputs/ with its resolved bytes and permission bits: every grading copy of the run holds these
    bytes, whatever the checkout's links and ignored files hold later. The tree holds the bytes of the other grading
    files."""
    top = Path(repo).resolve()
    held = {p for p in git(repo, "ls-tree", "-r", "--name-only", "-z", tree).split("\0") if p}
    pins, execs = {}, {}
    for f in files:
        src = Path(repo) / f
        target = Path(os.path.realpath(src))
        if src.is_file() and not (target.is_relative_to(top) and target.relative_to(top).as_posix() in held):
            dst = run_dir / "grading-inputs" / f
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            pins[f], execs[f] = pin_identity(dst)
    return pins, execs


def pins_moved(top, rec):
    """The pinned grading inputs of a run (`rec`, its state or meta) whose file under `top` (a checkout) no longer
    holds the content or the executable bit the run pinned (a run recorded by 3.1.1 pinned the content only)."""
    execs = rec.get("grading_inputs_exec") or {}
    out = []
    for f, sha in (rec.get("grading_inputs") or {}).items():
        now, executable = pin_identity(Path(top) / f)
        if now != sha or (f in execs and execs[f] != executable):
            out.append(f)
    return out


@contextlib.contextmanager
def grading_copy(repo, tree, run_dir=None, pins=(), commit=None):
    """A temporary worktree of the repository that grading commands run in: detached at `commit` with that commit's
    index (default: the checkout's HEAD, as for a checkout whose work is unstaged), its files `tree`, the folders
    grading_links names linked in, and the grading inputs the run pinned (`pins`, read from <run_dir>/grading-inputs/)
    written over their paths, also inside a linked folder. Hooks stay off. What a command writes stays in the copy,
    which is removed afterwards. Raises TreeError when git fails or a pinned path leaves the checkout."""
    base, parent = Path(tempfile.gettempdir()).resolve(), None
    if run_dir is not None:              # one path per run, so paths in command output match across its copies
        with contextlib.suppress(OSError):
            (base / f"concord-grade-{run_dir.name}").mkdir(mode=0o700)
            parent = base / f"concord-grade-{run_dir.name}"
    parent = parent or Path(tempfile.mkdtemp(prefix="concord-grade-", dir=base))
    work = parent / Path(repo).name
    head = commit or git(repo, "rev-parse", "HEAD").strip()
    made, added = [], False
    try:
        for cwd, args in ((repo, ["worktree", "add", "--detach", "--no-checkout", str(work), head]),
                          (work, ["read-tree", tree]), (work, ["checkout-index", "-a", "-f"]),
                          (work, ["read-tree", head])):
            res = run_git(["-c", "core.hooksPath=/dev/null", *args], cwd)
            if res.returncode != 0:
                raise TreeError(res.stderr.strip() or f"git {args[0]} exited {res.returncode}")
            added = True
        for rel, target in grading_links(repo):
            if not os.path.lexists(work / rel):
                (work / rel).parent.mkdir(parents=True, exist_ok=True)
                os.symlink(target, work / rel)
                made.append(work / rel)
        top = work.resolve()
        for f in pins:
            if leaves_checkout(f):
                raise TreeError(f"a pinned grading input leaves the checkout: {f}")
            dst = work / f
            # Inside a linked folder: each linked folder on the way becomes a folder of the copy whose entries link to
            # the linked folder's, so the copy holds the pinned bytes and never writes into the linked folder.
            for k in range(1, len(Path(f).parts)):
                hop = work.joinpath(*Path(f).parts[:k])
                if hop.is_symlink() and not hop.resolve().is_relative_to(top):
                    target = hop.resolve()
                    hop.unlink()
                    hop.mkdir()
                    for entry in sorted(target.iterdir()) if target.is_dir() else []:
                        os.symlink(entry, hop / entry.name)
                        made.append(hop / entry.name)
            if dst.is_symlink() or dst.is_file():
                dst.unlink()
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(run_dir / "grading-inputs" / f, dst)
        yield work
    finally:
        for link in made:              # the copy goes without reaching into a linked folder
            with contextlib.suppress(OSError):
                link.unlink()
        if added:
            run_git(["worktree", "remove", "--force", str(work)], repo)
        shutil.rmtree(parent, ignore_errors=True)


@contextlib.contextmanager
def graded_copy(repo, run_dir, rec, tree):
    """(work, watch): a grading copy of `tree` holding the run's pinned grading inputs, and a TreeWatch of that copy
    under the run's rule (`rec`, its state or meta)."""
    pins = rec.get("grading_inputs") or {}
    with grading_copy(repo, tree, run_dir, pins) as work:
        yield work, TreeWatch(work, graded_tree(work, rec), lambda: graded_tree(work, rec), beside(rec), pins)


def changed_keys(before, after):
    """`key (new|removed|modified)` for each key whose value differs between two {key: hash} maps, sorted."""
    return sorted(f"{k} ({'new' if k not in before else 'removed' if k not in after else 'modified'})"
                  for k in set(before) | set(after) if before.get(k) != after.get(k))


def state_changes(repo, st):
    """What differs from a run's start state besides the checkout's files, each a change that rejects a run: HEAD,
    the branch, index entries changed since the start, git internals, and Concord's and the agent config's files."""
    head, branch = git(repo, "rev-parse", "HEAD").strip(), branch_of(repo)
    return (([f"HEAD moved {st['head_before'][:10]} -> {head[:10]}"] if head != st["head_before"] else [])
            + ([f"branch changed {st['branch_before']} -> {branch}"] if branch != st["branch_before"] else [])
            + [f"{p} (staged)" for p in index_changes(repo, st)]
            + [f"{x} (git internals)" for x in changed_keys(st.get("git_internals") or {}, git_internals(repo))]
            + [f"{x} (outside the checkout)" for x in
               (changed_keys(st["outside"], outside_files(repo)) if "outside" in st else [])])


def in_write_scope(rec, path):
    """Whether a run may write `path`: its write scope (Files: and Follow-through:), and for a planner session run also
    the plan and the grading files (the planner writes the tests that grade a phase and edits the plan). Any other run
    never writes the plan or a grading file, not even one its write scope covers (the repository's Cases file, a plan
    that a `Follow-through:` pattern matches). `rec` is a run's state or meta."""
    if rec.get("executor") == "planner":
        return in_scope(path, [*rec["files"], rec["plan"], *rec["grading_files"]])
    return in_scope(path, rec["files"]) and path not in rec["grading_files"] and path != rec["plan"]


def phase_base(rec):
    """The tree a phase run's change is measured from (`rec`, its state or meta): the start tree of the first of the
    phase's attempts since its last PASS, which the run recorded as it started (`phase_base`), else its own start
    tree."""
    return rec.get("phase_base") or rec.get("start_tree")


def observed_change(repo, rec):
    """The files a closed run (`rec`: its meta.json, or the abort.json of the changes that --abort observed at recovery)
    was seen to change: the changed, created and deleted files its snapshots found, and the files that differ between
    its start tree and the tree it left (`end_tree`, else its candidate) while git stores both, which also catches a
    change that git status misses. A file of a run that held the lock beside it (beside) is that run's."""
    files = {f for key in ("changed", "created", "deleted") for f in rec.get(key) or []}
    start, left = rec.get("start_tree"), rec.get("end_tree") or rec.get("candidate")
    if start and left and trees_stored(repo, start, left):
        other = beside(rec)
        files.update(p for p in tree_paths(repo, start, left) if not other(p))
    return sorted(files)


PHASE_RECORDS = ("phase_changes", "phase_recovered", "phase_unmatched")


def phase_owned(rec, path, concurrent=()):
    """Whether a change of `path` since the phase base belongs to the run's phase, so grading and review cover it: a
    file of its Files: or its write scope, or a file that a record of an earlier attempt names (`phase_changes`,
    `phase_recovered`, `phase_unmatched`: phase_changes in store), whoever made its content, and that no run beside
    this one (`concurrent`) claims. Any other file is not the phase's, whatever another run's Files: name: a declared
    scope says what a run may change, not what it changed."""
    named = any(path in (rec.get(key) or {}) for key in PHASE_RECORDS)
    return in_scope(path, rec["files"]) or in_write_scope(rec, path) or (named and not in_scope(path, concurrent))


def unknown_authors(recovered, unmatched, files=None):
    """The files a record of an earlier attempt names but whose current content no record attributes, each with its
    evidence, for a message: the ones that the changes observed at recovery name (`recovered`) and the ones whose
    closing record does not show their current content (`unmatched`), only `files` when given; "" when none."""
    keep = lambda p: files is None or p in files
    return ", ".join([f"{p} (observed at recovery by --abort of {', '.join(ids)})"
                      for p, ids in sorted(recovered.items()) if keep(p)]
                     + [f"{p} (named by the closing record of {ids[-1]}, which does not show its current content)"
                        for p, ids in sorted(unmatched.items()) if keep(p)])


def earlier_change(changes, recovered, unmatched):
    """The files that the phase's earlier attempts' records name, for a message: the ones whose content a closing record
    shows (`changes`), then the others with their evidence (unknown_authors); "" when no record names a file."""
    unknown = unknown_authors(recovered, unmatched)
    return "; ".join(filter(None, [", ".join(sorted(changes)), unknown and "who made it is not known: " + unknown]))


def phase_leftovers(repo, rec, tree, concurrent=()):
    """The files outside the run's write scope whose content an earlier attempt's closing record shows
    (`phase_changes`) and that `tree` still holds changed: they differ between the phase base and `tree` but not
    between the run's start tree and `tree` (that is the run's own change), and no run beside this one claims them.
    The files whose author no record shows (`phase_recovered`, `phase_unmatched`) never count. [] for a run with no
    earlier attempt to measure from."""
    changes, base = rec.get("phase_changes") or {}, phase_base(rec)
    if not changes or base == rec["start_tree"]:
        return []
    own = set(tree_paths(repo, rec["start_tree"], tree))
    return [p for p in tree_paths(repo, base, tree)
            if p in changes and p not in own and not in_write_scope(rec, p) and not in_scope(p, concurrent)]


def scope_ignored(st, snap):
    """{path: snapshot entry} of the gitignored files a snapshot (`snap`) holds in a run's write scope (`st`, its state)
    that are not build or cache output: part of the run's change that no tree holds."""
    ignored = [p for p, entry in snap.items() if entry[0] == "!!" and in_write_scope(st, p)]
    globs = tuple(st.get("generated_globs") or GENERATED_GLOBS)
    return {p: snap[p] for p in split_out_of_scope(ignored, snap, globs, st["pre"])[0]}


def graded_state(repo, st, snap):
    """What a verdict holds the checkout of a run to besides its tree and its plan (state_problems): the permission bits
    of the tracked files and the gitignored files that are not build or cache output (`snap`, a snapshot taken now) in
    the run's write scope (`st`, its state), as they are when the run is graded."""
    return {"modes_after": {p: mode for p, mode in tracked_modes(repo).items() if in_write_scope(st, p)},
            "ignored_after": scope_ignored(st, snap)}


def state_problems(repo, st, meta, graded=False):
    """What differs from the state a run is graded in besides its tree, by the rules that reject a run at its end
    (finish_run), against its start (`st`, its state): HEAD, the branch, the index, git internals and the files outside
    the checkout (state_changes), the plan of a run that may not write it, and the permission bits of the tracked files
    outside its write scope. With `graded` (a verdict), also against the grade (`meta`, its meta): the plan, and in the
    write scope the permission bits of the tracked files and the gitignored files that are not build or cache output,
    which no tree holds (a meta recorded by 3.3.0 or earlier has no such record, so these are not compared). A file of
    a run that held the lock beside this one is that run's. Not compared: a gitignored file outside the write scope
    that changed after the run (no grading copy reads it, and the session's own tools write such files), and the
    linked folders (every checkout that shares one writes there)."""
    skip, plan = beside(meta), Path(repo) / st["plan"]
    out = state_changes(repo, st)
    if graded and file_hash(plan) != meta["plan_hash_after"]:
        out.append(f"{st['plan']} (the plan changed since the run was graded)")
    elif not graded and not in_write_scope(st, st["plan"]) and file_hash(plan) != st["plan_hash"]:
        out.append(f"{st['plan']} (the plan changed since the run started)")
    if st.get("modes_before") is not None:
        ref = {p: mode for p, mode in st["modes_before"].items() if not in_write_scope(st, p)}
        ref.update((meta.get("modes_after") or {}) if graded else {})
        out += [f"{p} (permission bits changed)" for p in mode_changes(repo, ref) if not skip(p)]
    after = meta.get("ignored_after") if graded else None
    if after is not None:
        now = snapshot(repo, st["track_ignored"])
        out += [f"{p} (gitignored file changed)" for p in sorted(set(scope_ignored(st, now)) | set(after))
                if after.get(p) != now.get(p) and not skip(p)]
    return out


def package_entries():
    """{path: mode, with the content hash or the link target} of concordlib/ and every entry below it. A folder or a link
    counts by what it is, not by what is behind it: Python can load from a folder that this process cannot list."""
    out, root = {}, HERE / "concordlib"
    for p in [root, *(Path(d, n) for d, dirs, files in os.walk(root) for n in dirs + files)]:
        with contextlib.suppress(OSError):                  # an entry of a folder that cannot be searched; its mode says so
            out[p] = "%o %s" % (os.lstat(p).st_mode,
                                os.readlink(p) if p.is_symlink() else file_hash(p) if p.is_file() else "")
    return out


def outside_files(repo):
    """{display path: hash} for Concord's own files (package_entries for its package), this repository's notes, the
    Claude/OpenCode config and (from a worktree) the main checkout's rule files: what an executor could change to
    loosen its rules. Files other sessions edit as a matter of course (other repositories' notes, Concord's tests,
    settings.local.json) are not watched. Files inside `repo` are skipped: the working-tree snapshot covers them."""
    repo_r = Path(repo).resolve()
    home_r = Path.home().resolve()
    out = {}

    def add(p, state=None):                                 # state: what package_entries read
        try:
            p = Path(p)
            if state is None and (not p.is_file() or p.name == "runs.jsonl"):
                return
            rp = p if state else p.resolve()
            if rp == repo_r or repo_r in rp.parents:
                return
            try:
                disp = "~/" + rp.relative_to(home_r).as_posix()
            except ValueError:
                disp = str(rp)
            out[disp] = state or file_hash(rp)
        except OSError:
            return

    for path, state in package_entries().items():
        add(path, state)
    home = Path.home()
    for pat in (HERE.glob("*.py"), HERE.glob("*.md"), HERE.glob("*.conf"), HERE.glob("__pycache__/*"),
                [NOTES_DIR / f"{repo_name(repo)}.md", home / ".claude" / "CLAUDE.md", home / ".claude" / "settings.json"],
                (home / ".claude").glob("agents/*"), (home / ".claude").glob("commands/*"),
                (home / ".claude").glob("hooks/*"), (home / ".config" / "opencode").glob("*.json"),
                (home / ".config" / "opencode").glob("*.jsonc")):
        for p in pat:
            add(p)
    if not is_main_checkout(repo):
        common = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
        main_claude = common.parent / ".claude"
        for p in tuple(main_claude.glob("hookify.*.local.md")) + (main_claude / "settings.json",):
            add(p)
    return out


def linked_targets(repo):
    """[(rel, target)] for the folders wt.py linked into this worktree (from <git-dir>/.wt-links), kept only
    while the symlink resolves to an existing target outside the checkout. No .wt-links -> no linked folders."""
    repo_r = Path(repo).resolve()
    gitdir = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-dir").strip())
    mark = gitdir / ".wt-links"
    if not mark.is_file():
        return []
    out = []
    for raw in mark.read_text(errors="replace").splitlines():
        rel = raw.strip()
        if not rel or rel.startswith(".claude/"):
            continue
        link = repo_r / rel
        if not link.is_symlink():
            continue
        target = link.resolve()
        if not target.exists() or target == repo_r or repo_r in target.parents:
            continue
        out.append((rel, target))
    return out


def changed_since(root, since, globs=LINK_NOISE_GLOBS, cap=200_000):
    """Sorted posix paths under `root` (root itself as "") whose lstat mtime or ctime is >= since. Symlinks
    are never followed and generated directories are pruned in place; the walk counts every entry it examines
    and stops once it has examined `cap` of them, appending the cap marker."""
    root = Path(root)
    hits, examined, capped = [], 0, False

    def consider(rel):
        nonlocal examined, capped
        examined += 1
        if is_generated(rel, globs):
            return
        try:
            st = os.lstat(root / rel)
        except OSError:
            return
        if st.st_mtime >= since or st.st_ctime >= since:
            hits.append(rel)

    consider("")
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rels = [(Path(dirpath) / name).relative_to(root).as_posix() for name in dirnames]
        dirnames[:] = [name for name, rel in zip(dirnames, rels) if not is_generated(rel, globs)]
        for rel in rels:
            consider(rel)
            if examined >= cap:
                capped = True
                break
        if capped:
            break
        for name in filenames:
            consider((Path(dirpath) / name).relative_to(root).as_posix())
            if examined >= cap:
                capped = True
                break
        if capped:
            break
    out = sorted(hits)
    return out + [f"... (scan capped at {cap} entries)"] if capped else out


def tree_numstat(repo, old, new):
    """{path: (added, removed)} for each file that differs between two trees, (None, None) for a binary file: read
    NUL-delimited with renames off, so a created file counts its lines as added and a deleted one as removed. Raises
    TreeError when git fails."""
    res = run_git(["diff-tree", "-r", "--numstat", "-z", "--no-renames", old, new], repo, text=False)
    if res.returncode != 0:
        raise TreeError(res.stderr.decode(errors="replace").strip() or f"git diff-tree exited {res.returncode}")
    stats = {}
    for rec in res.stdout.split(b"\0"):
        cols = rec.split(b"\t", 2)
        if len(cols) == 3:
            stats[cols[2].decode("utf-8", "surrogateescape")] = \
                (None, None) if cols[0] == b"-" else (int(cols[0]), int(cols[1]))
    return stats


def line_count(path):
    try:
        if path.is_dir():
            return "directory"
        if path.stat().st_size > 5_000_000:
            return "large file"
        with open(path, "rb") as fh:
            return f"{sum(1 for _ in fh)} lines"
    except OSError:
        return "?"


def stored_trees(repo, meta):
    """(phase base, candidate) of a graded run: its graded change is measured from the phase base (phase_base). Exit 2
    when git no longer holds them: --grade grades the current files while the start tree is stored, else the phase
    runs again."""
    start, cand = phase_base(meta), meta["candidate"]
    if not trees_stored(repo, start, cand):
        run = meta.get("run_id") or "the run"
        die(f"the trees of {run} are no longer stored (git gc prunes unreferenced objects after gc.pruneExpire): "
            + (f"concord.py --grade {run} grades the current files" if trees_stored(repo, start)
               else "run the phase again"), code=2)
    return start, cand
