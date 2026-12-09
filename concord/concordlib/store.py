"""The records a command writes: the checkout's lock and its holders, the run folders and how a run id resolves, the
tickets' approvals (drift.json), the review ledgers and meta.json."""
import contextlib
import fcntl
import json
import os
import re
import signal
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from . import records
from .records import pr_key, RecordError
from .rules import _flat, phase_run_folder
from .base import die, file_lock, git_dir, pid_alive, runs_root, test_pause, write_atomic
from .executors import norm
from .tree import files_as_left, in_scope, observed_change


def lock_holders(lock):
    """The holders of <git-dir>/concord.lock (records.lock_holders); a damaged lock exits 2, so it never reads as
    free."""
    try:
        return records.lock_holders(lock)
    except RecordError as exc:
        die(str(exc))


@contextlib.contextmanager
def lock_guard(lock):
    """The mutex beside the lock file: every read and write of the lock happens under its flock. The mutex
    file stays after the lock file goes."""
    fd = os.open(lock.with_name(lock.name + ".mutex"), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield lock_holders(lock)              # read under the mutex, so a concurrent write is never half seen
    finally:
        os.close(fd)                          # the close releases the flock too


def write_holders(lock, holders):
    """Store the holders (the caller holds the mutex); the file is deleted when the last holder leaves. The file is
    replaced whole, so an interrupted write never leaves a lock that reads as free."""
    if holders:
        write_atomic(lock, json.dumps({"holders": holders}))
    else:
        lock.unlink(missing_ok=True)


def lock_file(repo):
    """Per-checkout lock: <git-dir>/concord.lock, so each worktree (one per ticket session) has its own lock
    while run folders stay shared in <git-common-dir>/concord/."""
    return git_dir(repo) / "concord.lock"


def lock_alive(h):
    """True while the holder's process or its harness process group runs. A manual (--begin) holder lives
    until --end or --abort. A field that is not a pid counts as dead."""
    if h.get("manual"):
        return True
    for key, group in (("pid", False), ("child", True)):
        pid = h.get(key)
        if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 and pid_alive(pid, group=group):
            return True
    return False


def glob_root(entry):
    """The literal directories before a Files entry's first glob part ('' at the top), or None for a plain path."""
    parts = entry.split("/")
    return next(("/".join(parts[:i]) for i, part in enumerate(parts) if re.search(r"[*?\[]", part)), None)


def files_overlap(p, q):
    """True when two Files entries can name one file: equal, in_scope either way, or a glob whose literal
    directories hold the other entry or sit inside it (files that do not exist yet count, so it errs to overlap)."""
    if p == q or in_scope(p, [q]) or in_scope(q, [p]):
        return True
    rp, rq = glob_root(p), glob_root(q)
    if rp is None and rq is None:
        return False
    a, b = p if rp is None else rp, q if rq is None else rq
    return a == "" or b == "" or a == b or in_scope(a, [b]) or in_scope(b, [a])


def lock_overlap(files, theirs):
    """The first entry of another run's Files that can name a file this run lists (files_overlap)."""
    return next((q for q in theirs for p in files if files_overlap(p, q)), None)


def check_free(holders, files):
    """Refuse this run when a live holder must block it: a manual (--begin) holder, a holder with no files, an
    overlap with its Files, or no Files for this run beside a holder. The overlap message names the path."""
    for h in holders:
        if h.get("manual"):
            die(f"run {h.get('run')} is still open (started with --begin); finish it with "
                f"--end {h.get('run')} or --abort {h.get('run')}")
    for h in holders:
        theirs = h.get("files") or []
        collide = (f"another delegated run is active in this checkout ({h.get('run')}); edits would collide (wait for "
                   "it to end, or run this phase in a fork: wt.py fork <TICKET> <phase>)")
        both = lock_overlap(files, theirs)
        if not theirs:
            die(f"{collide} (it lists no Files:)")
        if not files:
            die(f"{collide} (this run lists no Files:)")
        if both:
            die(f"{collide} (both list {both})")


def acquire_lock(repo, run_id, manual=False, files=()):
    """Lock this run's write scope (Files: and Follow-through:): runs with disjoint scopes share a checkout, and a manual (--begin) lock stays held
    until --end or --abort. Dead non-manual holders are dropped, and each side records the other's Files as
    `shared`, so a concurrent run's edits are not out of scope. A lock in the pre-3.0 format (the one shared
    <git-common-dir>/concord/.lock) is refused, never read as free."""
    legacy = runs_root(repo) / ".lock"
    lock = lock_file(repo)
    files = list(dict.fromkeys(f.rstrip("/") for f in files if f.rstrip("/")))
    if legacy != lock and legacy.exists():
        die(f"{legacy} is a lock in a pre-3.0 format: finish or abort the run that holds it with the version that "
            "started it, or delete that file when no run is active; this version will not read it as free")
    try:
        old = json.loads(lock.read_text())
    except (OSError, ValueError):
        old = None
    if isinstance(old, dict) and old.get("run") and not isinstance(old.get("holders"), list):
        die(f"{lock} is a lock in a pre-3.0 format (one holder, no Files): finish or abort the run that holds it with "
            "the version that started it, or delete that file when no run is active; this version will not read it "
            "as free")
    me = {"pid": None if manual else os.getpid(), "child": None, "run": run_id, "manual": manual,
          "repo": str(repo), "files": files, "shared": []}
    with lock_guard(lock) as holders:
        holders = [h for h in holders if lock_alive(h)]        # dead non-manual holders are dropped
        for h in holders:
            h["files"], h["shared"] = list(h.get("files") or []), list(h.get("shared") or [])
        check_free(holders, files)
        for h in holders:
            h["shared"] = sorted(set(h["shared"]) | set(files))
            me["shared"] = sorted(set(me["shared"]) | set(h["files"]))
        write_holders(lock, holders + [me])
    return lock


def record_child(repo, run_id, pid):
    """Record the harness's process group under the mutex, so a concurrent acquire cannot lose it."""
    lock = lock_file(repo)
    if not lock.exists():
        return
    with lock_guard(lock) as holders:
        for h in holders:
            if h.get("run") == run_id:
                h["child"] = pid
        write_holders(lock, holders)


def lock_shared(repo, run_id):
    """The Files of the runs that hold the lock beside `run_id`, as recorded on its holder ([] when it lists
    none). `finish_run` keeps their paths out of OUT OF SCOPE."""
    lock = lock_file(repo)
    if not lock.exists():
        return []
    with lock_guard(lock) as holders:
        for h in holders:
            if h.get("run") == run_id:
                return list(h.get("shared") or [])
    return []


ABORT_WAIT_S = 45              # --abort: how long the dispatcher of a live run gets to stop its executor and exit


def stop_executor(repo, run_id):
    """Before --abort releases a live executor run's holder: SIGTERM to its dispatcher (the holder's pid), which stops
    and reaps its executor and releases its holder (run_process), then the executor's process group (the holder's
    child) is killed if it still runs, as it does when its dispatcher is gone. Exits 2, keeping the lock, when the
    executor outlives both. A session (--begin) holder or a dead holder needs nothing stopped."""
    lock = lock_file(repo)
    if not lock.exists():
        return
    with lock_guard(lock) as holders:
        h = next((h for h in holders if h.get("run") == run_id), None)
    if not h or h.get("manual") or not lock_alive(h):
        return
    valid = lambda x: isinstance(x, int) and not isinstance(x, bool) and x > 1 and x != os.getpid()
    pid, child = h.get("pid"), h.get("child")

    def wait(alive, seconds):
        end = time.monotonic() + seconds
        while alive() and time.monotonic() < end:
            time.sleep(0.2)
        return not alive()

    if valid(pid) and pid_alive(pid):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGTERM)
        wait(lambda: pid_alive(pid), ABORT_WAIT_S)
    if valid(child):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if not pid_alive(child, group=True):
                break
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(child, sig)
            wait(lambda: pid_alive(child, group=True), 10)
        if pid_alive(child, group=True):
            die(f"the executor of {run_id} (process group {child}) still runs after SIGKILL; the lock is kept: stop it, "
                f"then --abort {run_id} again")


@contextlib.contextmanager
def checkout_reserved(repo, what):
    """This checkout's whole lock, held for `what` (`--grade RUN`, `--restore RUN`) while it captures the checkout and
    writes: a holder with no Files, so no run starts beside it; it starts only when no live run holds the lock."""
    with lock_guard(lock_file(repo)) as holders:
        busy = [h.get("run") for h in holders if lock_alive(h)]
    if busy:
        die(f"{what} needs this checkout to itself while it reads and writes it, and run {busy[0]} holds its lock: "
            f"let it finish (--end or --abort a session run), then run {what} again")
    acquire_lock(repo, what)
    try:
        yield
    finally:
        release_lock(repo, what)


def release_lock(repo, run_id=None):
    """Release this run's holder (run_id), or every holder whose pid is this process (None). The other holders
    keep their `shared` list."""
    lock = lock_file(repo)
    if lock.exists():
        with lock_guard(lock) as holders:
            match = (lambda h: h.get("run") == run_id) if run_id else \
                (lambda h: h.get("pid") == os.getpid())
            keep = [h for h in holders if not match(h)]
            if run_id and len(keep) == len(holders) and holders:
                die(f"lock belongs to run {holders[0].get('run')}, not {run_id}")
            write_holders(lock, keep)


def new_run_dir(root, label, phase, prefix=""):
    """A new run folder, owner only. mkdir is the exclusive create: a name a concurrent run took first moves on to
    the next suffix."""
    base_id = f"{datetime.now():%Y%m%d-%H%M%S}-{prefix}{norm(label)[:24] or 'run'}-p{phase}"
    run_id, n = base_id, 1
    while True:
        try:
            (root / run_id).mkdir(mode=0o700)
            return root / run_id
        except FileExistsError:
            n += 1
            run_id = f"{base_id}-{n}"


DRIFT_KEYS = ("tickets", "verdicts", "estimates", "reports")   # not a 3.0.x checkout entry; the last three are 3.0.x records


def load_drift(root):
    try:
        data = json.loads((root / "drift.json").read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


@contextlib.contextmanager
def drift_update(root, locked=False):
    """drift.json, loaded under drift.lock (locked: the caller holds it) and written back when the block ends without
    an error and changed it. Pruned on write: a ticket whose checkout folder is gone and that holds no approved
    revision, and a 3.0.x checkout entry of a folder that is gone. A ticket with a revision outlives its checkout
    (`wt.py done` removes it after the push): the PR gate and the PR review read its approvals. The 3.0.x keys
    "verdicts", "estimates" and "reports" stay as they are; nothing reads them."""
    with contextlib.nullcontext() if locked else decision_lock(root):     # re-entrant: a holder of the lock may call it
        data = load_drift(root)
        before = json.dumps(data)
        yield data
        if "tickets" in data:
            data["tickets"] = {t: e for t, e in data["tickets"].items()
                               if e.get("revisions") or Path(e["checkout"]).is_dir()}
        data = {k: v for k, v in data.items() if k in DRIFT_KEYS or Path(k).is_dir()}
        if json.dumps(data) != before:
            write_atomic(root / "drift.json", json.dumps(data))


def write_state(run_dir, state):
    """A run's state.json, written whole, so a reader (the --report scan) never sees a half-written one."""
    write_atomic(run_dir / "state.json", json.dumps(state))


def decision_lock(root):
    """The decision lock: <runs root>/drift.lock through the re-entrant file_lock. drift.json changes and the route
    records are written under it. Lock order: a checkout's run lock, then this lock, then a run's meta lock. The test pause "drift" comes
    right before the lock is taken."""
    test_pause("drift")
    return file_lock(Path(root) / "drift.lock")


def append_record(path, rec):
    """Append one JSON line, written whole and fsynced (and the directory, when the file is new); the caller holds the
    decision lock. A last line torn by a crash is ended first, so the new record never joins it and readers skip the
    torn one."""
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = (json.dumps(rec) + "\n").encode()
    created = not path.exists()
    fd = os.open(str(path), os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            data = b"\n" + data
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    finally:
        os.close(fd)
    if created:                 # the new file's directory entry survives a power loss too
        with contextlib.suppress(OSError):
            dfd = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)


# -- review ledger: per ticket (plan stem) or per PR, kept with the run records. A review is recorded whole under the
# -- ledger's lock (ledger_lock): its findings, its resolutions and its entry in the run's meta.json.

def ledger_key(meta):
    """pr_key for a PR review, else `<plan stem>-<ticket id>` (the first 8 characters; a run of 3.0.x has no ticket:
    the plan stem), else `noplan-<run_id>` (R10), else `noplan`."""
    meta = meta or {}
    if meta.get("kind") == "pr-review":
        return pr_key(meta.get("pr"), meta.get("slug"))
    plan = meta.get("plan") or ""
    if plan:
        return f"{Path(plan).stem}-{meta['ticket'][:8]}" if meta.get("ticket") else Path(plan).stem
    run_id = meta.get("run_id")
    return f"noplan-{run_id}" if run_id else "noplan"


def load_ledger(root, key):
    """Read root/ledger/<key>.json; a missing file is a fresh ledger. A corrupt or wrongly-typed file is fatal
    (exit 2, R6): never silently reset a ledger that may hold binding decisions. A PR ledger that 3.0.0 or 2.4 wrote
    under pr<N> is read for pr<N>@<repo> until that file exists, and the next save writes it under the new key."""
    path = Path(root) / "ledger" / f"{key}.json"
    old = re.fullmatch(r"(pr\d+)@.+", key)
    if old and not path.exists() and (Path(root) / "ledger" / f"{old.group(1)}.json").exists():
        path = Path(root) / "ledger" / f"{old.group(1)}.json"
    fresh = {"key": key, "next_finding": 1, "next_decision": 1, "findings": [], "decisions": []}
    if not path.exists():
        return fresh
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        die(f"ledger {path} unreadable: {exc}")
    if not isinstance(data, dict):
        die(f"ledger {path} unreadable: not a JSON object")
    missing = [k for k in ("findings", "decisions", "next_finding", "next_decision") if k not in data]
    if missing:                                # never guess counters: a reset would reuse F1/D1 ids
        die(f"ledger {path} unreadable: missing {', '.join(missing)}")
    data["key"] = key
    bad = (not isinstance(data["findings"], list) or not isinstance(data["decisions"], list)
           or isinstance(data["next_finding"], bool) or not isinstance(data["next_finding"], int)
           or isinstance(data["next_decision"], bool) or not isinstance(data["next_decision"], int)
           or any(not isinstance(e, dict) or not isinstance(e.get("id"), str)
                  for e in data["findings"] + data["decisions"]))
    if bad:
        die(f"ledger {path} unreadable: findings and decisions must be lists of objects with an id, and "
            f"next_finding/next_decision integers")
    return data


def save_ledger(root, ledger):
    """Write the ledger whole and on disk (R6)."""
    path = Path(root) / "ledger" / f"{ledger['key']}.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, json.dumps(ledger, indent=1), sync=True)
    except OSError as exc:                     # e.g. a regular file named `ledger`, or an unwritable runs root
        die(f"ledger {path} not written: {exc}", code=3)


def _ledger_entry(finding, reviewer, run_id, status, extra=None):
    entry = {"id": finding["id"], "severity": finding.get("severity"),
             "path": finding.get("path", ""),
             "line": finding.get("line"), "line_end": finding.get("line_end", finding.get("line")),
             "problem": finding.get("problem", ""), "fix": finding.get("fix", ""), "repro": finding.get("repro", {}),
             "reviewer": reviewer, "run": run_id,
             "at": datetime.now(timezone.utc).isoformat(timespec="microseconds"), "status": status}
    extra = dict(extra or {})
    review_files, pr_files = extra.pop("review_files", None), set(extra.pop("pr_files", None) or ())
    entry.update(extra)
    if review_files is not None:
        # A PR finding's scope: its file. A path outside the PR diff that is a diff file under git's a/ or b/ prefix
        # names that file; any other path outside the diff names no file, so the finding needs the whole diff
        # (`scope_all`): the diff of the head being reviewed, whatever files enter it later, and only a review of every
        # file resolves it. A clause FAIL has no path: the files of the review that recorded it.
        path = entry["path"]
        if f"/{run_id}/tree/" in path:          # a path inside the packet's copy of the head names the file there
            entry["path"] = path = path.split(f"/{run_id}/tree/", 1)[1]
        if path and path not in pr_files and path[:2] in ("a/", "b/") and path[2:] in pr_files:
            entry["path"] = path = path[2:]
        if path and pr_files and path not in pr_files:
            entry["scope"], entry["scope_all"] = [], True
        else:
            entry["scope"] = list(review_files) if not path else [path]
    return entry


def ledger_lock(root, key):
    """The ledger's lock (`<root>/ledger/<key>.lock`), held while a review is recorded: its findings, its resolutions
    and its entry in meta.json are read, changed and written under it, so reviews recorded at the same time keep every
    finding and every entry. Lock order: the ledger lock first, then a run's meta lock."""
    return file_lock(Path(root) / "ledger" / f"{key}.lock")


@contextlib.contextmanager
def meta_lock(meta_path, meta=None):
    """A run's meta.json lock. Inside it meta.json is read again (into `meta` in place when given, so the caller's copy
    is current) and every change is written there with write_meta: a review entry, the verdict and the mutation
    result of one run never overwrite each other. Take no ledger lock inside it."""
    meta_path = Path(meta_path)
    with file_lock(meta_path.with_name("meta.lock")):
        fresh = json.loads(meta_path.read_text())
        if meta is not None:
            meta.clear()
            meta.update(fresh)
            fresh = meta
        yield fresh


def write_meta(meta_path, meta):
    """meta.json, written whole, so a reader never sees a half-written file."""
    write_atomic(meta_path, json.dumps(meta, indent=1))


def ledger_add(ledger, findings, reviewer, run_id, extra=None):
    """Append findings to the ledger with fresh ids (F<n>); a NOTE is kept as status note, everything else is open
    until a resolution closes it. `extra` (the head and merge base of a PR review) is stored on each entry. Returns
    the findings with ids set."""
    out = []
    for f in findings or []:
        f = dict(f)
        f["id"] = f"F{ledger['next_finding']}"
        ledger["next_finding"] += 1
        ledger["findings"].append(_ledger_entry(f, reviewer, run_id, "note" if f.get("severity") == "NOTE" else "open",
                                                extra))
        out.append(f)
    return out


def ledger_text(ledger, only=None, carried=None):
    """The context every later reviewer sees, or "" for a ledger with no findings and no decisions. NOTE and closed
    entries are never listed. For a PR, `only` (a set of ids) is the findings open at the review's head that its files
    cover (pr_open_findings decides); `carried` (a set of ids) marks those whose head this history does not hold, which
    are shown with their head, merge base and reproduction."""
    findings = ledger.get("findings") or []
    decisions = ledger.get("decisions") or []
    if not findings and not decisions:
        return ""
    lines = [f"Review ledger {ledger.get('key')} (context: its Decisions and Assumptions are binding; each open finding "
             f"needs a resolution in your answer):"]
    assumptions = [d for d in decisions if d.get("kind") == "assumption"]
    specs = [d for d in decisions if d.get("kind") != "assumption"]
    if assumptions:
        lines.append("Assumptions (binding: a finding that contradicts one is a NOTE unless its reproduction shows "
                     "it false):")
        lines += [f"- {d.get('id')} {_flat(d.get('text', ''))}" for d in assumptions]
    if specs:
        lines.append("Decisions (binding spec):")
        lines += [f"- {d.get('id')} {_flat(d.get('text', ''))}" for d in specs]
    open_ = [f for f in findings if (f.get("id") in only if only is not None else f.get("status") == "open")]
    if open_:
        lines.append("Open:")
        for f in open_:
            where = "" if f.get("severity") == "CLAUSE" else f" {_flat(f.get('path'))}:L{f.get('line')}:"
            note = ""
            if carried and f.get("id") in carried:
                repro = f.get("repro") or {}
                note = (f" (carried from another history: found at head {str(f.get('head'))[:8]}, merge base "
                        f"{str(f.get('merge_base'))[:8]}; reproduction: input {_flat(repro.get('input'))}; expected "
                        f"{_flat(repro.get('expected'))}; actual {_flat(repro.get('actual'))})")
            lines.append(f"- {f['id']} [{f.get('severity')}]{where} {_flat(f.get('problem'))}{note}")
    return "\n".join(lines) + "\n"


def created_at(path):
    st = path.stat()
    return getattr(st, "st_birthtime", None) or st.st_mtime


def run_registering(p):
    """True while the run's state.json is the placeholder register_run wrote and start_state has not replaced yet."""
    return bool((records.read_json(p / "state.json") or {}).get("registering"))


def run_unfit(p, want):
    """Why the run folder `p` does not fit `want`, or "" when it fits: open (rules.run_open: a start state, no aborted
    marker and not both its report and its closing record), endable (open, not aborted and started: what --end may
    finish; a run with its report and no closing record is refused), reported (has its report and its meta.json, or
    is a PR review record, which has no report), shown (reported, or the report and aborted marker of a run refused
    before launch, which has no meta.json: what --show prints), started (has state), any. An explicit run id and
    "last" pass the same rules."""
    if want == "any":
        return ""
    if want in ("reported", "shown"):
        if (records.read_json(p / "meta.json") or {}).get("kind") == "pr-review":
            return ""
        if not (p / "report.md").exists():
            return f"{p.name} has no report yet (open session run? finish it with --end {p.name})"
        if not (p / "meta.json").exists() and not (p / "aborted").exists():
            return f"{p.name} has its report but no closing record (its close was cut): --abort {p.name} clears it"
        if not (p / "meta.json").exists() and want == "reported":
            return f"{p.name} was refused before launch and has no closing record; --show {p.name} prints its report"
        return ""
    if not (p / "state.json").exists():
        return f"{p.name} has no state.json; was it started with --begin?"
    if want == "endable" and (p / "aborted").exists():
        return f"{p.name} was aborted; an aborted run cannot be ended"
    if want == "endable" and run_registering(p):
        return f"{p.name} is still starting (its start state is not written yet); end it once it has started"
    if want == "endable" and (p / "report.md").exists() and not (p / "meta.json").exists():
        return (f"{p.name} has its report but no closing record (its close was cut): --abort {p.name} clears it, "
                "since --end would judge today's checkout, not the run")
    if want in ("open", "endable") and (p / "report.md").exists() and ((p / "meta.json").exists()
                                                                        or (p / "aborted").exists()):
        return f"{p.name} already has a report; use --show {p.name}"
    return ""


def latest_run(repo, want="any"):
    """Newest run dir of the checkout `repo` (by creation time) that fits `want` (run_unfit), or None."""
    def fits(p):
        """Run folders are shared by every worktree of the repository; "last" means last in THIS checkout."""
        return (p.is_dir() and phase_run_folder(p.name) and not run_unfit(p, want)
                and (records.read_json(p / "state.json") or {}).get("repo") == str(repo))

    runs = sorted(filter(fits, runs_root(repo, make=False).glob("*")), key=created_at)
    return runs[-1] if runs else None


def phase_attempts(root, repo, plan_rel, phase, ticket=None):
    """[(state, meta)] of this checkout's runs of the plan's phase that started after the phase's newest PASS verdict,
    oldest first: the attempts whose surviving changes the phase's next run starts on. A run that started before that
    verdict is the PASS's to account for, since the candidate it judged holds what the run left. A run without a
    meta.json (aborted, or still open) counts, since what it changed may still be in the checkout; a run refused or
    stopped before its executor started (run_executed), dry runs, lints and reviews are no attempts. With `ticket` (its
    id), the runs of the phase in every checkout of that ticket instead, its checkout and the wt.py forks that share
    its id, since the newest PASS among them: the attempt cap counts those."""
    runs = []
    for run, state in records.run_records(root, "state.json"):
        ours = (state.get("ticket") == ticket if ticket
                else state.get("repo") == str(repo) and state.get("plan") == plan_rel)
        if (phase_run_folder(run.name) and state.get("start_tree") and ours and str(state.get("phase")) == str(phase)
                and records.run_executed(run, state)):
            runs.append((state, records.read_json(run / "meta.json") or {}))
    runs.sort(key=lambda sm: sm[0].get("started") or 0)
    since = max((meta.get("verdict_at") or state.get("started") or 0 for state, meta in runs
                 if meta.get("verdict") == "PASS"), default=None)
    return [(state, meta) for state, meta in runs if since is None or (state.get("started") or 0) > since]


def phase_changes(root, repo, attempts, tree):
    """What the phase's earlier `attempts` (phase_attempts, oldest first) were seen to change, read against `tree`, the
    checkout as a new run starts. Each attempt leaves one record: its closing record (meta.json) or, for an attempt
    that --abort closed without one, the changes that --abort observed at recovery (abort.json), which compare the
    checkout then with the attempt's start, so a change that the owner or any other process made after the attempt
    stopped looks the same. For each file the newest record that names it (observed_change) decides, and the files go
    into three maps of {file: [run ids of the newest records that name it]}:
    changes: that record is a closing record, and `tree` holds the file as the last of those runs left it, so its
    content is the attempts' work; recovered: that record is the changes observed at recovery; unmatched: that record
    is a closing record, but `tree` does not hold the file as that run left it (the file changed afterwards, or git no
    longer stores the tree it left). Recovered and unmatched files show what changed, not who made their content.
    Still open: the attempts with neither record and no aborted marker, whose change nobody has observed yet.
    Unrecorded: the attempts aborted before --abort recorded the changes it observes. No run's declared Files: count:
    they say what a run may change, not what it changed, and a run refused before its executor started changed
    nothing. Raises TreeError when git fails."""
    newest, still_open, unrecorded = {}, [], []          # file: (closing?, run ids, the tree the newest of them left)
    for state, meta in attempts:
        run_id, run = state["run_id"], Path(root) / state["run_id"]
        record = meta or records.read_json(run / "abort.json")
        if not record:
            (unrecorded if (run / "aborted").exists() else still_open).append(run_id)
            continue
        closing, left = bool(meta), meta.get("end_tree") or meta.get("candidate")
        for path in observed_change(repo, record):
            was, ids, _left = newest.get(path, (closing, [], None))
            newest[path] = (closing, (ids if was == closing else []) + [run_id], left)
    held = files_as_left(repo, tree, {p: left for p, (closing, _ids, left) in newest.items() if closing})
    pick = lambda keep: {p: ids for p, (closing, ids, _left) in newest.items() if keep(closing, p in held)}
    return SimpleNamespace(changes=pick(lambda closing, as_left: closing and as_left),
                           recovered=pick(lambda closing, _as_left: not closing),
                           unmatched=pick(lambda closing, as_left: closing and not as_left),
                           still_open=still_open, unrecorded=unrecorded)


def find_run(repo, run_id, want="any"):
    """Resolve a run id; "last" = latest_run(repo, want). Exits when nothing fits. The ledger directory is
    not a run (C22)."""
    if run_id.casefold() == "ledger":     # LEDGER names the same folder on a case-insensitive filesystem
        die("ledger is not a run (it is the review ledger directory)")
    if run_id != "last":
        if not run_id or run_id in (".", "..") or "/" in run_id or os.sep in run_id:
            die(f"no such run: {run_id}")
        run_dir = runs_root(repo, make=False) / run_id
        if not os.path.isdir(run_dir):
            die(f"no such run: {run_id}")
        if why := run_unfit(run_dir, want):
            die(why)
        return run_dir
    run_dir = latest_run(repo, want)
    if run_dir is None:
        die(f"no {want if want != 'any' else ''} delegated run found in this checkout".replace("  ", " ").replace("endable", "open")
            .replace("shown", "reported")
            + (" (aborted runs are skipped)" if want == "endable" else ""))
    return run_dir
