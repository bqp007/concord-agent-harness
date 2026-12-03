"""Process checks and live run states: identity reads and signal probes, which confirm a process gone only by ESRCH in
the view's own PID namespace or by a changed identity, and the locks of every worktree."""
import errno
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .. import records
from .load import _json_object, _read_text, run_state, RunAtCutoff, RunFolder


PLATFORM_FIELDS = {"darwin": ("unique_id", "start_us"), "linux": ("boot_id", "pid_ns", "start_ticks")}
TEST_PROBES = "CONCORD_GOVERN_TEST_PROBES"     # test hook: a JSON file of probe results (Prober)


def _platform() -> str:
    return "darwin" if sys.platform == "darwin" else "linux" if sys.platform.startswith("linux") else sys.platform


def _errname(code: Optional[int]) -> str:
    return errno.errorcode.get(code, "errno %s" % code) if code else "unreadable"


def _pid(value) -> Optional[int]:
    """A recorded process ID: an int above 0 (never a bool), else None. kill(0) and kill(-1) mean groups, so a pid
    of 0 or below is never probed."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


@dataclass
class IdentityRead:
    """One read of a process's identity, with the keys and values concord.py's process_identity records."""
    fields: Optional[dict]        # {"pid", then this platform's fields}; None when nothing could be read
    error: str = ""               # "" when read; else "ESRCH", "EPERM", "ENOENT" or another errno name
    zombie: bool = False          # the process has exited and waits to be reaped (Linux: state Z or X)


_LIBPROC: list = []


def _libproc():
    """(proc_pidinfo, its two structures) from libproc through ctypes, loaded once; None when it cannot load. The
    structures are PROC_PIDUNIQIDENTIFIERINFO (flavor 17, 56 bytes) and PROC_PIDTBSDINFO (flavor 3, 136 bytes), as
    concord.py's process_identity declares them."""
    if not _LIBPROC:
        try:
            import ctypes

            class Uniq(ctypes.Structure):
                _fields_ = [("p_uuid", ctypes.c_uint8 * 16), ("p_uniqueid", ctypes.c_uint64),
                            ("p_puniqueid", ctypes.c_uint64), ("p_idversion", ctypes.c_int32),
                            ("p_orig_ppidversion", ctypes.c_int32), ("p_reserve2", ctypes.c_uint64),
                            ("p_reserve3", ctypes.c_uint64)]

            class Bsd(ctypes.Structure):
                _fields_ = ([(name, ctypes.c_uint32) for name in (
                    "pbi_flags", "pbi_status", "pbi_xstatus", "pbi_pid", "pbi_ppid", "pbi_uid", "pbi_gid", "pbi_ruid",
                    "pbi_rgid", "pbi_svuid", "pbi_svgid", "rfu_1")]
                    + [("pbi_comm", ctypes.c_char * 16), ("pbi_name", ctypes.c_char * 32)]
                    + [(name, ctypes.c_uint32) for name in ("pbi_nfiles", "pbi_pgid", "pbi_pjobc", "e_tdev",
                                                            "e_tpgid")]
                    + [("pbi_nice", ctypes.c_int32), ("pbi_start_tvsec", ctypes.c_uint64),
                       ("pbi_start_tvusec", ctypes.c_uint64)])

            lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
            lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
            lib.proc_pidinfo.restype = ctypes.c_int
            _LIBPROC.append((ctypes, lib.proc_pidinfo, Uniq, Bsd))
        except Exception:
            _LIBPROC.append(None)
    return _LIBPROC[0]


def _read_identity_darwin(pid: int) -> IdentityRead:
    loaded = _libproc()
    if loaded is None:
        return IdentityRead(None, "ENOSYS")
    ctypes, pidinfo, Uniq, Bsd = loaded
    fields = {"pid": pid, "unique_id": None, "start_us": None}
    errors = []
    info = Uniq()
    ctypes.set_errno(0)
    if pidinfo(pid, 17, 0, ctypes.byref(info), ctypes.sizeof(info)) >= ctypes.sizeof(info):
        fields["unique_id"] = int(info.p_uniqueid)
    else:
        errors.append(_errname(ctypes.get_errno()))
    bsd = Bsd()
    zombie = False
    ctypes.set_errno(0)
    if pidinfo(pid, 3, 0, ctypes.byref(bsd), ctypes.sizeof(bsd)) >= ctypes.sizeof(bsd) and bsd.pbi_pid == pid:
        fields["start_us"] = int(bsd.pbi_start_tvsec) * 1000000 + int(bsd.pbi_start_tvusec)
        zombie = bsd.pbi_status == 5        # SZOMB; macOS 27 refuses both flavors for a zombie (ESRCH) anyway
    else:
        errors.append(_errname(ctypes.get_errno()))
    if fields["unique_id"] is None and fields["start_us"] is None:
        return IdentityRead(None, errors[0])
    return IdentityRead(fields, "", zombie)


def _read_identity_linux(pid: int) -> IdentityRead:
    fields = {"pid": pid, "boot_id": None, "pid_ns": None, "start_ticks": None}
    try:
        with open("/proc/%d/stat" % pid, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError as exc:
        return IdentityRead(None, _errname(exc.errno))
    try:
        rest = text[text.rindex(")") + 1:].split()      # comm (field 2) may hold spaces and parentheses
        state, fields["start_ticks"] = rest[0], int(rest[19])   # fields 3 and 22
    except (ValueError, IndexError):
        return IdentityRead(None, "unreadable")
    try:
        with open("/proc/sys/kernel/random/boot_id", encoding="utf-8") as fh:
            fields["boot_id"] = fh.read().strip() or None
    except OSError:
        pass
    try:
        fields["pid_ns"] = os.readlink("/proc/%d/ns/pid" % pid)
    except OSError:
        pass
    return IdentityRead(fields, "", zombie=state in ("Z", "X"))


def read_identity(pid: int) -> IdentityRead:
    """The identity of process `pid` as it is now, read the way concord.py's process_identity records it (macOS:
    proc_pidinfo, never sysctl; Linux: /proc), with the error that stopped the read. Never raises."""
    if _pid(pid) is None:
        return IdentityRead(None, "EINVAL")
    try:
        if _platform() == "darwin":
            return _read_identity_darwin(pid)
        if _platform() == "linux":
            return _read_identity_linux(pid)
    except Exception as exc:          # ctypes or /proc failing in a way not foreseen: unreadable, never fatal
        return IdentityRead(None, "unreadable (%s)" % exc.__class__.__name__)
    return IdentityRead(None, "unsupported")


def signal_probe(pid: int, group: bool = False) -> str:
    """kill(pid, 0), or killpg with `group`: "ok", "ESRCH" (no such process or group), "EPERM", or another errno
    name. Signal 0 sends nothing; a pid of 0 or below is refused ("EINVAL") before any call."""
    if _pid(pid) is None:
        return "EINVAL"
    try:
        (os.killpg if group else os.kill)(pid, 0)
    except ProcessLookupError:
        return "ESRCH"
    except PermissionError:
        return "EPERM"
    except OSError as exc:
        return _errname(exc.errno)
    except (OverflowError, ValueError):
        return "EINVAL"
    return "ok"


def monitor_namespace() -> Optional[str]:
    """This process's PID namespace (Linux: /proc/self/ns/pid), None where none can be read."""
    try:
        return os.readlink("/proc/self/ns/pid")
    except OSError:
        return None


@dataclass(frozen=True)
class Verdict:
    state: str                # "alive", "gone" or "unverified"; for a process group "exists", "gone" or "unverified"
    cause: str = ""           # plain text: why, for the page


SANDBOX_HINT = "a sandbox may hide other processes; started outside it, the view can verify them"


def classify(recorded: Optional[dict], ident: IdentityRead, signal: str, monitor_ns: Optional[str]) -> Verdict:
    """Whether the recorded process lives (§4.2). Gone is confirmed only by a probe that answers no such process in
    the monitor's own PID namespace, or by the process with that pid showing a different identity; alive only by a
    successful identity read whose every field of this platform matches the record (it decides even when the signal
    probe gets a permission error), and never for a zombie. Everything else is unverified, with its cause: a
    permission error, a missing /proc entry, a pid recorded in another namespace, no identity recorded (3.3.0), a
    field that cannot be compared."""
    rec = recorded if isinstance(recorded, dict) else None
    keys = PLATFORM_FIELDS.get(_platform(), ())
    ns = rec.get("pid_ns") if rec is not None else None
    if ns is not None and ns != monitor_ns:
        return Verdict("unverified", "recorded in PID namespace %s, and this monitor runs in %s, where that process "
                       "ID means another process or none" % (ns, monitor_ns or "a namespace it cannot read"))
    if signal == "ESRCH":
        return Verdict("gone", "no such process")
    if rec is None or all(rec.get(k) is None for k in keys):
        why = ("no identity is recorded for it (Concord 3.3.0 records none)" if rec is None or
               not any(k in rec for k in keys) else "its identity could not be read when it was recorded")
        if signal == "EPERM":
            return Verdict("unverified", "permission error probing it (%s), and %s" % (SANDBOX_HINT, why))
        return Verdict("unverified", "its process ID still answers, but %s" % why)
    if ident.fields is not None:
        now = ident.fields
        differs = [k for k in keys if rec.get(k) is not None and now.get(k) is not None and rec.get(k) != now.get(k)]
        if differs:
            return Verdict("gone", "its process ID now belongs to another process (%s differs)" % ", ".join(differs))
        if ident.zombie:
            return Verdict("unverified", "it has exited and waits to be reaped (a zombie)")
        missing = [k for k in keys if rec.get(k) is None or now.get(k) is None]
        if missing:
            return Verdict("unverified", "its identity can only partly be compared (%s not readable)"
                           % ", ".join(missing))
        return Verdict("alive", "its recorded identity matches a live process" +
                       ("" if signal == "ok" else " (the signal probe got %s; the identity decides)" % signal))
    err = ident.error or "unreadable"
    if "EPERM" in (err, signal):
        return Verdict("unverified", "permission error reading it (%s)" % SANDBOX_HINT)
    if err in ("ESRCH", "ENOENT"):
        return Verdict("unverified", "its process ID still answers, but its identity cannot be read (%s): it has "
                       "exited and waits to be reaped, or it is hidden" % err)
    return Verdict("unverified", "its identity cannot be read (%s)" % err)


def classify_group(signal: str) -> Verdict:
    """A process group has no identity: only no such group confirms it gone."""
    if signal == "ESRCH":
        return Verdict("gone", "no such process group")
    if signal == "ok":
        return Verdict("exists", "a process group with that ID still answers")
    if signal == "EPERM":
        return Verdict("unverified", "permission error probing the process group (%s)" % SANDBOX_HINT)
    return Verdict("unverified", "the process group cannot be probed (%s)" % signal)


@dataclass
class Target:
    key: str                         # "<run id>/dispatcher", "<run id>/executor" or "<run id>/group"
    pid: int
    group: bool = False
    recorded: Optional[dict] = None  # the recorded identity; None when none is recorded (3.3.0, a holder's child)


ROLE_NAMES = {"dispatcher": "dispatcher", "executor": "executor", "group": "harness group"}


def read_launch(run: RunFolder) -> Optional[dict]:
    """The run's launch record (launch.json, step B) when it reads as an object naming this run, else None."""
    path = run.files.get("launch.json")
    data = _json_object(path)[0] if path else None
    return data if isinstance(data, dict) and data.get("run_id") in (None, run.run_id) else None


def run_roles(run: RunFolder, holder: Optional[dict], launch: Optional[dict]) -> Dict[str, Target]:
    """The processes that decide the run's state, by role. The dispatcher: the holder's pid (or, with no holder, the
    start state's dispatcher_identity pid), with that identity when it names the same pid. The executor: the launch
    record's pid and identity, else the holder's child without identity (3.3.0 records the harness's process group
    leader there). The harness group: the launch record's harness_group, else the holder's child. A manual holder
    (--begin) has none."""
    if holder is not None and holder.get("manual"):
        return {}
    rid = run.run_id
    state = run.state if isinstance(run.state, dict) else {}
    did = state.get("dispatcher_identity") if isinstance(state.get("dispatcher_identity"), dict) else None
    roles = {}
    d_pid = _pid(holder.get("pid")) if holder is not None else _pid(did.get("pid")) if did is not None else None
    if d_pid is not None:
        rec = did if did is not None and _pid(did.get("pid")) == d_pid else None
        roles["dispatcher"] = Target(rid + "/dispatcher", d_pid, False, rec)
    child = _pid(holder.get("child")) if holder is not None else None
    e_pid = _pid(launch.get("executor_pid")) if launch is not None else None
    if e_pid is not None:
        rec = launch.get("executor_identity") if isinstance(launch.get("executor_identity"), dict) else None
        roles["executor"] = Target(rid + "/executor", e_pid, False, rec)
    elif child is not None:
        roles["executor"] = Target(rid + "/executor", child, False, None)
    group = _pid(launch.get("harness_group")) if launch is not None else None
    group = group if group is not None else child
    if group is not None:
        roles["group"] = Target(rid + "/group", group, True, None)
    return roles


class Prober:
    """Runs one round of probes over the targets it is given. A process or group confirmed gone stays gone for its
    target key and pid, since a recorded identity never comes back. Test hook: the file named by
    CONCORD_GOVERN_TEST_PROBES, read again at each round, replaces the result of each probe it names:
    {"pids": {"<pid>": {"signal": "ok"|"ESRCH"|"EPERM", "identity": {fields}|"ESRCH"|"EPERM"|"ENOENT",
    "zombie": false}}, "groups": {"<pgid>": "ok"|"ESRCH"|"EPERM"}}; a pid or group it does not name is probed for real."""

    def __init__(self, inject: Optional[str] = None):
        self.inject = inject
        self.monitor_ns = monitor_namespace()
        self.gone: Dict[str, Verdict] = {}
        self.fake: dict = {}

    def _signal(self, pid: int, group: bool) -> str:
        table = self.fake.get("groups" if group else "pids")
        entry = table.get(str(pid)) if isinstance(table, dict) else None
        if group and isinstance(entry, str):
            return entry
        if not group and isinstance(entry, dict) and isinstance(entry.get("signal"), str):
            return entry["signal"]
        return signal_probe(pid, group)

    def _identity(self, pid: int) -> IdentityRead:
        table = self.fake.get("pids")
        entry = table.get(str(pid)) if isinstance(table, dict) else None
        if isinstance(entry, dict) and "identity" in entry:
            ident, zombie = entry["identity"], bool(entry.get("zombie"))
            if isinstance(ident, dict):
                return IdentityRead(dict(ident), "", zombie)
            return IdentityRead(None, str(ident), zombie)
        return read_identity(pid)

    def round(self, targets: List[Target]) -> Dict[str, Verdict]:
        """{target key: Verdict} for every target."""
        self.fake = {}
        if self.inject:
            data, ok = _json_object(self.inject)
            self.fake = data if ok else {}
        out = {}
        for t in targets:
            sticky = "%s:%d" % (t.key, t.pid)
            if sticky in self.gone:
                out[t.key] = self.gone[sticky]
                continue
            if t.group:
                verdict = classify_group(self._signal(t.pid, True))
            else:
                sig = self._signal(t.pid, False)
                ident = self._identity(t.pid) if sig != "ESRCH" and t.recorded is not None else IdentityRead(None)
                verdict = classify(t.recorded, ident, sig, self.monitor_ns)
            if verdict.state == "gone":
                self.gone[sticky] = verdict
            out[t.key] = verdict
        return out


@dataclass
class LockFile:
    path: str                 # <git dir>/concord.lock of one checkout
    checkout: str             # that checkout's folder ("" when unknown)
    holders: List[dict] = field(default_factory=list)
    ok: bool = True           # False: the file exists but could not be read as a lock (a write in progress, damage)


def _read_lock(path: str, checkout: str) -> LockFile:
    """The lock at `path` through records.lock_holders. A file that does not parse (3.3.0 rewrites it in place) is
    read again up to three times, 50 ms apart, then reported with ok False; a missing file is a lock with no holder."""
    for attempt in range(4):
        try:
            return LockFile(path, checkout, records.lock_holders(path))
        except records.RecordError:
            if attempt < 3:
                time.sleep(0.05)
    return LockFile(path, checkout, [], False)


def read_locks(common: str) -> List[LockFile]:
    """The lock of every checkout of the repository whose git common dir is `common`: <common>/concord.lock for the
    main checkout, and <common>/worktrees/<name>/concord.lock for each linked worktree (its folder from the gitdir
    file beside it). Read without Concord's mutex, so the view never takes a lock: a file that does not parse
    (3.3.0 rewrites it in place) is read again up to three times, 50 ms apart, then reported with ok False. A missing
    file is a lock with no holder."""
    main_checkout = os.path.dirname(common.rstrip(os.sep)) if os.path.basename(common.rstrip(os.sep)) == ".git" else ""
    entries = [(os.path.join(common, "concord.lock"), main_checkout)]
    folder = os.path.join(common, "worktrees")
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        names = []
    for name in names:
        gd = os.path.join(folder, name)
        if os.path.isdir(gd):
            text = (_read_text(os.path.join(gd, "gitdir")) or "").strip()
            entries.append((os.path.join(gd, "concord.lock"), os.path.dirname(text) if text else ""))
    return [_read_lock(path, checkout) for path, checkout in entries]


def find_holder(locks: List[LockFile], run: RunFolder) -> Tuple[Optional[dict], bool]:
    """(the run's holder in any readable lock, lock_ok). Without a holder, lock_ok is False when the lock that could
    hold it cannot be read: its checkout's lock (the start state's repo, by realpath), or, for a run whose checkout is
    unknown, any lock."""
    for lock in locks:
        for h in lock.holders:
            if h.get("run") == run.run_id:
                return h, True
    if all(lock.ok for lock in locks):
        return None, True
    state = run.state if isinstance(run.state, dict) else {}
    repo = state.get("repo") if isinstance(state.get("repo"), str) else ""
    if not repo:
        return None, False
    real = os.path.realpath(repo)
    mine = [lock for lock in locks if lock.checkout and os.path.realpath(lock.checkout) == real]
    return None, all(lock.ok for lock in mine)


@dataclass
class LiveState:
    slug: str
    label: str
    detail: str
    provisional: bool = False     # rule 5 within its grace period: shown, but no one is notified
    silent: str = ""              # the silent failure it is (§4.3), else "": holder-gone, ended-not-recorded,
                                  # close-incomplete, abort-executor-running


def _causes(roles: Dict[str, Target], verdicts: Dict[str, Verdict], skip=("gone",)) -> List[str]:
    out = []
    for name, t in roles.items():
        v = verdicts.get(t.key)
        if v is None:
            out.append("%s %d: not probed yet" % (ROLE_NAMES[name], t.pid))
        elif v.state not in skip:
            out.append("%s %d: %s" % (ROLE_NAMES[name], t.pid, v.cause))
    return out


def holder_state(holder: dict, roles: Dict[str, Target], verdicts: Dict[str, Verdict]) -> LiveState:
    """Rule 4: the run's entry in its checkout's lock, read through the probes of its processes."""
    if holder.get("manual"):
        return LiveState("opened-unverified", "opened, worker unverified",
                         "a manual run (--begin) holds the lock; no worker process is recorded")
    v = {name: verdicts.get(t.key) for name, t in roles.items()}
    d, e, g = v.get("dispatcher"), v.get("executor"), v.get("group")
    if e is not None and e.state == "alive":
        return LiveState("executor-running", "executor running", "the executor (pid %d): %s"
                         % (roles["executor"].pid, e.cause))
    if d is not None and d.state == "alive":
        others = _causes({k: t for k, t in roles.items() if k != "dispatcher"}, verdicts)
        return LiveState("dispatcher-active", "dispatcher active",
                         "only the dispatcher (pid %d) matches a live process; it keeps grading after the executor "
                         "exits" % roles["dispatcher"].pid + ("; " + "; ".join(others) if others else ""))
    d_gone = d is not None and d.state == "gone"
    if d_gone and (e is None or e.state == "gone") and (g is None or g.state == "gone"):
        named = " and ".join("%s %d" % (ROLE_NAMES[k], roles[k].pid) for k in ("dispatcher", "group") if k in roles)
        return LiveState("holder-gone", "dispatcher and harness group gone, no close recorded",
                         "%s confirmed gone; the lock still holds the run and no closing record exists. Shell commands "
                         "the worker started in process groups of their own are not tracked." % named,
                         silent="holder-gone")
    causes = _causes(roles, verdicts)
    if g is not None and g.state == "exists" and (e is None or e.state == "gone"):
        causes.insert(0, "only a process group whose leader has exited remains")
    if not roles:
        causes.append("the holder records no process")
    return LiveState("holder-unverified", "holder present, worker unverified", "; ".join(causes))


def live_state(f: RunAtCutoff, run: RunFolder, holder: Optional[dict], lock_ok: bool, launch: Optional[dict],
               verdicts: Dict[str, Verdict], first_seen: Optional[float], now: float, grace: float) -> LiveState:
    """The run's state now (§4.1): A1's rules 1 to 3 at the horizon, then what the lock and the probes add.
    1. Refusal: not launched. 2. Abort: abort recorded, with executor still running (the executor's identity matches
    a live process), dispatcher and harness group gone (both confirmed gone), or end unverified. 3. Close: a complete
    pair is closed whatever the lock holds; an incomplete pair is closing while a holder is present and not
    confirmed gone (or its lock cannot be read), close incomplete once it has gone. 4. Holder: holder_state. 5.
    Nothing: ended, outcome not recorded, provisional until it has been seen for `grace` seconds (at least one probe
    interval; --abort removes the holder before it writes the marker). A lock that cannot be read leaves a run with
    no close and no marker unknown."""
    slug, label, detail = run_state(f)
    if slug in ("not-launched", "absent", "unknown") or slug.startswith("closed"):
        return LiveState(slug, label, detail)
    roles = run_roles(run, holder, launch)
    if slug == "abort-recorded":
        e = verdicts.get(roles["executor"].key) if "executor" in roles else None
        d = verdicts.get(roles["dispatcher"].key) if "dispatcher" in roles else None
        g = verdicts.get(roles["group"].key) if "group" in roles else None
        if e is not None and e.state == "alive":
            return LiveState("abort-recorded-executor-running", "abort recorded, executor still running",
                             "the executor (pid %d): %s; %s" % (roles["executor"].pid, e.cause, detail),
                             silent="abort-executor-running")
        if d is not None and d.state == "gone" and g is not None and g.state == "gone":
            return LiveState("abort-recorded-gone", "abort recorded, dispatcher and harness group gone",
                             "dispatcher %d and harness group %d confirmed gone; %s"
                             % (roles["dispatcher"].pid, roles["group"].pid, detail))
        why = _causes(roles, verdicts, skip=())
        if "group" not in roles:
            why.insert(0, "no harness group is recorded beside the marker (Concord 3.3.0 kept it only in the lock "
                          "entry, which --abort removes)")
        return LiveState("abort-recorded-end-unverified", "abort recorded, end unverified",
                         "; ".join(why + [detail]))
    if slug == "close-incomplete":
        legacy = f.not_run and f.report is True and f.aborted is False      # A1 open question 1: no item
        if holder is None and not lock_ok:
            return LiveState("closing", "closing", "the lock of its checkout cannot be read; read again. " + detail)
        if holder is not None and holder_state(holder, roles, verdicts).slug != "holder-gone":
            return LiveState("closing", "closing", "the holder is still present; read again. " + detail)
        return LiveState("close-incomplete", "close incomplete",
                         ("the holder has gone and the pair is still incomplete: " if not legacy else "") + detail,
                         silent="" if legacy else "close-incomplete")
    if slug != "open":
        return LiveState(slug, label, detail)
    if holder is not None:
        return holder_state(holder, roles, verdicts)
    if not lock_ok:
        return LiveState("unknown", "unknown: the lock cannot be read",
                         "the lock of its checkout cannot be read as a lock, so whether it holds the run is unknown")
    provisional = first_seen is None or now - first_seen < grace
    return LiveState("ended-not-recorded", "ended, outcome not recorded",
                     "no closing record, no abort marker and no holder" +
                     ("; provisional: --abort removes the holder before it writes the marker" if provisional else ""),
                     provisional=provisional, silent="" if provisional else "ended-not-recorded")


@dataclass
class SilentItem:
    """One silent failure (§4.3) that the monitor tracks while its condition holds."""
    item_id: str              # "silent-<kind>-<run id>"
    kind: str                 # LiveState.silent: holder-gone, ended-not-recorded, close-incomplete, abort-executor-running
    run_id: str
    task_id: str
    phase: Optional[str]      # the run's phase (its RunView's phase), None when not recorded
    first_observed: float     # wall time it was first observed, kept across restarts through the observation log
    since: float              # wall time the current stretch of observation started
    present_at_start: bool    # it was already there at the monitor's first cycle
    open: bool = True         # False once resolved
    resolved_by: str = ""     # the later PASS run of the same task and phase that resolved it (open question Q2)
