"""The checkout as data: the paths in a write scope and the generated ones, the snapshot before and after a run, the
tree objects a run is graded on and the grading copies."""
import contextlib
import fnmatch
import glob
import hashlib
import os
import re
import shutil
import tempfile
from pathlib import Path

from .base import HERE, die, git, repo_name, run_git


BACKUP_CAP_FILES = 5000
BACKUP_CAP_BYTES = 200 * 1024 * 1024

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


def pin_grading_inputs(repo, run_dir, files, tree):
    """The grading files whose bytes the start tree `tree` does not hold (an ignored file, or a link whose target is
    outside the tree), each copied as the run starts to <run_dir>/grading-inputs/ with its resolved bytes and permission
    bits: every grading copy of the run holds these bytes, whatever the checkout's links and ignored files hold later.
    The tree holds the bytes of the other grading files. Returns their paths."""
    top = Path(repo).resolve()
    held = {p for p in git(repo, "ls-tree", "-r", "--name-only", "-z", tree).split("\0") if p}
    pinned = []
    for f in files:
        src = Path(repo) / f
        target = Path(os.path.realpath(src))
        if src.is_file() and not (target.is_relative_to(top) and target.relative_to(top).as_posix() in held):
            dst = run_dir / "grading-inputs" / f
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            pinned.append(f)
    return pinned


@contextlib.contextmanager
def grading_copy(repo, tree, run_dir=None, pins=()):
    """A temporary worktree of the repository that grading commands run in: detached at the checkout's HEAD with
    HEAD's index (a checkout whose work is unstaged), its files `tree`, the folders grading_links names linked in, and
    the grading inputs the run pinned (`pins`, read from <run_dir>/grading-inputs/) written over their paths, also
    inside a linked folder. Hooks stay off. What a command writes stays in the copy, which is removed afterwards.
    Raises TreeError when git fails or a pinned path leaves the checkout."""
    base, parent = Path(tempfile.gettempdir()).resolve(), None
    if run_dir is not None:              # one path per run, so paths in command output match across its copies
        with contextlib.suppress(OSError):
            (base / f"concord-grade-{run_dir.name}").mkdir(mode=0o700)
            parent = base / f"concord-grade-{run_dir.name}"
    parent = parent or Path(tempfile.mkdtemp(prefix="concord-grade-", dir=base))
    work = parent / Path(repo).name
    head = git(repo, "rev-parse", "HEAD").strip()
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


def grading_changes(repo, rec, tree):
    """The grading files outside the run's write scope that the run changed (its start tree against `tree`) or that an
    earlier attempt of the phase changed and `tree` still holds changed: a file that an earlier attempt's closing
    record names (`phase_changes`), or that changed while an attempt was open (`phase_recovered`, whoever made it), and
    that differs between the phase base and `tree`. A grading file that changed between attempts with no attempt's
    record naming it (`phase_unmatched`, such as the planner's fix of a test) does not count, nor does a file that a
    run beside this one claims."""
    earlier = {**(rec.get("phase_changes") or {}), **(rec.get("phase_recovered") or {})}
    changed = set(tree_paths(repo, rec["start_tree"], tree))
    if earlier and phase_base(rec) != rec["start_tree"]:
        changed.update(p for p in tree_paths(repo, phase_base(rec), tree) if p in earlier)
    concurrent = rec.get("concurrent_files") or []
    return sorted(p for p in changed if in_scope(p, rec["grading_files"]) and not in_write_scope(rec, p)
                  and not in_scope(p, concurrent))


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
