"""What every other module builds on: the Concord folder and its settings files, the stop with a message and an exit
code (die), the model and executor settings, git (run_git and the layout cache), the checkout, ticket and fork
identities, the plan text one command reads, and whole-file writes and file locks."""
import argparse
import contextlib
import fcntl
import hashlib
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .plan import approval_text, extract_phase as _plan_extract_phase, phase_key, PlanError
from .records import read_checkout_id, read_fork_record
from .rules import _flat


HERE = Path(__file__).resolve().parents[1]      # the folder that holds concord.py and the settings files
CONF = HERE / "executors.conf"
MODELS = HERE / "models.conf"
NOTES_DIR = HERE / "repo-notes"
INDEX = HERE / "runs.jsonl"          # cross-repo run index (best effort; may be read-only in a sandbox)
PR_TIMEOUT = 120          # seconds for every gh / git subprocess on the --review-pr / --pr-status path
TEST_PATH = re.compile(r"(^|/)(tests?|spec)/|(^|/)test_|_test\.|\.test\.", re.I)


def die(msg, code=2):
    print(f"delegate: {msg}", file=sys.stderr)
    sys.exit(code)


def read_kv_lines(path):
    """Yield (left, right) for `left = right` lines, skipping whole-line and ' #' comments."""
    if not path.exists():
        return
    for raw in path.read_text().splitlines():
        if raw.lstrip().startswith("#"):
            continue
        line = re.split(r"\s#", raw, maxsplit=1)[0].strip()
        if "=" in line:
            left, right = line.split("=", 1)
            yield left.strip(), right.strip()


def load_conf():
    return dict(read_kv_lines(CONF))


def conf_flag(conf, key, default):
    value = conf.get(key, "").strip().lower()
    if value in ("yes", "true", "on", "1"):
        return True
    if value in ("no", "false", "off", "0"):
        return False
    return default


def load_models():
    entries, settings = [], {}
    for left, right in read_kv_lines(MODELS):
        if left in ("default", "ladder", "lint", "frontier"):     # frontier: no longer read; older copies hold it
            settings[left] = right
            continue
        parts = right.split()
        if len(parts) != 2:
            print(f"delegate: models.conf: skipping malformed line for {left!r}", file=sys.stderr)
            continue
        aliases = [a.strip() for a in left.split(",") if a.strip()]
        entries.append({"aliases": aliases, "executor": parts[0], "model": parts[1]})
    return entries, settings


# The git queries that only ask where a checkout and its git folders are. Their answers change only when a worktree or
# repository is made, moved or removed (or its config or the GIT_* environment changes), so while one concord.py command
# runs, run_git answers them from GIT_LAYOUT, keyed by the folder's real path and the GIT_* environment: the first
# layout query of a folder asks git all of them in one call (GIT_LAYOUT_ALL prints one line per query, in their order).
# GIT_LAYOUT is emptied whenever the command runs a git command through run_git that can change a layout
# (changes_layout), when an executor, reviewer or plan command ends (run_process, run_check) and when a test pause ends.
# The git commands concord.py starts outside run_git never make, move or remove a worktree or repository. main() turns
# the cache on: a process that loads concord.py as a module keeps GIT_LAYOUT None and asks git every time.
GIT_LAYOUT_QUERIES = (
    ("rev-parse", "--show-toplevel"), ("rev-parse", "--git-dir"), ("rev-parse", "--git-common-dir"),
    ("rev-parse", "--path-format=absolute", "--git-dir"), ("rev-parse", "--path-format=absolute", "--git-common-dir"),
    ("rev-parse", "--path-format=absolute", "--git-path", "index"))
GIT_LAYOUT_ALL = ("rev-parse", "--show-toplevel", "--git-dir", "--git-common-dir", "--path-format=absolute", "--git-dir",
                  "--git-common-dir", "--git-path", "index")
GIT_LAYOUT = None


def keep_git_layout():
    """Keep the layout answers for this command only (see GIT_LAYOUT_QUERIES)."""
    global GIT_LAYOUT
    GIT_LAYOUT = {}


def forget_git_layout():
    """Empty GIT_LAYOUT (see GIT_LAYOUT_QUERIES)."""
    if GIT_LAYOUT:
        GIT_LAYOUT.clear()


def changes_layout(args):
    """True when the git command line `args` (what follows `git -C <folder>`) can make, move or remove a checkout or
    repository or change where git finds one: `init`, `clone`, `worktree` other than `worktree list`, and `config`
    other than a read."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in ("-c", "-C") else 1
    sub, rest = (args[i], args[i + 1:]) if i < len(args) else ("", [])
    if sub == "config":
        return not any(a in ("--get", "--get-all", "--get-regexp", "--list", "-l") for a in rest)
    return sub in ("init", "clone") or (sub == "worktree" and rest[:1] != ["list"])


def run_git(args, repo, timeout=None, text=True, stdin=None, env=None):
    """Run git, turning a missing git binary or a timeout into exit 3 naming git instead of a traceback. text=False
    returns bytes (no newline translation) and takes `stdin` as bytes. A layout query (GIT_LAYOUT_QUERIES) is answered
    from GIT_LAYOUT while a concord.py command runs."""
    if GIT_LAYOUT is not None and text and tuple(args) in GIT_LAYOUT_QUERIES:
        where = (os.path.realpath(str(repo)), tuple(sorted((k, v) for k, v in os.environ.items() if k.startswith("GIT_"))))
        if where not in GIT_LAYOUT:
            res, GIT_LAYOUT[where] = spawn_git(GIT_LAYOUT_ALL, repo, timeout), {}
            lines = res.stdout.splitlines()
            if res.returncode == 0 and len(lines) == len(GIT_LAYOUT_QUERIES):    # else, such as in a .git folder, one by one
                GIT_LAYOUT[where] = {q: subprocess.CompletedProcess(res.args, 0, line + "\n", "")
                                     for q, line in zip(GIT_LAYOUT_QUERIES, lines)}
        known = GIT_LAYOUT[where]
        if tuple(args) not in known:
            res = spawn_git(args, repo, timeout)
            if res.returncode != 0:
                return res
            known[tuple(args)] = res
        return known[tuple(args)]
    if changes_layout(args):
        forget_git_layout()
    return spawn_git(args, repo, timeout, text, stdin, env)


def spawn_git(args, repo, timeout=None, text=True, stdin=None, env=None):
    try:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=text, timeout=timeout,
                              input=stdin, env=env)
    except OSError:
        die("git not found on PATH (install git)", code=3)
    except subprocess.TimeoutExpired:
        die(f"git {' '.join(args)} timed out after {timeout}s", code=3)


def git(repo, *args, timeout=None):
    res = run_git(args, repo, timeout=timeout)
    if res.returncode != 0:
        die(f"git {' '.join(args)} failed: {res.stderr.strip()}")
    return res.stdout


def repo_root(start):
    res = run_git(["rev-parse", "--show-toplevel"], start, timeout=PR_TIMEOUT)
    if res.returncode != 0:
        die(f"not inside a git repository: {start}")
    return Path(res.stdout.strip())


def repo_name(repo):
    """Folder name of the MAIN checkout (a worktree is named after its ticket)."""
    common = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    return common.parent.name if common.name == ".git" else Path(repo).name


def owner_rules(repo):
    """The owner rules of the repository's notes: their text above the `## Observations` heading, or '' without
    notes. Only these bind, so the configuration lines (Cases, Risk floor, Suite) are read here; what a session
    records under Observations is advisory."""
    path = NOTES_DIR / f"{repo_name(repo)}.md"
    text = path.read_text(errors="replace") if path.is_file() else ""
    return re.split(r"^##\s+Observations\s*$", text, maxsplit=1, flags=re.M | re.I)[0]


def runs_root(repo, make=True):
    """The folder of the run records, in the repository's common git folder. make=False, for a command that only reads:
    the folder may be missing."""
    common = Path(git(repo, "rev-parse", "--git-common-dir", timeout=PR_TIMEOUT).strip())
    if not common.is_absolute():
        common = (repo / common).resolve()
    root = common / "concord"
    if make:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)    # owner only: prompts, logs and copied inputs live below
    return root


def git_dir(repo):
    return Path(git(repo, "rev-parse", "--path-format=absolute", "--git-dir").strip())


def fork_record(repo):
    """{"snapshot", "origin", "branch", "head"} from the .wt-fork file of a fork made by wt.py; {} elsewhere."""
    return read_fork_record(git_dir(repo))


def checkout_id(repo, make=True):
    """The random id of this checkout, kept in its own git folder (`concord-id`, so each worktree has one). A fork
    made by an older wt.py has none: it reads its `.wt-fork` origin's, and writes nothing into the fork. Otherwise the
    file is created here (make=False: the id is None); os.link is an exclusive create that never shows a half-written
    file, and a concurrent creator's file wins."""
    gitdir = git_dir(repo)
    path = gitdir / "concord-id"
    existing = read_checkout_id(gitdir)
    if existing is not None:
        return existing
    origin = fork_record(repo).get("origin")
    if origin and Path(origin).is_dir():
        return checkout_id(origin, make)
    if not make:
        return None
    new, tmp = secrets.token_hex(8), gitdir / f"concord-id.{os.getpid()}"
    tmp.write_text(new + "\n")
    try:
        os.link(tmp, path)
    except FileExistsError:
        return path.read_text().strip()
    finally:
        tmp.unlink()
    return new


def ticket_checkout(repo):
    """The checkout a ticket belongs to: the origin of a fork made by wt.py (while it exists), else the repo itself.
    The ticket's base is its HEAD at the ticket's first gated run."""
    origin = fork_record(repo).get("origin")
    return Path(origin) if origin and Path(origin).is_dir() else Path(repo)


def ticket_hash(cid, plan_rel):
    """(ticket id, ticket key): the key is `<checkout id>::<plan path>`, the id its first 16 hex characters of SHA-256."""
    key = f"{cid}::{plan_rel}"
    return hashlib.sha256(key.encode()).hexdigest()[:16], key


def ticket_id(repo, plan_rel, make=True):
    return ticket_hash(checkout_id(repo, make), plan_rel)


def fork_origin(repo):
    """(branch, head) the PR gate credits the run to. In a fork made by wt.py that is the branch and HEAD of the
    checkout the fork came from (its .wt-fork file); elsewhere the checkout's own. The run's own start state
    (head_before) stays the fork's, which --restore and review diffs compare against."""
    rec = fork_record(repo)
    if rec.get("branch") and rec.get("head"):
        return rec["branch"], rec["head"]
    return branch_of(repo), git(repo, "rev-parse", "HEAD").strip()


def branch_of(repo):
    res = run_git(["symbolic-ref", "-q", "--short", "HEAD"], repo)
    return res.stdout.strip() if res.returncode == 0 else "(detached)"


def file_hash(path):
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return "missing"


def file_mode(path):
    """The permission bits (st_mode & 0o7777) of a regular file, or None when it cannot be read."""
    try:
        return os.stat(path).st_mode & 0o7777
    except OSError:
        return None


def file_identity(path):
    """(kind, executable, content hash) of a path without following a symlink: kind is "file", "link", "missing" or
    "other"; the hash of a link is the SHA-256 of its target text. --restore compares all three (and file_mode)."""
    p = Path(path)
    try:
        if p.is_symlink():
            return "link", False, hashlib.sha256(os.readlink(p).encode("utf-8", "surrogateescape")).hexdigest()
        st = p.stat()
    except OSError:
        return "missing", False, "missing"
    if st.st_mode & 0o170000 != 0o100000:       # not a regular file
        return "other", False, "other"
    return "file", bool(st.st_mode & 0o100), file_hash(p)


def phase_arg(text):
    """argparse type for --lint and --begin."""
    key = phase_key(text)
    if key is None:
        raise argparse.ArgumentTypeError(f"invalid phase {text!r}: use a number such as 2, or 2.1 for a sub-phase")
    return key


def extract_phase(plan_text, number):
    """The phase text; a missing phase stops the command as before."""
    try:
        return _plan_extract_phase(plan_text, number)
    except PlanError as e:
        die(str(e), e.code)


def pid_alive(pid, group=False):
    try:
        (os.killpg if group else os.kill)(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def is_main_checkout(repo):
    gd = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-dir").strip())
    cd = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    return gd == cd


def read_plan(repo, value):
    """The plan file and its text, or exit 2 with the reason: not found, unreadable, or not UTF-8."""
    plan = Path(value)
    if not plan.is_absolute():
        plan = repo / plan
    if not os.path.isfile(plan):
        die(f"plan not found: {plan}")
    try:
        data = plan.read_bytes()
    except OSError as exc:
        die(f"plan not readable: {plan} ({exc.strerror})")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        die(f"plan is not UTF-8 text: {plan}")
    PLAN_READ[str(plan)] = text
    return plan, os.path.relpath(plan, repo), text


PLAN_READ = {}      # str(plan path) -> the text read_plan returned: one read per command feeds gate, phase, acceptance, snapshot


def plan_text(plan):
    """The plan text this command read (read_plan), never a second read of the file."""
    return PLAN_READ[str(plan)]


def load_plan_phase(args, phase):
    repo = repo_root(args.repo or os.getcwd())
    plan, plan_rel, text = read_plan(repo, args.plan)
    phase_text = extract_phase(approval_text(text), phase)       # the reading the approval and the run use
    return repo, plan, plan_rel, phase_text


def write_atomic(path, data, sync=False):
    """`path` replaced whole with `data`, text or bytes (a temp file beside it and os.replace): a reader sees the old or
    the new file. sync: the data is on disk before the replace."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb" if isinstance(data, bytes) else "w") as fh:
            fh.write(data)
            if sync:
                fh.flush()
                os.fsync(fh.fileno())
        os.replace(tmp, str(path))
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def test_pause(point):
    """Test hook: CONCORD_TEST_PAUSE=<point>[,<point>]:<dir> writes <dir>/<point>.ready and waits up to 60 s for
    <dir>/<point>.go: in --verdict after meta.json is read and before its meta lock is taken (point: verdict); in a
    review's record under the ledger lock, after the ledger is read and extended and before it is written (point:
    record); and in decision_lock right before drift.lock is taken, so before drift_update reads drift.json under it
    (point: drift)."""
    points, _, folder = (os.environ.get("CONCORD_TEST_PAUSE") or "").partition(":")
    if not folder or point not in points.split(","):
        return
    (Path(folder) / f"{point}.ready").write_text(f"{os.getpid()}\n")
    deadline = time.time() + 60
    while not (Path(folder) / f"{point}.go").exists() and time.time() < deadline:
        time.sleep(0.05)
    forget_git_layout()                           # the test may have changed the checkout meanwhile


def _trim(text):
    return _flat(text).rstrip(". ")


@contextlib.contextmanager
def file_lock(path):
    """One exclusive flock on `path` (created when absent), re-entrant inside one process: a caller may hold it around a
    function that takes it again. Closing the descriptor releases the lock."""
    path = Path(path)
    mine = LEDGER_LOCKS_HELD.get(str(path), 0)
    if mine:
        LEDGER_LOCKS_HELD[str(path)] = mine + 1
        try:
            yield
        finally:
            LEDGER_LOCKS_HELD[str(path)] -= 1
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o644)
    except OSError as exc:
        die(f"lock {path} not opened: {exc}", code=3)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        LEDGER_LOCKS_HELD[str(path)] = 1
        yield
    finally:
        LEDGER_LOCKS_HELD.pop(str(path), None)
        os.close(fd)


LEDGER_LOCKS_HELD = {}


def _rel_files(root):
    """{path relative to root: absolute path} of the regular files under root; os.walk only, so a name the OS
    refuses to look up is skipped instead of raising (Path.rglob raises OSError on Python 3.9)."""
    files = {}
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            p = os.path.join(dirpath, name)
            if os.path.isfile(p):
                files[os.path.relpath(p, root)] = p
    return files
