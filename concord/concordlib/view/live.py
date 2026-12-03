"""The live view: the record cache, the observation log, the monitor (a cycle every poll interval that reads the locks,
probes, reads the records and tracks the silent failures), the live pages, progress and usage, the evidence registry and
serve."""
import copy
import json
import os
import re
import signal
import stat
import sys
import threading
import time
import traceback
from dataclasses import replace
from typing import Dict, List, Optional, Tuple

from .load import (NOT_A_RUN, PR_FOLDER, STATE_TONE, _json_object, _md_files, find_records, fmt_time, num, place_run,
                   read_decisions, read_run, Records, run_state, RunAtCutoff, RunFolder, sha16)
from .process import (TEST_PROBES, find_holder, live_state, LiveState, LockFile, Prober, read_launch, read_locks,
                      run_roles, SilentItem, Target)
from .model import add_progress, Fact, Item, later_pass, project, Projection, Published, TaskView
from .html import (DECIDE_CSS, DECIDE_JS, FLOW_CSS, GOVERN_CSS, LIVE, LIVE_CSS, LIVE_JS, LIVE_TONE, _folder_source,
                   LiveContext)
from .flow import WHY_ROUTE, AssignmentView, flow_model, flow_page, TicketRef
from .pages import _inbox_page, _session_page, _task_page
from .server import GovernServer, json_response, Response, text_response
from .export import _guarded_by
from .decide import (COMMIT_FIELDS, DECIDE_ROUTE, DECISION_FIELDS, WRITE_ROUTE, assignment_views, backend,
                     commit_answer, decide_page, decision_page, impact, preview_section, resolve_ticket)


def observation_log_path() -> str:
    """${XDG_STATE_HOME:-~/.local/state}/concord/observations.jsonl; an XDG_STATE_HOME that is not absolute is
    ignored, as the XDG base directory specification says."""
    base = os.environ.get("XDG_STATE_HOME") or ""
    if not os.path.isabs(base):
        base = os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "concord", "observations.jsonl")


def serve(args) -> int:
    """`serve`: exit 2 for what cannot be served (an interval out of range, a --repo outside git, an observation log
    inside the records or the Git metadata, a port it cannot listen on), else serve until SIGTERM or SIGINT. The first
    cycle ends before the pairing URL is printed, so the first page is complete."""
    def fail(message: str) -> int:
        print("govern.py: " + message, file=sys.stderr)
        return 2

    if not (0 < args.poll <= 3600 and 0 < args.probe <= 3600):     # also refuses nan and inf (a wait cannot take inf)
        return fail("--poll and --probe must be above 0 and at most 3600 seconds")
    try:
        root, common = find_records(args.repo if args.repo is not None else ".")
    except ValueError as err:
        return fail(str(err))
    log = observation_log_path()
    hit = _guarded_by(log, [root, common])
    if hit is not None:
        return fail("the observation log %s would lie inside the records or the Git metadata (%s); set XDG_STATE_HOME "
                    "elsewhere" % (log, hit))
    inject = os.environ.get(TEST_PROBES) or None
    if inject is not None:
        print("govern.py: %s is set: probe results named in %s replace real probes (a test hook)"
              % (TEST_PROBES, inject), file=sys.stderr)
    monitor = Monitor(root, common, args.poll, args.probe, ObservationLog(log, os.path.realpath(root)), inject)
    app = LiveApp(monitor)
    try:
        server = GovernServer(args.port, app)
    except (OSError, OverflowError) as err:
        return fail("cannot listen on 127.0.0.1:%s: %s" % (args.port, getattr(err, "strerror", None) or err))
    print("govern.py: serving %s at http://127.0.0.1:%d/" % (root, server.port), flush=True)
    print("govern.py: observation log: %s" % log, flush=True)

    def stop(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        monitor.cycle()
        monitor.start()
        print("govern.py: pairing URL (works once): %s" % server.pairing_url(), flush=True)
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        monitor.stop()
        server.server_close()
    return 0


def _file_stamp(path: str) -> Optional[tuple]:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


class RecordCache:
    """Live records read again cheaply at each poll: load() returns what load_records(root, False, git_dir) returns for
    the same disk, but keeps a folder's RunFolder from its last read while its records cannot have changed. Its stamp
    says so: an atomic write (Concord 3.4) changes the folder's mtime; Concord 3.3.0 rewrites meta.json in place at a
    verdict, which only the meta.json part shows. The monitor names the runs that are still live as `fresh`, because
    their output.log grows in place. `generation` grows by one at each load that gives other records than the last."""

    def __init__(self, root: str, git_dir: Optional[str] = None):
        self.root = os.path.abspath(root)
        self.git_dir = git_dir
        self.generation = 0
        self._folders: Dict[str, tuple] = {}   # {folder name: (stamp, RunFolder)} as of the last load
        self._drift: Optional[tuple] = None    # (stamp, parsed object or None, readable) of drift.json
        self._last: Optional[Records] = None   # the Records of the last load

    def load(self, fresh=()) -> Records:
        fresh = set(fresh)
        rec = Records(root=self.root, snapshot=False, git_dir=self.git_dir)
        if not os.path.isdir(self.root):
            self._folders, self._drift = {}, None
        else:
            self._read_drift(rec)
            self._read_folders(rec, fresh)
            for name, path in _md_files(os.path.join(self.root, "plan-reads")).items():
                rec.plan_reads[name[:-3]] = path
            rec.reports = _md_files(os.path.join(self.root, "reports"))
        prev = self._last
        if prev is None or prev.runs != rec.runs or prev.pr_folders != rec.pr_folders \
                or prev.drift != rec.drift or prev.drift_path != rec.drift_path \
                or prev.plan_reads != rec.plan_reads or prev.reports != rec.reports \
                or prev.problems != rec.problems:
            self.generation += 1
        self._last = rec
        return rec

    def _read_drift(self, rec: Records) -> None:
        drift_path = os.path.join(self.root, "drift.json")
        if not os.path.isfile(drift_path):
            self._drift = None
            return
        rec.drift_path = drift_path
        stamp = _file_stamp(drift_path)
        if stamp is None or self._drift is None or self._drift[0] != stamp:
            data, ok = _json_object(drift_path)
            self._drift = (stamp, data, ok)
        _, data, ok = self._drift
        if ok:
            rec.drift = data
        else:
            rec.problems.append("drift.json: not a JSON object")

    def _read_folders(self, rec: Records, fresh: set) -> None:
        cache = {}
        try:
            names = sorted(os.listdir(self.root))
        except OSError:
            names = []
        for name in names:
            full = os.path.join(self.root, name)
            if name.startswith(".") or name in NOT_A_RUN or not os.path.isdir(full):
                continue
            pr = PR_FOLDER.match(name) is not None
            if not pr and not os.path.isfile(os.path.join(full, "state.json")):
                continue
            try:
                st = os.stat(full)
            except OSError:
                continue
            stamp = ((st.st_mtime_ns, st.st_ino), _file_stamp(os.path.join(full, "meta.json")))
            old = self._folders.get(name)
            if old is None or old[0] != stamp or name in fresh:
                run = read_run(full)
            else:
                run = old[1]
            cache[name] = (stamp, run)
            (rec.pr_folders if pr else rec.runs).append(run)
        self._folders = cache


SETTLED = ("not-launched", "close-incomplete", "abort-recorded-gone", "abort-recorded-end-unverified")
PROBED = ("open", "abort-recorded", "close-incomplete")   # the slugs whose live state needs the lock and the probes


def settled(slug: str) -> bool:
    """True for a live state whose records change only through a new file or a meta.json write, which RecordCache's
    stamps show. Every other run is read again at each poll."""
    return slug in SETTLED or slug.startswith("closed")


def target_sig(t: Target) -> tuple:
    """What makes a probe target new: a run whose launch record now names its executor and its identity gives another
    one."""
    return (t.key, t.pid, t.group, None if t.recorded is None else json.dumps(t.recorded, sort_keys=True))


class ObservationLog:
    """The live view's only file (observation_log_path()): one JSON object per line, appended. "event" is "first" (the
    failure is observed for the first time; "present_at_start" tells whether it was there at the monitor's first cycle),
    "stretch" (a new stretch of observation starts, after a restart or a gap between probes) or "cleared" (the item
    stopped being open). "records" is the records root, resolved."""

    def __init__(self, path: str, records: str):
        """`records` is resolved by the caller: a --repo through a symbolic link, or a linked worktree, whose git common
        dir git prints resolved, reach the same records by another path, and a restart must find their lines. Lines of
        other records stay in the file and are ignored."""
        self.path = path
        self.records = records
        self._warned = False

    def restore(self) -> Dict[str, float]:
        """{item id: first_observed} for each item of these records whose last line does not clear it. A line that does
        not parse or lacks a field is skipped."""
        try:
            with open(self.path, encoding="utf-8", errors="replace") as fh:
                lines = fh.read().splitlines()
        except OSError:
            return {}
        last: Dict[str, Tuple[str, float]] = {}
        for line in lines:
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict) or obj.get("records") != self.records:
                continue
            item, event, first = obj.get("item"), obj.get("event"), num(obj.get("first_observed"))
            if not isinstance(item, str) or event not in ("first", "stretch", "cleared") or first is None:
                continue
            last[item] = (event, first)
        return {item: first for item, (event, first) in last.items() if event != "cleared"}

    def write(self, event: str, item: SilentItem, at: float, reason: str = "") -> None:
        """Append one line (see the class). A log that cannot be written never stops the view: it warns once."""
        line = {"v": 1, "event": event, "records": self.records, "item": item.item_id, "kind": item.kind,
                "run": item.run_id, "task": item.task_id, "first_observed": item.first_observed,
                "since": item.since, "at": at,
                "present_at_start": item.present_at_start if event == "first" else None, "reason": reason}
        text = json.dumps(line, sort_keys=True) + "\n"
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(text)
        except OSError as err:
            if not self._warned:
                self._warned = True
                print("govern.py: warning: cannot write the observation log %s: %s; going on without it"
                      % (self.path, getattr(err, "strerror", None) or err), file=sys.stderr)


class Monitor:
    """Keeps the live view current: serve() runs cycle() once before it prints the pairing URL, then start() runs it
    every `poll` seconds on a daemon thread."""

    def __init__(self, root: str, common: str, poll: float, probe: float, log: ObservationLog,
                 inject: Optional[str] = None):
        self.root = root
        self.common = common
        self.poll = poll
        self.probe = probe
        self.log = log
        self.cache = RecordCache(root, common)
        self.prober = Prober(inject)
        self.cids: Dict[str, Optional[str]] = {}
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self.cycles = 0                            # cycles begun
        self.first_at: Optional[float] = None      # wall time of the first cycle
        self.restored: Dict[str, float] = {}       # {item id: first_observed} from the log, until an item takes it
        self.probed: Optional[float] = None        # wall time of the last scheduled probe round
        self.verdicts: dict = {}                   # {target key: Verdict} of the last round and the new targets since
        self.seen: set = set()                     # target signatures probed in that round or since
        self.records: Optional[Records] = None     # the records of the last cycle
        self.live: Dict[str, LiveState] = {}       # {run id: live state} of the last cycle
        self.nothing_since: Dict[str, float] = {}  # {run id: wall time the run was first seen as rule 5}
        self.proj: Optional[Projection] = None
        self.proj_gen: Optional[int] = None        # the cache generation the projection was made from
        self.tracked: Dict[str, SilentItem] = {}   # {item id: the silent item, open or resolved}
        self.signature: Optional[tuple] = None     # the last cycle's version signature (step 8)
        self.version = 0
        self.published: Optional[Published] = None

    def targets(self, records: Records, locks: List[LockFile], now: float) -> List[Target]:
        """The processes to probe: those that the runs in a PROBED state have on record, in run order, then role
        order."""
        out: List[Target] = []
        for run in records.runs:
            if run_state(place_run(run, now, now))[0] not in PROBED:
                continue
            holder, _ = find_holder(locks, run)
            out.extend(run_roles(run, holder, read_launch(run)).values())
        return out

    def cycle(self) -> Published:
        """One look at the records. The order is fixed, so that a run that closes normally never shows a false end: a
        3.4 close writes meta.json and report.md before it releases the lock, and the dispatcher exits after that."""
        now = time.time()
        first = self.cycles == 0
        self.cycles += 1
        if first:
            self.first_at = now
            self.restored = self.log.restore()
        locks = read_locks(self.common)
        gap = self.probe_round(locks, now)
        records = self.cache.load([rid for rid, ls in self.live.items() if not settled(ls.slug)])
        self.probe_new(records, locks, now)
        if self.proj_gen != self.cache.generation:
            self.proj = project(records, now, now, self.cids)
            self.proj_gen = self.cache.generation
        runs, live = self.live_states(records, locks, now)
        self.track(self.silent_items(live, now), now, first, gap)
        self.sign(live)
        pub = Published(version=self.version, observed=now, probed=self.probed, poll=self.poll, probe=self.probe,
                        root=self.root, proj=self.proj, live=dict(live), runs=runs,
                        items=[replace(self.tracked[k]) for k in sorted(self.tracked)])
        with self.lock:
            self.published = pub
        self.records = records
        self.live = live
        return pub

    def probe_round(self, locks: List[LockFile], now: float) -> bool:
        """The scheduled probes, when they are due. Returns whether the observation has a gap: the last round is more
        than two intervals old, or the clock went back."""
        if self.probed is not None and now >= self.probed and now - self.probed < self.probe:
            return False
        gap = self.probed is not None and (now - self.probed > 2 * self.probe or now < self.probed)
        targets = [] if self.records is None else self.targets(self.records, locks, now)
        self.verdicts = self.prober.round(targets)
        self.seen = {target_sig(t) for t in targets}
        self.probed = now
        return gap

    def probe_new(self, records: Records, locks: List[LockFile], now: float) -> None:
        """Targets not probed yet are probed at once, so that a run that appeared in this cycle, or whose launch record
        now names its executor, is never shown as not probed."""
        new = [t for t in self.targets(records, locks, now) if target_sig(t) not in self.seen]
        if new:
            self.verdicts.update(self.prober.round(new))
            self.seen.update(target_sig(t) for t in new)

    def live_states(self, records: Records, locks: List[LockFile],
                    now: float) -> Tuple[Dict[str, Tuple[RunFolder, RunAtCutoff]], Dict[str, LiveState]]:
        """(Published.runs, Published.live). A run that ended without a record is provisional for one probe interval
        from the cycle that first saw it so (nothing_since), or from now when the clock went back."""
        runs, live = {}, {}
        for run in records.runs:
            f = place_run(run, now, now)
            holder, lock_ok = find_holder(locks, run)
            launch = read_launch(run) if run_state(f)[0] in PROBED else None
            since_nothing = self.nothing_since.get(run.run_id)
            ls = live_state(f, run, holder, lock_ok, launch, self.verdicts, since_nothing, now, self.probe)
            if ls.slug == "ended-not-recorded" and (since_nothing is None or now < since_nothing):
                self.nothing_since[run.run_id] = now
                ls = live_state(f, run, holder, lock_ok, launch, self.verdicts, now, now, self.probe)
            elif ls.slug != "ended-not-recorded":
                self.nothing_since.pop(run.run_id, None)
            live[run.run_id] = ls
            runs[run.run_id] = (run, f)
        self.nothing_since = {rid: t for rid, t in self.nothing_since.items() if rid in live}
        return runs, live

    def silent_items(self, live: Dict[str, LiveState], now: float) -> Dict[str, SilentItem]:
        """The silent failures of this cycle by item id, each resolved by a later PASS of its phase."""
        views = {rv.run_id: (rv, t) for t in self.proj.tasks for rv in t.runs}
        current = {}
        for rid, ls in live.items():
            if ls.silent and not ls.provisional and rid in views:
                rv, t = views[rid]
                item_id = "silent-%s-%s" % (ls.silent, rid)
                current[item_id] = SilentItem(item_id, ls.silent, rid, t.task_id, rv.phase, now, now, False, True,
                                              later_pass(rv, t.runs) if rv.phase is not None else "")
        return current

    def track(self, current: Dict[str, SilentItem], now: float, first: bool, gap: bool) -> None:
        """Follow each item from its first observation until it is resolved or its condition is gone, and write each
        step to the observation log. `restored` gives an item that an earlier server observed its first observation
        back."""
        for item_id in sorted(set(current) | set(self.tracked)):
            new, old = current.get(item_id), self.tracked.get(item_id)
            if old is None:
                self.tracked[item_id] = new
                if new.resolved_by:
                    new.open = False
                elif item_id in self.restored:
                    new.first_observed = self.restored.pop(item_id)
                    new.present_at_start = False
                    self.log.write("stretch", new, now, "monitor start")
                else:
                    new.present_at_start = first or (new.kind == "ended-not-recorded"
                                                     and self.nothing_since.get(new.run_id) == self.first_at)
                    self.log.write("first", new, now, "")
            elif new is None:
                del self.tracked[item_id]
                if old.open:
                    self.log.write("cleared", old, now, "no longer applies")
            elif old.open and new.resolved_by:
                old.open = False
                old.resolved_by = new.resolved_by
                self.log.write("cleared", old, now, "resolved by %s" % new.resolved_by)
            elif old.open and gap:
                old.since = now
                self.log.write("stretch", old, now, "probe gap")

    def sign(self, live: Dict[str, LiveState]) -> None:
        """Grow the version when anything a page shows has changed since the last cycle; a new decision counts."""
        signature = (self.proj_gen,
                     tuple(sorted((rid, ls.slug, ls.label, ls.detail, ls.provisional) for rid, ls in live.items())),
                     tuple(sorted((k, it.open, it.resolved_by, it.first_observed, it.since)
                                  for k, it in self.tracked.items())),
                     _file_stamp(os.path.join(self.root, "governance", "decisions.jsonl")))
        if signature != self.signature:
            self.version += 1
            self.signature = signature

    def latest(self) -> Optional[Published]:
        with self.lock:
            return self.published

    def start(self) -> None:
        """Run cycle() until stop(). A cycle that fails prints its traceback once, and the pages keep the last
        published state."""
        def loop() -> None:
            last = None
            while True:
                wait = self.poll
                if self.probed is not None:                    # the next probe round may be due before the poll
                    wait = max(0.0, min(wait, self.probed + self.probe - time.time()))
                if self.stop_event.wait(wait):
                    return
                try:
                    self.cycle()
                except Exception:
                    text = traceback.format_exc()
                    if text != last:
                        last = text
                        sys.stderr.write(text)
                        sys.stderr.flush()

        self.thread = threading.Thread(target=loop, name="govern-monitor", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(5)


def state_json(pub: Published) -> dict:
    """The /state document that live.js polls; it lists the open items."""
    return {"v": 1, "version": pub.version, "observed": pub.observed, "probed": pub.probed, "poll": pub.poll,
            "probe": pub.probe,
            "items": [{"id": it.item_id, "kind": it.kind, "task": it.task_id, "run": it.run_id,
                       "first_observed": it.first_observed, "since": it.since}
                      for it in sorted((i for i in pub.items if i.open), key=lambda i: i.item_id)]}


class LiveApp:
    """The routes of the live view. Each request reads monitor.latest() once and renders from that Published; nothing
    here changes the monitor. The overlaid projection and the evidence registry are computed once per published
    version."""

    def __init__(self, monitor: Monitor):
        self.monitor = monitor
        self.lock = threading.Lock()
        self.cached: Optional[Tuple[int, Projection, Dict[str, Dict[str, str]]]] = None
        self.commit_lock = threading.Lock()   # file_lock is re-entrant per process, so two threads' commits would
                                              # both pass the decision lock without this one

    def _view(self, pub: Published) -> Tuple[Projection, Dict[str, Dict[str, str]]]:
        with self.lock:
            if self.cached is None or self.cached[0] != pub.version:
                proj = overlay(pub)
                self.cached = (pub.version, proj, evidence_registry(proj, pub.root))
            return self.cached[1], self.cached[2]

    def _ctx(self, pub: Published, registry: Dict[str, Dict[str, str]], task_id: str,
             decisions: Optional[List[dict]] = None, script: str = "/assets/live.js",
             ticket: Optional[TicketRef] = None, assignments: Optional[List[AssignmentView]] = None) -> LiveContext:
        return LiveContext(task_id, {path: key for key, path in registry.get(task_id, {}).items()}, pub.version,
                           int(pub.poll * 1000), pub.observed, pub.probed, time.time(), pub.root,
                           list(decisions or []), script, ticket, assignments)

    def _html(self, ctx: LiveContext, render) -> Response:
        token = LIVE.set(ctx)
        try:
            text = render()
        finally:
            LIVE.reset(token)
        return Response(200, "text/html; charset=utf-8", text.encode("utf-8"))

    def _task_route(self, pub: Published, proj: Projection, registry: Dict[str, Dict[str, str]], tid: str,
                    rest: Optional[str]) -> Response:
        t = next((t for t in proj.tasks if t.task_id == tid), None)
        if t is None:
            return text_response(404, "not found")
        base = "/tasks/%s" % tid
        if rest is None or rest == "/":
            return Response(302, headers={"Location": base + "/flow.html"})
        why = WHY_ROUTE.fullmatch(rest)
        if rest in ("/index.html", "/flow.html") or why is not None:
            decisions = [d for d in read_decisions(pub.root) if d["task"] == tid]
            ref = resolve_ticket(pub, tid)
            ctx = self._ctx(pub, registry, tid, decisions, ticket=ref, assignments=self._views(ref, proj))
            if rest == "/index.html":
                return self._html(ctx, lambda: _task_page(proj, t))
            if why is None:
                return self._html(ctx, lambda: flow_page(proj, t))
            if why.group(1) not in {n.nid for n in flow_model(proj, t, decisions, ctx.assignments).nodes}:
                return text_response(404, "not found")
            return self._html(ctx, lambda: flow_page(proj, t, lens=why.group(1)))
        if rest in ("/sessions/unknown", "/sessions/unknown/"):
            if not t.runs:
                return text_response(404, "not found")
            return Response(302, headers={"Location": base + "/sessions/unknown/index.html"})
        if rest == "/sessions/unknown/index.html":
            if not t.runs:
                return text_response(404, "not found")
            return self._html(self._ctx(pub, registry, tid), lambda: _session_page(proj, t))
        decide = DECIDE_ROUTE.fullmatch(rest)
        if decide is not None:
            return self._decide(pub, proj, registry, t, decide.group(1))
        dm = re.fullmatch(r"/decisions/(.+)", rest)
        if dm is not None and DECISION_ID.fullmatch(dm.group(1)):
            d = next((r for r in read_decisions(pub.root) if r["id"] == dm.group(1) and r["task"] == tid), None)
            if d is not None:
                return self._html(self._ctx(pub, registry, tid, ticket=resolve_ticket(pub, tid)),
                                  lambda: decision_page(proj, d))
        return text_response(404, "not found")

    def _evidence(self, registry: Dict[str, Dict[str, str]], tid: str, key: str) -> Response:
        target = registry.get(tid, {}).get(key)
        if target is not None:
            # One open that refuses a symbolic link (O_NOFOLLOW) and never waits on a FIFO (O_NONBLOCK), then fstat of
            # what was opened: a file swapped for a link or a FIFO after the registry checked it is never followed.
            try:
                fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
            except OSError:
                fd = None
            if fd is not None:
                try:
                    if stat.S_ISREG(os.fstat(fd).st_mode):
                        chunks, left = [], EVIDENCE_CAP
                        while left > 0:
                            chunk = os.read(fd, min(left, 1 << 20))
                            if not chunk:
                                break
                            chunks.append(chunk)
                            left -= len(chunk)
                        return Response(200, "text/plain; charset=utf-8", b"".join(chunks))
                except OSError:
                    pass
                finally:
                    os.close(fd)
        return text_response(404, "not found")

    def get(self, path: str) -> Response:
        if WRITE_ROUTE.fullmatch(path):
            return text_response(405, "this route takes POST only", {"Allow": "POST"})
        pub = self.monitor.latest()
        if pub is None:
            return text_response(503, "the first read of the records has not finished")
        if path == "/state":
            return Response(200, "application/json; charset=utf-8",
                            json.dumps(state_json(pub), sort_keys=True).encode("utf-8"))
        if path == "/assets/govern.css":
            css = GOVERN_CSS + LIVE_CSS + DECIDE_CSS + FLOW_CSS
            return Response(200, "text/css; charset=utf-8", css.encode("utf-8"))
        if path == "/assets/live.js":
            return Response(200, "text/javascript; charset=utf-8", LIVE_JS.encode("utf-8"))
        if path == "/assets/decide.js":
            return Response(200, "text/javascript; charset=utf-8", DECIDE_JS.encode("utf-8"))
        proj, registry = self._view(pub)
        if path in ("/", "/index.html"):
            return self._html(self._ctx(pub, registry, "_inbox"), lambda: _inbox_page(proj, read_decisions(pub.root)))
        task = TASK_ROUTE.fullmatch(path)
        if task is not None:
            return self._task_route(pub, proj, registry, task.group(1), task.group(2))
        evidence = EVIDENCE_ROUTE.fullmatch(path)
        if evidence is not None:
            return self._evidence(registry, evidence.group(1), evidence.group(2))
        return text_response(404, "not found")

    @staticmethod
    def _views(ref: Optional[TicketRef], proj: Projection) -> Optional[List[AssignmentView]]:
        """The task page's assignment tree; None when the task takes no decisions or the backend stops, so the page
        leaves the section out rather than failing."""
        if ref is None:
            return None
        try:
            return assignment_views(ref, proj)
        except SystemExit:
            return None

    def _decide(self, pub: Published, proj: Projection, registry: Dict[str, Dict[str, str]], t: TaskView,
                selected: Optional[str]) -> Response:
        """The control page, at /tasks/T/decide or, with an assignment preselected, at /tasks/T/decide/aN."""
        ref = resolve_ticket(pub, t.task_id)
        if ref is None:
            return text_response(404, "not found")
        try:
            views = assignment_views(ref, proj)
            ch = backend().channel()
        except SystemExit:
            return text_response(500, "the backend stopped; its message is in the server's terminal")
        if selected is not None and selected not in [v.aid for v in views]:
            return text_response(404, "not found")
        depth = 2 if selected is None else 3
        return self._html(self._ctx(pub, registry, t.task_id, script="/assets/decide.js", ticket=ref),
                          lambda: decide_page(proj, t, views, selected, ch, depth))

    def write(self, method: str, path: str, body: bytes) -> Response:
        """POST /tasks/T/decisions/preview gives the impact preview and records nothing; POST /tasks/T/decisions hands
        the body to commit_decision. The server calls this only once the Host, the paired session, the X-Concord-Govern
        header and the Origin have passed. The preview answers an error as plain text, the commit as JSON, which the
        page shows."""
        route = WRITE_ROUTE.fullmatch(path)
        if route is None:
            return text_response(405, "the live view has no write route at this path", {"Allow": "GET"})
        preview = route.group(2) is not None
        if method != "POST":
            return text_response(405, "this route takes POST only", {"Allow": "POST"})

        def bad(status: int, text: str) -> Response:
            if preview:
                return text_response(status, text)
            return json_response(status, {"status": "error", "error": text, "message": "Not committed: %s." % text,
                                          "link": None})

        pub = self.monitor.latest()
        if pub is None:
            return bad(503, "the first read of the records has not finished")
        ref = resolve_ticket(pub, route.group(1))
        if ref is None:
            return bad(404, "not found")
        try:
            request = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return bad(400, "the body is not JSON")
        if not isinstance(request, dict):
            return bad(400, "the body must be a JSON object")
        try:                                         # recorded, such text would make every page of the task fail
            json.dumps(request, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:
            return bad(400, "the body holds text that UTF-8 cannot encode")
        extra = sorted(set(request) - set(DECISION_FIELDS if preview else COMMIT_FIELDS))
        if extra:
            return bad(400, "the body holds fields the page never sends: " + ", ".join(extra))
        try:
            if preview:
                proj, _ = self._view(pub)
                return Response(200, "text/html; charset=utf-8",
                                preview_section(impact(ref, proj, request)).encode("utf-8"))
            backend().test_pause("commit-lock")      # inert unless a test sets CONCORD_TEST_PAUSE
            with self.commit_lock:
                result = backend().commit_decision(ref.checkout, ref.plan, dict(request, source="owner-page"))
        except SystemExit:
            return bad(500, "the backend stopped; its message is in the server's terminal")
        return commit_answer(ref, result)


EVIDENCE_CAP = 8 * 1024 * 1024        # bytes of a record the evidence route serves at most
TASK_ROUTE = re.compile(r"/tasks/([0-9a-f]{16}|unmatched)(/.*)?")
EVIDENCE_ROUTE = re.compile(r"/evidence/([0-9a-f]{16}|unmatched|_inbox)/([0-9a-f]{16})")
DECISION_ID = re.compile(r"d[0-9]{1,9}")


def overlay(pub: Published) -> Projection:
    """A copy of the published projection with what the live view adds: the live states, the silent items (after the
    FAILs and before the DRIFT BLOCK), progress and usage. The Records are shared, never copied, and pub.proj never
    changes."""
    proj = copy.deepcopy(pub.proj, {id(pub.proj.records): pub.proj.records})
    for t in proj.tasks:
        for rv in t.runs:
            ls = pub.live.get(rv.run_id)
            if ls is None:
                continue
            rv.slug, rv.label, rv.detail, rv.provisional = ls.slug, ls.label, ls.detail, ls.provisional
            rv.tone = "amber" if ls.provisional else LIVE_TONE.get(ls.slug, STATE_TONE.get(ls.slug, "neutral"))
            for f in rv.facts:
                if f.name == "state":
                    f.value = ls.label + (": " + ls.detail if ls.detail else "")
                    f.observed = True
        by_anchor = {rv.anchor: rv for rv in t.runs}
        for ph in t.phases:
            if ph.runs and ph.runs[-1] in by_anchor:
                ph.status = by_anchor[ph.runs[-1]].label
        silent = []
        by_run = {rv.run_id: rv for rv in t.runs}
        for it in sorted((i for i in pub.items if i.task_id == t.task_id), key=lambda i: i.item_id):
            ls = pub.live.get(it.run_id)
            rv = by_run.get(it.run_id)
            label = ls.label if ls is not None else (rv.label if rv is not None else "unknown")
            state = next((f for f in rv.facts if f.name == "state"), None) if rv is not None else None
            src = state.source if state is not None else pub.root
            facts = [replace(state)] if state is not None else []
            facts.append(Fact("first_observed", "First observed",
                              fmt_time(it.first_observed) + (" (already present when the monitor started)"
                                                             if it.present_at_start else ""), src))
            facts.append(Fact("since", "Observed since", fmt_time(it.since), src))
            silent.append(Item(item_id=it.item_id, kind="silent",
                               title="Phase %s: %s" % (it.phase if it.phase is not None else "unknown", label),
                               open=it.open, resolved_by=it.resolved_by, run_id=it.run_id, facts=facts))
        at = next((k for k, it in enumerate(t.items) if it.kind == "drift-block"), len(t.items))
        t.items[at:at] = silent
    add_progress(proj, pub)
    return proj


def evidence_registry(proj: Projection, root: str) -> Dict[str, Dict[str, str]]:
    """{task id or "_inbox": {key: absolute path}}: the records that each page may serve through /evidence/. A path is
    servable when it is a regular file (no symbolic link) inside the records root, or the plan file the task's phases
    come from."""
    root_real = os.path.realpath(root) + os.sep

    def servable(path: str, mandate: str) -> bool:
        try:
            if not stat.S_ISREG(os.lstat(path).st_mode):
                return False
        except OSError:
            return False
        if os.path.realpath(path).startswith(root_real):
            return True
        return mandate != "" and os.path.abspath(path) == os.path.abspath(mandate)

    registry: Dict[str, Dict[str, str]] = {}
    for t in proj.tasks:
        paths = [f.source for f in t.facts]
        for it in t.items:
            paths += [f.source for f in it.facts]
        for ph in t.phases:
            paths += [f.source for f in ph.facts]
        for rv in t.runs:
            paths += [f.source for f in rv.facts]
        mine = {rv.run_id for rv in t.runs}
        for rf in proj.records.runs:
            if rf.run_id in mine:
                paths += [rf.files[n] for n in ("report.md", "meta.json") if n in rf.files]
        for pf in proj.records.pr_folders:
            named = pf.meta.get("runs") if isinstance(pf.meta, dict) else None
            if isinstance(named, list) and any(isinstance(r, str) and r in mine for r in named):
                paths.append(_folder_source(proj, pf.run_id))
        paths.append(os.path.join(root, "governance", "decisions.jsonl"))
        entries: Dict[str, str] = {}
        for path in paths:
            full = os.path.abspath(path)
            if servable(full, t.mandate_source):
                entries[sha16(full)] = full
        registry[t.task_id] = entries
    inbox: Dict[str, str] = {}
    for rv in proj.pr_reviews:
        full = os.path.abspath(_folder_source(proj, rv.run_id))
        if servable(full, ""):
            inbox[sha16(full)] = full
    registry["_inbox"] = inbox
    return registry
