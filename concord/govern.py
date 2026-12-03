#!/usr/bin/env python3
"""Concord task governance, steps A1 and A2: a read-only view of Concord's records, as static pages or served live.

    python3 concord/govern.py view [--repo DIR] [--records DIR] [--at TIME] --out DIR
    python3 concord/govern.py serve [--repo DIR] [--port N] [--poll S] [--probe S]

The view projects the records Concord 3.3.0 and earlier wrote (the tickets in drift.json, the run folders, the plan
reads, the test reports) into static HTML pages: an inbox of the owner's open items, a page per task, and a page per
session with each run as an anchor on it. It renders them as they stood at a cutoff time (--at, now by default): a
fact shows only when it can be placed at or before the cutoff, by its own timestamp, by a bound, or by the capture time
of a records snapshot (--records); otherwise it shows as unknown. It writes nothing but the export folder, makes no
model call and needs nothing beyond the standard library (Python 3.9+).

Four parts, in this order: records (read-only loaders), states (the run states and the cutoff placement, pure
functions that later steps reuse), model (the projection into tasks, sessions, runs and items) and render (the pages;
record text is always plain text, and no static page holds a script).

serve (step A2) shows the same pages live on 127.0.0.1 with the cutoff at now. Its parts follow the static ones: the
process checks (identity reads and signal probes, which confirm a process gone only by ESRCH in the view's own PID
namespace or by a changed identity), the live run states (the lock of every worktree plus the probes), the loopback
server (pairing, session cookie, Host and Origin checks, security headers), the monitor (a cycle every poll interval
that reads the locks, probes, reads the records through a cache and tracks the silent failures in an observation
log), and the live pages (the static render under a live context, the evidence registry, step B's decisions, and
/assets/live.js). It writes nothing to the records; its only file is the observation log.
"""

import argparse
import contextvars
import copy
import errno
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
if sys.path[:1] != [str(HERE)]:
    sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True   # as concord.py: no bytecode cache of the package, which the tamper watch hashes
from concordlib import plan, records, rules

REPORT_HEAD = 4000     # characters of report.md the view keeps (the excerpt and the NOT RUN reason)
OUTPUT_TAIL = 4000     # characters of the end of output.log the view keeps
OUTPUT_READ = 65536    # bytes read from the end of output.log (the tail and the RESOURCE LIMIT line)
PROMPT_HEAD = 4000     # characters of prompt.txt the view keeps
DRIFT_KEYS = ("tickets", "verdicts", "estimates", "reports")   # drift.json keys that are not a 3.0.x checkout entry
NOT_A_RUN = ("ledger", "plan-reads", "reports", "notes", "plans")  # record folders that hold no run
MANIFEST = ".govern-view"
TICKET_ID = re.compile(r"[0-9a-f]{16}")
PR_FOLDER = re.compile(r"pr\d+-")
HEADING = re.compile(r"^#{1,6}\s", re.M)
SPLIT_HEAD = re.compile(r"^#{1,6}\s*Split\b.*$", re.I | re.M)
GIT_TIMEOUT = 30


# ---------- shared helpers ----------

def num(value) -> Optional[float]:
    """A finite JSON number as a float; None for anything else (booleans, NaN, the infinities and an integer too large
    for a float included), so that one hand-edited record cannot stop the view."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def sha16(text: str) -> str:
    """The first 16 hex digits of the SHA-256 of `text`: how Concord makes a ticket id from a ticket key."""
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def fmt_time(epoch: Optional[float]) -> str:
    """A time for display, in UTC so that an export does not depend on the machine's zone."""
    if epoch is None:
        return "unknown"
    try:
        return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (OverflowError, OSError, ValueError):
        return "unknown (a time out of range)"


def iso(epoch: float) -> str:
    """A time for a data attribute: ISO-8601 in UTC, to the second ("" for a time out of range)."""
    try:
        return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return ""


def first_line(text: str) -> str:
    """The first non-empty line of `text`, stripped."""
    return next((line.strip() for line in (text or "").splitlines() if line.strip()), "")


# ---------- records: read-only loaders ----------

@dataclass
class RunFolder:
    """One run folder as found on disk: every field is read once, nothing is written."""
    run_id: str                                  # the folder name
    path: str                                    # absolute path of the folder
    files: Dict[str, str] = field(default_factory=dict)   # {file name: abs path} of every regular file in the folder
    state: Optional[dict] = None                 # state.json as a JSON object; None when missing or unreadable
    meta: Optional[dict] = None                  # meta.json as a JSON object; None when missing or unreadable
    meta_present: bool = False                   # meta.json exists, readable or not
    report_present: bool = False
    report_text: str = ""                        # the first REPORT_HEAD characters of report.md
    aborted_present: bool = False
    aborted_at: Optional[float] = None           # the time written in the aborted marker; None when absent or unreadable
    did_not_start: Optional[str] = None          # the output.log line "RESOURCE LIMIT: ...; the run did not start ..."
    output_tail: str = ""                        # the last OUTPUT_TAIL characters of output.log
    prompt_head: str = ""                        # the first PROMPT_HEAD characters of prompt.txt


@dataclass
class Records:
    """Everything the view reads from one records folder."""
    root: str                                    # <git-common-dir>/concord, or the --records snapshot folder
    snapshot: bool                               # read from --records
    captured: Optional[float] = None             # snapshot.json "captured" in epoch seconds; None when absent
    git_dir: Optional[str] = None                # <git-common-dir> of --repo for live records; None for a snapshot
    drift: dict = field(default_factory=dict)    # drift.json as a JSON object ({} when missing or unreadable)
    drift_path: str = ""                         # absolute path of drift.json ("" when missing)
    runs: List[RunFolder] = field(default_factory=list)       # run folders (not PR-gate folders), sorted by run_id
    pr_folders: List[RunFolder] = field(default_factory=list)  # pr<digits>- folders, sorted by name
    plan_reads: Dict[str, str] = field(default_factory=dict)  # {hash: abs path} of plan-reads/<hash>.md
    reports: Dict[str, str] = field(default_factory=dict)     # {file name: abs path} of reports/*.md
    snapshot_plans: Dict[str, str] = field(default_factory=dict)  # {ticket id: abs path} from snapshot.json "plans"
    problems: List[str] = field(default_factory=list)         # record files that could not be read, as plain text


def _git_out(repo: str, flag: str) -> Optional[str]:
    """Stdout of `git -C <repo> rev-parse <flag>`, stripped; None when git fails in any way or prints nothing."""
    try:
        done = subprocess.run(["git", "-C", repo, "rev-parse", flag], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    out = done.stdout.strip() if done.returncode == 0 else ""
    return out or None


def _read_text(path: str, limit: Optional[int] = None) -> Optional[str]:
    """A file as UTF-8 text (errors="replace"), at most `limit` characters; None when it cannot be read."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read() if limit is None else fh.read(limit)
    except OSError:
        return None


def _json_object(path: str) -> Tuple[Optional[dict], bool]:
    """(the file's JSON object or None, whether the file could be read and parsed into an object)."""
    text = _read_text(path)
    if text is None:
        return None, False
    try:
        data = json.loads(text)
    except ValueError:
        return None, False
    return (data, True) if isinstance(data, dict) else (None, False)


def _epoch(value) -> Optional[float]:
    """Epoch seconds from a JSON number or an ISO-8601 string (a trailing Z or no zone means UTC); else None."""
    number = num(value)
    if number is not None:
        return number
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    try:
        return moment.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


def _md_files(folder: str) -> Dict[str, str]:
    """{file name: abs path} of every regular `*.md` file directly in `folder`, in name order."""
    found = {}
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return found
    for name in names:
        path = os.path.join(folder, name)
        if name.endswith(".md") and os.path.isfile(path):
            found[name] = os.path.abspath(path)
    return found


def find_records(repo: str) -> Tuple[str, str]:
    """(records folder, git common dir) of the checkout `repo`, both absolute, as concord.py's runs_root finds them:
    `git -C <repo> rev-parse --git-common-dir`, resolved against `repo` when relative, then `<that>/concord`. Run git
    with stdin from /dev/null, output captured, a GIT_TIMEOUT-second timeout and no other command; create nothing
    (the records folder may not exist). Raise ValueError("--repo <repo> is not inside a git repository") when `repo`
    is not a directory or git exits non-zero."""
    message = "--repo %s is not inside a git repository" % repo
    if not os.path.isdir(repo):
        raise ValueError(message)
    out = _git_out(repo, "--git-common-dir")
    if out is None:
        raise ValueError(message)
    common = os.path.abspath(os.path.join(os.path.abspath(repo), out))
    return os.path.join(common, "concord"), common


def read_checkout_id(repo_path: str) -> Optional[str]:
    """The checkout id Concord 3.1+ keeps for the checkout `repo_path`, read only: `git -C <repo_path> rev-parse
    --git-dir` (resolved against repo_path when relative), then that folder's `concord-id` file, stripped. None when
    repo_path is not a directory, git exits non-zero, or the file is missing, unreadable or empty. Unlike concord.py's
    checkout_id it never creates the file and never follows a fork's origin."""
    if not os.path.isdir(repo_path):
        return None
    out = _git_out(repo_path, "--git-dir")
    if out is None:
        return None
    return records.read_checkout_id(os.path.join(os.path.abspath(repo_path), out)) or None


def read_run(path: str) -> RunFolder:
    """Read one run folder (see RunFolder). Open files for reading only, as UTF-8 text with errors="replace"; a file
    that cannot be read counts as missing (its name stays out of `files`). JSON that does not parse, or parses to
    something other than an object, leaves `state`/`meta` None, and meta_present still says whether meta.json exists.
    aborted_at is float() of the marker's stripped text (Concord writes `f"{time.time()}\\n"`), None when that fails.
    Read only the last OUTPUT_READ bytes of output.log (seek from the end, binary, then decode with
    errors="replace"): output_tail is the last OUTPUT_TAIL characters of that, and did_not_start the last line in it
    that starts with "RESOURCE LIMIT:" and contains "the run did not start" (stripped); a line saying the run "was
    stopped" is not one. report_text and prompt_head hold the first REPORT_HEAD / PROMPT_HEAD characters."""
    path = os.path.abspath(path)
    run = RunFolder(run_id=os.path.basename(path), path=path)
    try:
        names = sorted(os.listdir(path))
    except OSError:
        names = []
    for name in names:
        full = os.path.join(path, name)
        if not os.path.isfile(full):
            continue
        try:
            with open(full, "rb") as fh:
                fh.read(1)
        except OSError:
            continue
        run.files[name] = full
    run.state = _json_object(run.files["state.json"])[0] if "state.json" in run.files else None
    run.meta = _json_object(run.files["meta.json"])[0] if "meta.json" in run.files else None
    run.meta_present = os.path.isfile(os.path.join(path, "meta.json"))
    if "report.md" in run.files:
        text = _read_text(run.files["report.md"], REPORT_HEAD)
        if text is not None:
            run.report_present, run.report_text = True, text
    if "aborted" in run.files:
        text = _read_text(run.files["aborted"])
        if text is not None:
            run.aborted_present = True
            try:
                run.aborted_at = float(text.strip())
            except ValueError:
                run.aborted_at = None
    if "prompt.txt" in run.files:
        run.prompt_head = _read_text(run.files["prompt.txt"], PROMPT_HEAD) or ""
    if "output.log" in run.files:
        try:
            with open(run.files["output.log"], "rb") as fh:
                fh.seek(0, os.SEEK_END)
                fh.seek(max(0, fh.tell() - OUTPUT_READ))
                raw = fh.read()
        except OSError:
            raw = b""
        text = raw.decode("utf-8", errors="replace")
        run.output_tail = text[-OUTPUT_TAIL:]
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("RESOURCE LIMIT:") and "the run did not start" in line:
                run.did_not_start = line
    return run


def load_snapshot(root: str) -> Tuple[Optional[float], Dict[str, str], List[str]]:
    """(captured, plans, problems) from `<root>/snapshot.json`. captured: epoch seconds from a JSON number, or from an
    ISO-8601 string (a trailing "Z" means UTC, and a string without a zone is UTC as well); anything else is None and
    a problem. plans: {ticket id: absolute path} for each entry of the "plans" object whose value is a relative path
    with no ".." part that resolves (os.path.realpath) to an existing file inside realpath(root); any other entry is a
    problem and is never read. No snapshot.json: (None, {}, []). Unreadable or non-object JSON: (None, {}, [problem])."""
    path = os.path.join(root, "snapshot.json")
    if not os.path.exists(path):
        return None, {}, []
    data, ok = _json_object(path)
    if not ok:
        return None, {}, ["snapshot.json: not readable as a JSON object"]
    problems = []
    captured = _epoch(data.get("captured"))
    if captured is None and "captured" in data:      # no "captured": the time of the view is the horizon
        problems.append("snapshot.json: captured is not a time")
    plans = {}
    entries = data.get("plans", {})
    if not isinstance(entries, dict):
        problems.append("snapshot.json: plans is not an object")
        entries = {}
    real_root = os.path.realpath(root)
    for key, value in entries.items():
        full = None
        if isinstance(value, str) and value and not os.path.isabs(value) \
                and ".." not in re.split(r"[\\/]", value):
            candidate = os.path.join(root, value)
            real = os.path.realpath(candidate)
            if real.startswith(real_root.rstrip(os.sep) + os.sep) and os.path.isfile(real):
                full = os.path.abspath(candidate)
        if full is None:
            problems.append("snapshot.json: plans entry %s is outside the snapshot" % key)
        else:
            plans[str(key)] = full
    return captured, plans, problems


def load_records(root: str, snapshot: bool, git_dir: Optional[str] = None) -> Records:
    """All records under `root` (see Records), read only; a missing root gives empty Records. drift.json: a JSON
    object, else {} and a problem. Each subfolder of root (names starting with "." skipped, NOT_A_RUN skipped, sorted
    by name) whose name matches PR_FOLDER is a PR-gate folder (read_run, into pr_folders) whatever it holds; every
    other subfolder holding a file named state.json is a run (read_run, into runs). plan_reads: every
    `plan-reads/<hash>.md` file, keyed by the file name without ".md". reports: every `reports/*.md` file, keyed by
    its file name. With `snapshot`, captured, snapshot_plans and their problems come from load_snapshot."""
    root = os.path.abspath(root)
    rec = Records(root=root, snapshot=snapshot, git_dir=git_dir)
    if not os.path.isdir(root):
        return rec
    drift_path = os.path.join(root, "drift.json")
    if os.path.isfile(drift_path):
        rec.drift_path = drift_path
        data, ok = _json_object(drift_path)
        if ok:
            rec.drift = data
        else:
            rec.problems.append("drift.json: not a JSON object")
    try:
        names = sorted(os.listdir(root))
    except OSError:
        names = []
    for name in names:
        full = os.path.join(root, name)
        if name.startswith(".") or name in NOT_A_RUN or not os.path.isdir(full):
            continue
        if PR_FOLDER.match(name):
            rec.pr_folders.append(read_run(full))
        elif os.path.isfile(os.path.join(full, "state.json")):
            rec.runs.append(read_run(full))
    for name, path in _md_files(os.path.join(root, "plan-reads")).items():
        rec.plan_reads[name[:-3]] = path
    rec.reports = _md_files(os.path.join(root, "reports"))
    if snapshot:
        rec.captured, rec.snapshot_plans, problems = load_snapshot(root)
        rec.problems.extend(problems)
    return rec


# ---------- states: run states and the cutoff, pure functions ----------

def and3(*values) -> Optional[bool]:
    """Tri-state AND: False when any value is False, True when every value is True, else None (unknown)."""
    if any(v is False for v in values):
        return False
    return True if all(v is True for v in values) else None


def or3(*values) -> Optional[bool]:
    """Tri-state OR: True when any value is True, False when every value is False, else None (unknown)."""
    if any(v is True for v in values):
        return True
    return False if all(v is False for v in values) else None


def not3(value) -> Optional[bool]:
    """Tri-state NOT: None stays None."""
    return None if value is None else not value


def horizon_of(records: Records, now: float) -> float:
    """When the records were known to hold what they hold: a snapshot's capture time, else the time of the view."""
    return records.captured if records.snapshot and records.captured is not None else now


def cutoff_of(asked: float, horizon: float) -> Tuple[float, bool]:
    """(effective cutoff, moved): a cutoff later than the horizon is read at the horizon, and the page says so."""
    return min(asked, horizon), asked > horizon


def placed_at(at: Optional[float], cutoff: float, horizon: float) -> Optional[bool]:
    """Whether a fact was on record at the cutoff. A fact with its own timestamp `at` was when at <= cutoff (and at
    or before the horizon). A fact with no timestamp (at None) is known only when the cutoff reaches the horizon:
    True there, unknown (None) before it, never False."""
    if at is not None:
        return at <= min(cutoff, horizon)
    return True if cutoff >= horizon else None


def exists_at(times, cutoff: float, horizon: float) -> Optional[bool]:
    """Whether a task that several timestamps place (its revisions, drift checks, closure and runs) existed at the
    cutoff: True when its earliest time is at or before it; with no time at all, as placed_at(None, ...); else
    unknown (None), never False. A later earliest time proves no absence: Concord records no time when it makes a
    ticket entry (--estimate makes one with none), and a migrated entry adopts older times."""
    known = [t for t in times if t is not None]
    if not known:
        return placed_at(None, cutoff, horizon)
    return True if min(known) <= min(cutoff, horizon) else None


@dataclass
class RunAtCutoff:
    """A run's records as they stood at the cutoff (place_run). Tri-state fields: True present at the cutoff, False
    absent, None unknown (the fact cannot be placed on either side of the cutoff)."""
    exists: Optional[bool]          # the run had started by the cutoff
    report: Optional[bool]          # report.md
    meta_file: Optional[bool]       # meta.json, readable or not
    meta_ok: bool                   # meta.json reads as an object whose run_id is the start state's (at the horizon)
    aborted: Optional[bool]         # the aborted marker
    open_run: Optional[bool]        # rules.run_open of the folder at the horizon (None before it)
    not_run: bool                   # report.md is a NOT RUN refusal
    refusal: str                    # the first line of that refusal ("" when not_run is False)
    did_not_start: Optional[str]    # the RESOURCE LIMIT line of a run that did not start
    verdict: Optional[bool]         # a verdict was in force at the cutoff (its value below)
    verdict_value: str
    cause: str
    usage: Optional[bool]           # the executor usage written at the close is known at the cutoff
    frontier: Optional[bool]        # frontier tokens written with the verdict are known at the cutoff
    started: Optional[float]
    close_after: Optional[float]    # the close happened no earlier than this (started + seconds)
    close_before: Optional[float]   # ... and no later than this (the verdict needs the report, else the horizon)
    at_horizon: bool                # the cutoff reaches the horizon
    notes: List[str] = field(default_factory=list)   # how the facts were placed, plain text without the view time


def place_run(run: RunFolder, cutoff: float, horizon: float) -> RunAtCutoff:
    """Place a run's records against the cutoff. `horizon` is when the records were known to hold what they hold
    (horizon_of); a cutoff later than the horizon is read at the horizon.

    Placement, never by file times (Concord rewrites meta.json at every verdict):
    - the start by `started` in the start state;
    - the abort marker by the time written in it;
    - the close (report.md and meta.json, written together) by its bounds: no earlier than `started` + `seconds`, no
      later than `verdict_at` when a verdict is recorded (a verdict needs the report), else the horizon; a NOT RUN
      report is written just before its marker, so the marker's time bounds it too. A bound only shows how far the
      uncertainty reaches: a cutoff between the bounds leaves the close unknown;
    - the verdict by `verdict_at`, rewritten at each verdict: a verdict_at after the cutoff hides the verdict but does
      not show that none was in force, so the verdict is unknown, never "none";
    - executor usage with the close, frontier tokens with the verdict.
    A fact with no timestamp and no bound is known only when the cutoff reaches the horizon. The notes never hold
    the horizon's time, so that an export of live records at a past cutoff does not depend on when it was made."""
    H = horizon
    T = min(cutoff, H)
    at_horizon = T >= H
    state = run.state if isinstance(run.state, dict) else {}
    meta = run.meta if isinstance(run.meta, dict) else None
    notes = []

    def when(t):
        return "the horizon" if t == H else fmt_time(t)

    started = num(state.get("started"))
    if started is None:
        exists = True if at_horizon else None
        if not at_horizon:
            notes.append("the start state records no start time, so whether the run had started is unknown")
    else:
        exists = started <= T

    if not run.aborted_present:
        aborted = False
    elif run.aborted_at is not None:
        aborted = run.aborted_at <= T
        notes.append("abort marker written at %s" % fmt_time(run.aborted_at))
    else:
        aborted = True if at_horizon else None
        if not at_horizon:
            notes.append("the abort marker holds no time, so whether it existed at the cutoff is unknown")

    run_id = state.get("run_id") if isinstance(state.get("run_id"), str) else run.run_id
    meta_ok = meta is not None and meta.get("run_id") == run_id
    open_run = rules.run_open(run.path) if at_horizon else None
    not_run = run.report_present and run.report_text.lstrip().startswith("NOT RUN")
    refusal = first_line(run.report_text) if not_run else ""

    seconds = num(meta.get("seconds")) if meta_ok else None
    close_after = started + seconds if started is not None and seconds is not None else started
    close_before = H
    verdict_at = num(meta.get("verdict_at")) if meta_ok else None
    value = meta.get("verdict") if meta_ok else None
    value = value if isinstance(value, str) and value else None
    if value is not None and verdict_at is not None:
        close_before = min(close_before, verdict_at)
    if not_run and run.aborted_at is not None:
        close_before = min(close_before, run.aborted_at)

    def placed(present):
        if not present:
            return False
        if close_before <= T:
            return True
        if close_after is not None and close_after > T:
            return False
        return None

    report = placed(run.report_present)
    meta_file = placed(run.meta_present)
    if report is None or meta_file is None:
        notes.append("the close happened after %s and no later than %s; the cutoff %s falls between them"
                     % (when(close_after), when(close_before), fmt_time(T)))

    if not meta_ok:
        verdict = None if run.meta_present else False
    elif value is None:
        verdict = False
    elif verdict_at is not None:
        verdict = True if verdict_at <= T else None
        if verdict is None:
            notes.append("the verdict on record was given at %s, after the cutoff; an earlier verdict may have been "
                         "in force" % fmt_time(verdict_at))
    else:
        verdict = True if at_horizon else None
        if verdict is None:
            notes.append("the verdict on record holds no time, so whether it was given by the cutoff is unknown")
    if verdict is None and report is False:
        verdict = False             # a verdict needs the report, and the report came after the cutoff

    if meta_ok:
        usage = meta_file
    else:
        usage = None if meta_file is None else False
    if verdict is True:
        frontier = num(meta.get("frontier_tokens")) is not None
    else:
        frontier = verdict          # False: no verdict, so none; None: unknown with the verdict
    cause = meta.get("cause") if verdict is True and isinstance(meta.get("cause"), str) else ""
    return RunAtCutoff(exists=exists, report=report, meta_file=meta_file, meta_ok=meta_ok, aborted=aborted,
                       open_run=open_run, not_run=not_run, refusal=refusal, did_not_start=run.did_not_start,
                       verdict=verdict, verdict_value=value if verdict is True else "", cause=cause, usage=usage,
                       frontier=frontier, started=started, close_after=close_after, close_before=close_before,
                       at_horizon=at_horizon, notes=notes)


def refused(f: RunAtCutoff) -> Optional[bool]:
    """Rule 1 at the cutoff, tri-state: a NOT RUN report with its abort marker, or a closing record (meta.json) whose
    output.log says the run did not start. A watchdog stop also ends with code 125, but its log says the run was
    stopped: the RESOURCE LIMIT line decides, not the code."""
    return or3(and3(f.not_run, f.report, f.aborted), and3(bool(f.did_not_start), f.meta_file))


def run_state(f: RunAtCutoff, probes=None, open_by_rule: bool = False) -> Tuple[str, str, str]:
    """(slug, label, detail) of a run at the cutoff: the governance plan's §4.1, rules 1 to 3, with step A1's
    differences (no process probes, no holder, a run that cannot be read again). The first rule that applies wins,
    and a rule that may apply (unknown at the cutoff) makes the state unknown. `probes` is for the live view's rules
    4 and 5 and is None in A1. With `open_by_rule`, a run that rules.run_open calls open at the horizon reads open
    (D9); the live view leaves the flag off, so its closing and close-incomplete labels stay.

    1. Refusal (refused): *not launched*, with its reason.
    2. Abort: a marker shows *abort recorded*, without a process state; a report and verdict beside it stay visible
       as history, and the run earns no phase credit.
    3. Close: report.md and a readable meta.json naming this run show *closed*, then the verdict (awaiting one, the
       verdict, or unknown at the cutoff); an incomplete pair shows *close incomplete*; neither file and no marker
       shows *open*.
    Slugs: absent (not started by the cutoff: not shown), not-launched, abort-recorded, closed-awaiting-verdict,
    closed-<verdict in lower case> (closed-pass, closed-fail), closed-verdict-unknown, close-incomplete, open, unknown."""
    exists = f.exists
    if exists is None and (f.report is True or f.meta_file is True or f.aborted is True):
        exists = True                     # a record placed before the cutoff shows that the run had started
    if exists is False:
        return "absent", "not started by the cutoff", ""
    r1 = refused(f)
    if r1 is True:
        by_report = and3(f.not_run, f.report, f.aborted) is True
        return "not-launched", "not launched", f.refusal if by_report else (f.did_not_start or "")
    unsure = []
    if exists is None:
        unsure.append("whether the run had started")
    if r1 is None:
        unsure.append("whether it was refused before it started")
    if f.aborted is None:
        unsure.append("whether the abort marker was written")
    if unsure:
        return "unknown", "unknown at the cutoff", "; ".join(unsure) + " is unknown"
    if f.aborted is True:
        return ("abort-recorded", "abort recorded",
                "the marker does not show that the worker stopped; a report or verdict beside it is history and earns "
                "no phase credit")
    if open_by_rule and f.open_run is True:
        detail = ("neither report.md nor meta.json, and no abort marker"
                  if f.report is False and f.meta_file is False
                  else "the run has not closed with both report.md and meta.json (rules.run_open, D9)")
        return "open", "open", detail
    if f.report is True and f.meta_file is True and f.meta_ok:
        if f.verdict is True:
            slug = "closed-" + (re.sub(r"[^a-z]+", "-", f.verdict_value.lower()).strip("-") or "verdict")
            return slug, "closed, " + f.verdict_value + (" (%s)" % f.cause if f.cause else ""), ""
        if f.verdict is False:
            return "closed-awaiting-verdict", "closed, awaiting a verdict", ""
        return ("closed-verdict-unknown", "closed, verdict at the cutoff unknown",
                "a later verdict_at does not show that no verdict was in force at the cutoff")
    if f.report is False and f.meta_file is False:
        return "open", "open", "neither report.md nor meta.json, and no abort marker"
    if f.report is None or f.meta_file is None:
        return "unknown", "unknown at the cutoff", "whether the run had closed by the cutoff is unknown"
    missing = []
    if f.not_run and f.report is True:      # rule 1 needs the marker; versions before 3.3.0 refused without one
        missing.append("report.md is a NOT RUN refusal without an aborted marker (Concord 3.3.0 writes one; earlier "
                       "versions did not)")
    if f.report is not True:
        missing.append("report.md is missing")
    if f.meta_file is not True:
        missing.append("meta.json is missing")
    elif not f.meta_ok:
        missing.append("meta.json cannot be read or names another run")
    return "close-incomplete", "close incomplete", "; ".join(missing)


def kind_of(run_id: str) -> str:
    """"dry", "lint" or "review" for the folders concord.py's counted_run leaves out by name, else "phase"."""
    name = run_id.split("-", 2)[-1]
    return next((k for k in ("dry", "lint", "review") if name.startswith(k + "-")), "phase")


def counted_at(kind: str, f: RunAtCutoff) -> Optional[bool]:
    """Whether the run counts as one of its plan's phase runs at the cutoff (rules.counted_run under the view's
    three-valued placement): a phase run with no abort marker placed before the cutoff. A dry run, lint or review
    never counts; a refusal that did not write a marker counts as the dispatcher counts it."""
    if kind != "phase":
        return False
    return not3(f.aborted)


def pr_review_state(folder: RunFolder, cutoff: float, horizon: float) -> Tuple[str, str, str]:
    """(slug, label, verdict) of a PR-gate folder at the cutoff. A PR review is no run, so rules 1 to 3 do not apply:
    Concord's PR gate writes meta.json (kind "pr-review", run_id the folder's name, the reviews) and adds the gate's
    verdict with verdict_at once one is given; a report.md or state.json is no part of that record. The folder holds
    no time of its own, so before the horizon it is known only through a verdict placed at or before the cutoff.
    Slugs: pr-verdict (label "PR verdict <V>", with its cause), pr-no-verdict, pr-unreadable, unknown."""
    meta = folder.meta if isinstance(folder.meta, dict) and folder.meta.get("run_id") == folder.run_id else None
    value = meta.get("verdict") if meta is not None else None
    value = value if isinstance(value, str) and value else None
    if value is not None and placed_at(num(meta.get("verdict_at")), cutoff, horizon) is True:
        cause = meta.get("cause")
        return ("pr-verdict", "PR verdict " + value + (" (%s)" % cause if isinstance(cause, str) and cause else ""),
                value)
    if value is not None:
        return "unknown", "unknown at the cutoff: the PR verdict on record is not placed before it", ""
    if min(cutoff, horizon) < horizon:
        return "unknown", "unknown at the cutoff: a PR-gate folder holds no time of its own", ""
    if meta is None:
        return "pr-unreadable", "meta.json cannot be read or names another folder", ""
    return "pr-no-verdict", "no PR verdict recorded", ""


def pr_evaluation_state(rec: Records, folder: RunFolder, cutoff: float, horizon: float) -> Tuple[str, str, str]:
    """(slug, label, word) of a PR-gate folder from its PR's recorded evaluations. The newest evaluation placed at the
    cutoff is shown as "REVIEWED at <tier> for head <8 hex>" (or its printed headline), and is current unless a later
    review record of the PR names another head (then stale). A PR with no evaluation on record at the cutoff, and
    before the horizon a folder with no review of it placed at the cutoff (the folder holds no time of its own),
    keeps pr_review_state's reading; an evaluation whose time cannot be placed reads unknown."""
    meta = folder.meta if isinstance(folder.meta, dict) and folder.meta.get("run_id") == folder.run_id else None
    pr = meta.get("pr") if meta is not None else None
    if not isinstance(pr, int) or isinstance(pr, bool):
        return pr_review_state(folder, cutoff, horizon)
    slug_meta = meta.get("slug") if isinstance(meta.get("slug"), str) else ""
    evaluations = records.pr_evaluations(rec.root, pr, slug_meta)
    reviews = meta.get("reviews") if isinstance(meta.get("reviews"), list) else []
    if not evaluations or (min(cutoff, horizon) < horizon and not any(
            isinstance(r, dict) and placed_at(_epoch(r.get("at")), cutoff, horizon) is True for r in reviews)):
        return pr_review_state(folder, cutoff, horizon)
    places = [placed_at(_epoch(ev.get("at")), cutoff, horizon) for ev in evaluations]
    placed = [ev for ev, p in zip(evaluations, places) if p is True]
    if not placed:
        if None in places:
            return "unknown", "unknown at the cutoff: the PR evaluation on record is not placed before it", ""
        return pr_review_state(folder, cutoff, horizon)
    ev = placed[-1]
    word = ev.get("word") if isinstance(ev.get("word"), str) else ""
    head = ev.get("head") if isinstance(ev.get("head"), str) else ""
    tier = ev.get("tier") if isinstance(ev.get("tier"), str) and ev.get("tier") else "?"
    line = ev.get("line") if isinstance(ev.get("line"), str) and ev.get("line") else (word or "unknown")
    label = "REVIEWED at %s for head %s" % (tier, head[:8]) if word == "REVIEWED" else line
    at = _epoch(ev.get("at"))
    stale = False
    for other in rec.pr_folders:
        m = other.meta if isinstance(other.meta, dict) and other.meta.get("run_id") == other.run_id else None
        if m is None or m.get("pr") != pr or str(m.get("slug") or "").lower() != slug_meta.lower():
            continue
        if m.get("head") == head:
            continue
        for review in m.get("reviews") or []:
            review_at = _epoch(review.get("at")) if isinstance(review, dict) else None
            if review_at is not None and at is not None and review_at > at \
                    and placed_at(review_at, cutoff, horizon) is True:
                stale = True
    return ("stale" if stale else "current"), label, word


STATE_TONE = {"not-launched": "red", "closed-fail": "red", "close-incomplete": "red", "closed-pass": "green",
              "closed-awaiting-verdict": "amber"}      # every other state: "neutral"


# ---------- model: the projection ----------

@dataclass
class Fact:
    """One fact on a page: its value and the record it comes from (or lacks)."""
    name: str                 # the data-fact key, e.g. "executor_cost"
    label: str                # the visible label, e.g. "Executor cost"
    value: str                # the visible value; it starts with "unknown" when it cannot be placed or read
    source: str               # absolute path of the existing record file the value comes from, or that lacks it
    field: str = ""           # the JSON key, heading or line of that file
    when: str = ""            # how it is placed, plain text, or "" when it needs no time
    observed: bool = False    # live view: the page says when the value was observed (fact_html)
    elapsed: Optional[Tuple[float, Optional[float]]] = None   # live view: (started, estimated minutes) of a running
                                                              # phase; fact_html shows the elapsed time at render


@dataclass
class RunView:
    run_id: str
    anchor: str               # the element id: anchor_id("run-", run_id)
    kind: str                 # "phase", "dry", "lint" or "review" (kind_of)
    phase_run: Optional[bool]  # counts as a phase run at the cutoff (counted_at); None unknown
    phase: Optional[str]      # the start state's phase as text ("1", "2.1"), None when not recorded
    slug: str                 # run_state's slug
    label: str
    detail: str
    tone: str                 # "red", "amber", "green" or "neutral"
    started: Optional[float]
    verdict: str              # the verdict in force at the cutoff ("" when none or unknown)
    facts: List[Fact] = field(default_factory=list)
    report_excerpt: str = ""  # each excerpt is "" when it is not known at the cutoff
    prompt_excerpt: str = ""
    output_excerpt: str = ""
    provisional: Optional[bool] = None   # live view: rule 5 within its grace period; None in the static view
    acceptance: Optional[Tuple[dict, list, list]] = None  # (record, results, nothing-ran flags) for loop_of


def run_view(run: RunFolder, f: RunAtCutoff) -> RunView:
    """The run as its session page shows it at the cutoff: its state and every fact the cutoff lets it show, each
    with its source record; a value that cannot be placed at or before the cutoff, or is not recorded, starts with
    "unknown". Excerpts show only once the record they quote is placed before the cutoff."""
    slug, label, detail = run_state(f, open_by_rule=True)
    state = run.state if isinstance(run.state, dict) else {}
    meta = run.meta if f.meta_ok and isinstance(run.meta, dict) else {}
    kind = kind_of(run.run_id)
    facts = []

    def src(*names):
        for name in names:
            if name in run.files:
                return run.files[name]
        return run.files[sorted(run.files)[0]] if run.files else run.path

    def add(name, label_, value, names, key="", when=""):
        facts.append(Fact(name, label_, value, src(*names), key, when))

    if slug == "not-launched":
        state_src = ("report.md",) if detail and detail == f.refusal else ("output.log",)
    else:
        state_src = {"abort-recorded": ("aborted",), "open": ("state.json",),
                     "close-incomplete": ("meta.json", "report.md")}.get(slug, ("meta.json", "report.md", "state.json"))
    add("state", "State", label + (": " + detail if detail else ""), state_src, "", "; ".join(f.notes))
    add("started", "Started", fmt_time(f.started) if f.started is not None else
        "unknown: the start state records no start time", ("state.json",), "started")
    add("session", "Session", "unknown: Concord 3.3.0 records no session for a run", ("state.json",), "session")
    add("parent", "Parent", "unknown: no parent run or session is recorded", ("state.json",), "parent")
    phase = state.get("phase")
    phase = str(phase) if isinstance(phase, (int, str)) and not isinstance(phase, bool) and str(phase) else None
    add("phase", "Phase", phase or "unknown: the start state records no phase", ("state.json",), "phase")
    name, model = state.get("name"), state.get("model")
    if isinstance(name, str) and name:
        executor = name + (" (%s)" % model if isinstance(model, str) and model and model != name else "")
    else:
        executor = "unknown: the start state names no executor"
    add("executor", "Executor", executor, ("state.json",), "name")
    repo = state.get("repo")
    add("location", "Location", repo if isinstance(repo, str) and repo else
        "unknown: the start state names no checkout", ("state.json",), "repo")
    rev, rev_hash = state.get("revision"), state.get("revision_hash")
    if isinstance(rev_hash, str) and rev_hash:
        revision = ("revision %s (%s)" % (int(num(rev)), rev_hash)) if num(rev) is not None else rev_hash
    else:
        revision = "unknown: the start state records no plan revision (Concord 3.0.x)"
    add("revision", "Plan revision", revision, ("state.json",), "revision_hash")

    if f.verdict is True:
        verdict = rules.verdict_word({"verdict": f.verdict_value, "forced": bool(meta.get("verdict_forced")),
                                      "cause": f.cause})
        given = num(meta.get("verdict_at"))
        verdict_when = "given at %s" % fmt_time(given) if given is not None else ""
    elif f.verdict is False:
        verdict, verdict_when = "none recorded at the cutoff", ""
    elif not f.meta_ok:
        verdict, verdict_when = "unknown: meta.json cannot be read or names another run", ""
    else:
        verdict, verdict_when = "unknown at the cutoff: the verdict on record is not placed before it", ""
    add("verdict", "Verdict", verdict, ("meta.json", "state.json"), "verdict", verdict_when)
    note = meta.get("verdict_note") if f.verdict is True else None
    if isinstance(note, str) and note.strip():
        add("verdict_note", "Verdict note", note.strip(), ("meta.json",), "verdict_note")

    def usage_value(key, shown):
        if f.usage is True:
            if key not in meta:
                return "unknown: this closing record has no %s field (Concord 3.0.x)" % key
            value = num(meta.get(key))
            return shown(value) if value is not None else "unknown: not recorded"
        if f.usage is None:
            return "unknown at the cutoff: the close is not placed before it"
        if f.meta_file is True:
            return "unknown: meta.json cannot be read or names another run"
        return "unknown: the run had not closed by the cutoff"

    add("executor_cost", "Executor cost", usage_value("executor_cost", lambda v: "$" + format(v, ".6g")),
        ("meta.json", "state.json"), "executor_cost")
    add("executor_tokens", "Executor tokens", usage_value("executor_tokens", lambda v: str(int(v))),
        ("meta.json", "state.json"), "executor_tokens")
    if f.frontier is True:
        frontier = str(int(num(meta.get("frontier_tokens"))))
    elif f.frontier is None:
        frontier = "unknown at the cutoff: frontier tokens are written with a verdict not placed before it"
    else:
        frontier = "none recorded at the cutoff"
    add("frontier_tokens", "Frontier tokens", frontier, ("meta.json", "state.json"), "frontier_tokens")

    exists = f.exists is True or slug not in ("unknown", "absent")
    closed = f.report is True or f.meta_file is True
    acceptance = None
    if f.meta_ok and isinstance(run.meta, dict):
        if f.verdict is True and "verdict_after_rc" in run.meta:     # the results the verdict judged, if any
            if run.meta.get("verdict_after_rc"):
                acceptance = (run.meta, list(run.meta.get("verdict_after_rc") or []),
                              list(run.meta.get("verdict_after_nothing_ran") or []))
        elif f.meta_file is True and run.meta.get("acceptance_after_rc"):
            acceptance = (run.meta, list(run.meta.get("acceptance_after_rc") or []),
                          list(run.meta.get("acceptance_after_nothing_ran") or []))
    return RunView(run_id=run.run_id, anchor=anchor_id("run-", run.run_id), kind=kind, phase_run=counted_at(kind, f),
                   phase=phase, slug=slug, label=label, detail=detail, tone=STATE_TONE.get(slug, "neutral"),
                   started=f.started, verdict=f.verdict_value if f.verdict is True else "", facts=facts,
                   report_excerpt=run.report_text if f.report is True else "",
                   prompt_excerpt=run.prompt_head if exists else "",
                   output_excerpt=run.output_tail if closed or f.at_horizon else "", acceptance=acceptance)


def _at_rev(state: dict) -> dict:
    """The start state as rules.superseded reads it: an instruction_rev that is no int (missing, or hand-edited) is
    revision 0, as the dispatcher's `or 0` reads a missing one."""
    return state if isinstance(state.get("instruction_rev"), int) else dict(state, instruction_rev=0)


def _derived(decisions: List[dict], aids) -> Dict[str, dict]:
    """rules.derive over the decision records `decisions` for the assignment ids `aids` (non-str ids dropped); an
    `affected` that is no list (a hand-edited record) reads as an empty one, so such a record stops nothing."""
    return rules.derive({aid: {} for aid in aids if isinstance(aid, str) and aid},
                        [x if isinstance(x.get("affected"), list) else dict(x, affected=[]) for x in decisions])


def phase_state(root: str, key: str, approved: str, rev_n: Optional[int],
                runs: List[Tuple[RunFolder, RunAtCutoff]], gov: Dict[str, dict]) -> str:
    """The dispatcher's word for phase `key` of the approved text at the cutoff: rules.phase_states over its run
    records placed at the cutoff, with `gov` (_derived over the task's decisions placed at the cutoff) as its
    governance. The newest counted run decides, a superseded run that ended without a verdict is history, and a
    deciding run that is superseded and has its verdict makes the phase SUPERSEDED; a newer run whose counted status
    is unknown, or a deciding record that cannot be placed (its start, verdict or closing record is unknown), makes
    the state `unknown`. With no counted run the phase is NOT RUN. A PASS deciding run without a phase.md (a
    hand-made record) has no phase text to compare, so its recorded verdict stands."""
    last, unknown = None, False
    ordered = sorted(((run, f) for run, f in runs
                      if isinstance(run.state, dict) and str(run.state.get("phase")) == key),
                     key=lambda p: _run_order(p[1].started, p[0].run_id))
    for run, f in ordered:
        counted = counted_at(kind_of(run.run_id), f)
        if counted is None:
            unknown = True
        elif counted and not (f.meta_file is True and f.verdict is False and rules.superseded(_at_rev(run.state), gov)):
            last, unknown = (run, f), False
    if unknown:
        return "unknown"
    if last is None:
        return "NOT RUN"
    run, f = last
    if f.exists is not True:
        return "unknown"
    if f.verdict is True and rules.superseded(_at_rev(run.state), gov):
        return "SUPERSEDED"
    if (f.open_run is True or (f.report is not None and f.meta_file is not None
                               and not (f.report is True and f.meta_file is True))):
        return "OPEN"               # D9: a run is open until both records are on file
    if f.report is None or f.meta_file is None:
        return "unknown"
    if not f.meta_ok or f.verdict is None:
        return "unknown"
    if f.verdict is False:
        return "NO VERDICT"
    if not isinstance(run.meta, dict):
        return "unknown"
    if not os.path.isfile(os.path.join(run.path, "phase.md")):
        return f.verdict_value or "unknown"
    states = rules.phase_states(Path(root), approved, rev_n, [(run.state, run.meta)], gov)
    return next((word for number, (word, _detail) in states.items() if str(number) == key), "unknown")


@dataclass
class Item:
    item_id: str              # "fail-<run id>" or "drift-block"
    kind: str                 # "fail" or "drift-block"
    title: str
    open: bool
    resolved_by: str = ""     # the run id of the passing retry that resolved it ("" while open)
    run_id: str = ""          # the failed run ("" for a DRIFT BLOCK)
    facts: List[Fact] = field(default_factory=list)


@dataclass
class PhaseView:
    key: str                  # the phase number as written: "1", "2.1"
    title: str                # the heading text after the number, separators stripped
    after: List[str]          # the phase numbers its After: line waits for
    planned: Dict[str, str]   # {"Executor", "Risk", "Size", "Files", "Follow-through"}: as the dispatcher reads them
    runs: List[str] = field(default_factory=list)   # anchors of its phase runs at the cutoff, oldest first
    status: str = "no phase run"                    # the label of its newest phase run, or "no phase run"
    state: str = "NOT RUN"                          # rules.phase_states' word at the cutoff, or "unknown"
    facts: List[Fact] = field(default_factory=list)  # live view: elapsed time and usage; empty in the static view


@dataclass
class TaskView:
    task_id: str              # the ticket id (16 hex), sha16 of a 3.0.x key, or "unmatched"
    key: str                  # the ticket key: "<checkout id>::<plan>", (3.0.x) "<checkout path>::<plan>", or ""
    key_kind: str             # "ticket", "3.0.x" or "unmatched"
    plan: str
    checkout: str
    title: str                # the plan's title, else the plan path
    state: str                # "open", "closed", or "unknown" when no record places the task at the cutoff
    facts: List[Fact] = field(default_factory=list)
    mandate_source: str = ""  # absolute path of the plan text the phases come from, "" when none is known
    phases: List[PhaseView] = field(default_factory=list)
    split: str = "missing"    # "table", "none", or "missing" when no plan text is known at the cutoff
    split_children: List[str] = field(default_factory=list)
    runs: List[RunView] = field(default_factory=list)   # its runs started by the cutoff, oldest first
    items: List[Item] = field(default_factory=list)
    gaps: List[str] = field(default_factory=list)       # what its records cannot show, plain text
    latest: Optional[float] = None                      # its last observation at or before the cutoff (step 4)


@dataclass
class Projection:
    asked: float              # the cutoff asked for (--at, else the time of the view)
    cutoff: float             # the effective cutoff (cutoff_of)
    horizon: float            # horizon_of
    moved: bool
    records: Records
    tasks: List[TaskView] = field(default_factory=list)
    pr_reviews: List[RunView] = field(default_factory=list)
    gaps: List[Tuple[str, str]] = field(default_factory=list)   # [(slug, text)] named on the inbox


def _file(*paths: str) -> str:
    """The first of `paths` that names an existing file ("" when none does)."""
    return next((p for p in paths if p and os.path.isfile(p)), "")


def _whole(value: float) -> str:
    """A JSON number as whole-number text; as it is when it has none (inf, nan)."""
    try:
        return str(int(value))
    except (OverflowError, ValueError):
        return str(value)


def _run_order(started: Optional[float], run_id: str):
    """The sort key of a run: oldest first, a missing start last, then the run id."""
    return (started is None, started if started is not None else 0.0, run_id)


def plan_title(text: str) -> str:
    """The plan's title: the text after "Plan:" on its first `# Plan: ...` line, else its first level-one heading
    (`# ...`), stripped; "" when it has neither."""
    text = text or ""
    found = re.search(r"^#[ \t]+Plan:[ \t]*(\S.*?)[ \t]*$", text, re.M)
    if found is None:
        found = re.search(r"^#[ \t]+(\S.*?)[ \t]*$", text, re.M)
    return found.group(1).strip() if found else ""


def parse_phases(text: str) -> List[PhaseView]:
    """The phases of a plan text, in order, read through concordlib.plan: one PhaseView per phase span, with a heading
    inside a closed code fence skipped, the first of duplicate keys taken and the span ending where the dispatcher ends
    it. key is the phase number as a string; title the rest of the heading line after the number with leading spaces,
    "-", "–", "—" and ":" stripped. planned holds Executor, Risk, Size, Files and Follow-through when the phase names
    them: Executor from plan.parse_executor, Files and Follow-through from plan.parse_scope joined with ", ", Risk from
    plan.parse_word and Size from the inline value of plan.field_block. after: the phase numbers plan.est_after reads
    from the first After value, deduplicated in order and written as strings."""
    text = text or ""
    phases, seen = [], set()
    for key, start, end in plan.phase_spans(text):
        if key in seen:
            continue
        seen.add(key)
        phase_text = text[start:end]
        heading = phase_text.split("\n", 1)[0]
        title = heading[plan.PHASE_HEAD.match(heading).end(2):].lstrip(" \t-–—:").strip()
        planned = {}
        executor = plan.parse_executor(phase_text)
        if executor:
            planned["Executor"] = executor
        own, follow = plan.parse_scope(phase_text)
        if own:
            planned["Files"] = ", ".join(own)
        if follow:
            planned["Follow-through"] = ", ".join(follow)
        risk_inline, risk_body = plan.field_block(phase_text, "Risk")
        if risk_inline or risk_body:
            planned["Risk"] = plan.parse_word(phase_text, "Risk", ("low", "medium", "high"), "medium")
        size_inline, _body = plan.field_block(phase_text, "Size")
        if size_inline:
            planned["Size"] = size_inline
        after = []
        for number, _reason in plan.est_after(phase_text)[0]:
            number = str(number)
            if number not in after:
                after.append(number)
        phases.append(PhaseView(key=str(key), title=title, after=after, planned=planned))
    return phases


def parse_split(text: str) -> Optional[List[str]]:
    """The children a plan's split table names, or None when the plan has no split table. The table is the first run
    of lines starting with "|" after the first SPLIT_HEAD line (blank lines before it allowed), ending at the first
    line that does not start with "|". Its first row is the header, and a row whose cells hold only "-", ":" and
    spaces is the separator; every other row names a child in its first cell, stripped of spaces, "`" and "*".
    Empty names are skipped; no names at all: None."""
    text = text or ""
    head = SPLIT_HEAD.search(text)
    if head is None:
        return None
    rows = []
    for line in text[head.end():].splitlines():
        if line.startswith("|"):
            rows.append(line)
        elif rows or line.strip():
            break               # the table ends here, or something other than a blank line comes before it
    children = []
    for row in rows[1:]:        # the first row is the header
        cells = row.split("|")[1:]
        if all(set(cell) <= set("-: \t") for cell in cells):
            continue            # the separator row
        name = cells[0].strip(" \t`*")
        if name:
            children.append(name)
    return children or None


def project(records: Records, asked: float, now: float, cids: Optional[Dict[str, Optional[str]]] = None) -> Projection:
    """The projection of `records` at the cutoff `asked` (epoch seconds); `now` is the time of the view, taken once.
    cids: an optional {checkout path: checkout id or None} dict that keeps read_checkout_id results across calls (the
    live view passes one per server, so a checkout id that appears while it runs is read after a restart); None
    gives a new dict per call.
    live = not records.snapshot: only live records may read a checkout (read_checkout_id, the plan file). Steps:

    1. horizon = horizon_of(records, now); cutoff, moved = cutoff_of(asked, horizon).
    2. Tickets. Every drift["tickets"] entry (a dict, keyed by a TICKET_ID string) is a task: task_id the id, key
       entry["key"], key_kind "ticket", plan entry["plan"], checkout entry["checkout"]. Every 3.0.x entry (a drift key
       not in DRIFT_KEYS whose value is a dict with a str "plan"; the key is the checkout path) is a task too: when
       live and read_checkout_id(path) gives an id, it is the ticket sha16(id + "::" + plan) (key id + "::" + plan,
       key_kind "ticket"; when that ticket already exists, the 3.0.x entry is left out), else task_id sha16(legacy
       key) with the legacy key path + "::" + plan and key_kind "3.0.x".
    3. Runs. Each run's task: its start state's "ticket" when that is a TICKET_ID string; else, when the state holds
       str "repo" and "plan": when live, the ticket sha16(read_checkout_id(repo) + "::" + plan) if that id can be read
       (cache it per repo), else the 3.0.x task of the legacy key repo + "::" + plan; else the task "unmatched" (key
       "", key_kind "unmatched", title "Runs whose start state names no ticket"). A run naming a task that step 2 did
       not make creates it (plan and checkout from the state, title the plan path, key "" for a ticket id) with the
       gap "drift.json holds no entry for this ticket (Concord removes a ticket whose checkout folder is gone)" for a
       ticket id. f = place_run(run, cutoff, horizon); the run is left out when run_state(f) gives "absent", else
       run_view(run, f) is its RunView.
    4. A task exists at the cutoff when exists_at(times, cutoff, horizon) is True, where times are num() of its
       revisions' "at", of the entry's "last" and "closed", of its closure times (step 5), and the "started" of each
       of its runs (RunFolder state, kept or not). A task whose existence is unknown (None) is listed with the state
       "unknown" and a gap saying why; only False would leave it out, and exists_at never proves absence. latest (the
       last observation on the inbox) is the newest of those times, of its runs' verdict_at (verdict in force) and of
       their abort markers' times (marker placed), at or before the cutoff (None when none is).
    5. Closure: the values of entry["closed"], drift["reports"][checkout + "::" + plan] (for a ticket also with
       os.path.realpath(checkout) when live), and drift["reports"][plan] (3.0.3 closed a plan in every checkout). The
       task is "closed" when placed_at(num(value), cutoff, horizon) is True for any present value, else "open". A test
       report file in records.reports whose name ends with "-" + task_id[:8] + ".md" is the fact "test_report" (its
       file name, source that file) once placed_at(num(entry["closed"])) is True: --report writes it with the closure.
    6. Mandate: the newest revision whose placed_at(num(at)) is True gives the plan text when its plan read exists in
       records.plan_reads (fact "revision": "revision N (HASH), approved at TIME", source the plan read); an older
       revision's text never stands in, and a missing plan read is named among the task's gaps. Else, when
       placed_at(None) is True: the snapshot's plan file for the task (records.snapshot_plans[task_id]) or, when live,
       os.path.join(checkout, plan) if that file exists (fact "mandate": "the plan file, read at the horizon", source
       the file). Read it as UTF-8 text (errors="replace"); mandate_source is its path. title = plan_title(text) or
       the plan path.
    7. Phases: parse_phases(text); each phase's runs are the anchors of the task's RunViews with phase_run True and
       phase == key, oldest first, and status the label of the newest of them. Split: parse_split(text) gives
       "table" and its children; a text without a table gives "none"; no text gives "missing" (a child is never
       invented).
    8. Items. A FAIL: a RunView with phase_run True and verdict "FAIL" gives Item("fail-" + run_id, "fail", title
       "Phase P: <its verdict fact's value>", run_id=run_id) with its verdict, verdict note and state facts; it is
       resolved (open False, resolved_by) by a RunView of the same task and phase, started later, with phase_run True
       and verdict "PASS". A DRIFT BLOCK: entry["level"] == "BLOCK" with placed_at(num(entry["last"])) True gives
       Item("drift-block", "drift-block", "DRIFT BLOCK", True) with the fact "drift" (the level and the check time,
       source drift.json); no record lifts it, so it stays open on a closed task, beside the closure. Items are
       listed in the order of their runs (oldest first), the DRIFT BLOCK last.
    9. Task facts, each with its source (drift.json for drift fields, else the newest run's state.json): "key",
       "plan", "checkout", "state" (open, or closed with the closure time), "estimate" (entry["estimate"], for a
       3.0.x task drift["estimates"][plan], in minutes, known only when placed_at(None) is True), "drift" (level and
       check time when placed_at(num(last)) is True, else a value starting "unknown"), "test_report", and the
       mandate's "revision" or "mandate" fact. A fact without a value starts with "unknown".
    10. PR reviews: every PR-gate folder as pr_review_state gives it at the cutoff (a PR review is no run: no run
       state, no phase credit; a folder with no time of its own is never shown as absent).
    11. Gaps on the inbox: ("verifier-rejections", "Concord 3.3.0 records no verifier rejection: --plan-verdict
       REVISE records nothing, so a rejected plan shows no item here."), ("sessions", "Concord 3.3.0 records no
       session and no parent for a run, so each task's runs sit on one session page, unknown."), and
       ("record-problems", the problems joined with "; ") when records.problems is not empty.
    Order: tasks open first, then by latest (newest first, None last), then task_id; runs and PR reviews by
    (started, run_id) with a missing start last. Every list and dict is built in a fixed order, so the same records
    and cutoff give the same projection."""
    live = not records.snapshot
    horizon = horizon_of(records, now)
    cutoff, moved = cutoff_of(asked, horizon)
    drift = records.drift if isinstance(records.drift, dict) else {}

    def drift_dict(key):
        return drift[key] if isinstance(drift.get(key), dict) else {}

    cids = {} if cids is None else cids

    def checkout_id(path):
        if path not in cids:
            cids[path] = read_checkout_id(path)
        return cids[path]

    drafts = {}

    def make(task_id, key, kind, plan, checkout, entry=None, legacy=False, gaps=()):
        gaps = list(gaps)
        if kind == "3.0.x":             # Q1: the page says when a task is grouped under the 3.0.x key
            gaps.append("Grouped under the Concord 3.0.x key %s: its records name no ticket, and no checkout id can be "
                        "read for %s (the checkout is gone, its concord-id is missing, or this is a records copy)."
                        % (key, checkout or "its checkout"))
        drafts[task_id] = {"id": task_id, "key": key, "kind": kind, "plan": plan, "checkout": checkout,
                           "entry": entry if entry is not None else {}, "from_drift": entry is not None,
                           "legacy": legacy, "gaps": gaps, "runs": [],
                           "title": "Runs whose start state names no ticket" if kind == "unmatched" else plan}

    # 2. Tickets
    tickets = drift_dict("tickets")
    for task_id in sorted(tickets):
        entry = tickets[task_id]
        if TICKET_ID.fullmatch(task_id) and isinstance(entry, dict):
            def text_of(k):
                return entry[k] if isinstance(entry.get(k), str) else ""

            make(task_id, text_of("key"), "ticket", text_of("plan"), text_of("checkout"), entry)
    for path in sorted(k for k in drift if k not in DRIFT_KEYS):
        entry = drift[path]
        if not isinstance(entry, dict) or not isinstance(entry.get("plan"), str):
            continue
        plan = entry["plan"]
        cid = checkout_id(path) if live else None
        if cid:
            task_id, key, kind = sha16(cid + "::" + plan), cid + "::" + plan, "ticket"
        else:
            task_id, key, kind = sha16(path + "::" + plan), path + "::" + plan, "3.0.x"
        if task_id not in drafts:
            make(task_id, key, kind, plan, path, entry, legacy=True)

    # 3. Runs
    no_entry = ("drift.json holds no entry for this ticket (Concord removes a ticket whose checkout folder is "
                "gone)")
    for run in records.runs:
        state = run.state if isinstance(run.state, dict) else {}
        ticket, repo, plan = state.get("ticket"), state.get("repo"), state.get("plan")
        plan_s = plan if isinstance(plan, str) else ""
        repo_s = repo if isinstance(repo, str) else ""
        if isinstance(ticket, str) and TICKET_ID.fullmatch(ticket):
            task_id = ticket
            if task_id not in drafts:
                make(task_id, "", "ticket", plan_s, repo_s, gaps=[no_entry])
        elif isinstance(repo, str) and isinstance(plan, str):
            cid = checkout_id(repo) if live else None
            if cid:
                task_id = sha16(cid + "::" + plan)
                if task_id not in drafts:
                    make(task_id, cid + "::" + plan, "ticket", plan, repo, gaps=[no_entry])
            else:
                task_id = sha16(repo + "::" + plan)
                if task_id not in drafts:
                    make(task_id, repo + "::" + plan, "3.0.x", plan, repo)
        else:
            task_id = "unmatched"
            if task_id not in drafts:
                make(task_id, "", "unmatched", "", "")
        drafts[task_id]["runs"].append((run, place_run(run, cutoff, horizon)))

    reports_drift = drift_dict("reports")
    estimates = drift_dict("estimates")
    placed_decisions = [x for x in read_decisions(records.root)
                        if placed_at(num(x.get("at")), cutoff, horizon) is True]
    built = []
    for task_id in sorted(drafts):
        d = drafts[task_id]
        entry, plan, checkout = d["entry"], d["plan"], d["checkout"]

        # 5. Closure (its times are part of step 4)
        closures = []
        if entry.get("closed") is not None:
            closures.append(entry["closed"])
        if d["kind"] != "unmatched":
            lookups = [checkout + "::" + plan]
            if d["kind"] == "ticket" and checkout and live:     # a snapshot never resolves a live path
                lookups.append(os.path.realpath(checkout) + "::" + plan)
            lookups.append(plan)
            for look in dict.fromkeys(lookups):
                if reports_drift.get(look) is not None:
                    closures.append(reports_drift[look])
        closure_times = [num(v) for v in closures]
        placed_closures = [t for v, t in zip(closures, closure_times) if placed_at(t, cutoff, horizon) is True]

        # 4. Existence at the cutoff
        revisions = entry.get("revisions") if isinstance(entry.get("revisions"), list) else []
        revisions = [r for r in revisions if isinstance(r, dict)]
        times = [num(r.get("at")) for r in revisions] + [num(entry.get("last")), num(entry.get("closed"))]
        times += closure_times + [f.started for _, f in d["runs"]]
        existence = exists_at(times, cutoff, horizon)
        if existence is False:
            continue
        if existence is None:
            d["gaps"].append("No record places this task at or before the cutoff, and Concord records no time when it "
                             "makes a ticket entry (an --estimate entry carries none), so whether the task existed "
                             "then is unknown.")
        observed = list(times)          # the last observation: also the verdicts and abort markers placed by then
        for run, f in d["runs"]:
            if f.verdict is True and isinstance(run.meta, dict):
                observed.append(num(run.meta.get("verdict_at")))
            if f.aborted is True:
                observed.append(run.aborted_at)
        latest = max((t for t in observed if t is not None and placed_at(t, cutoff, horizon) is True), default=None)

        # runs shown at the cutoff
        shown = []
        for run, f in d["runs"]:
            if run_state(f)[0] != "absent":
                shown.append((run_view(run, f), run))
        shown.sort(key=lambda p: _run_order(p[0].started, p[0].run_id))
        views = [rv for rv, _ in shown]
        newest = next((run for rv, run in reversed(shown) if rv.started is not None), None)
        if newest is None and shown:
            newest = shown[-1][1]
        if newest is None and d["runs"]:
            newest = sorted(d["runs"], key=lambda p: _run_order(p[1].started, p[0].run_id))[-1][0]
        state_src = _file(newest.files.get("state.json", "")) if newest is not None else ""
        entry_src = _file(records.drift_path if d["from_drift"] else "", state_src)

        # 6. Mandate
        text, mandate_source, mandate = None, "", None
        rev_n = None
        in_force = sorted(((i, r) for i, r in enumerate(revisions)
                           if placed_at(num(r.get("at")), cutoff, horizon) is True), reverse=True,
                          key=lambda p: (num(p[1].get("n")) if num(p[1].get("n")) is not None else float("-inf"),
                                         p[0]))
        if in_force:                    # the newest revision placed before the cutoff; no other revision stands in
            rev = in_force[0][1]
            digest, at, n = rev.get("hash"), num(rev.get("at")), num(rev.get("n"))
            rev_n = int(n) if n is not None else None
            named = "revision %s (%s), approved at %s" % (_whole(n) if n is not None else "unknown",
                                                          digest if isinstance(digest, str) else "no hash",
                                                          fmt_time(at))
            path = records.plan_reads.get(digest, "") if isinstance(digest, str) else ""
            got = _read_text(path) if path else None
            if got is not None:
                text, mandate_source = got, path
                mandate = Fact("revision", "Plan revision", named, mandate_source, "revisions")
            else:
                d["gaps"].append("The newest plan revision in force at the cutoff, %s, has no plan read, so its text "
                                 "is not on record." % named)
        if text is None and placed_at(None, cutoff, horizon) is True:
            path = records.snapshot_plans.get(task_id, "")
            if not path and live and checkout and plan:
                path = _file(os.path.join(checkout, plan))
            got = _read_text(path) if path else None
            if got is not None:
                text, mandate_source = got, path
                mandate = Fact("mandate", "Mandate", "the plan file, read at the horizon", path)
        if mandate is None:
            mandate = Fact("mandate", "Mandate", "unknown: no plan text is on record at the cutoff", entry_src)
        title = (plan_title(text) if text is not None else "") or d["title"]

        # 7. Phases and split
        phases, split, children = [], "missing", []
        if text is not None:
            gov = _derived([x for x in placed_decisions if x.get("task") == task_id],
                           {run.state.get("assignment") for run, _ in d["runs"] if isinstance(run.state, dict)})
            phases = parse_phases(text)
            for ph in phases:
                mine = [rv for rv in views if rv.phase_run is True and rv.phase == ph.key]
                ph.runs = [rv.anchor for rv in mine]
                if mine:
                    ph.status = mine[-1].label
                ph.state = phase_state(records.root, ph.key, text, rev_n, d["runs"], gov)
            table = parse_split(text)
            split, children = ("none", []) if table is None else ("table", table)

        # 8. Items
        items = []
        for rv in views:
            if rv.phase_run is True and rv.verdict == "FAIL":
                by_name = {f.name: f for f in rv.facts}
                verdict_fact = by_name.get("verdict")
                resolver = next((o for o in views if o.phase == rv.phase and o.phase_run is True
                                 and o.verdict == "PASS" and o.started is not None and rv.started is not None
                                 and o.started > rv.started), None)
                items.append(Item(item_id="fail-" + rv.run_id, kind="fail",
                                  title="Phase %s: %s" % (rv.phase or "unknown",
                                                          verdict_fact.value if verdict_fact else rv.verdict),
                                  open=resolver is None, resolved_by=resolver.run_id if resolver else "",
                                  run_id=rv.run_id,
                                  facts=[by_name[n] for n in ("verdict", "verdict_note", "state")
                                         if n in by_name and os.path.isfile(by_name[n].source)]))
        level = entry.get("level")
        if level == "BLOCK" and placed_at(num(entry.get("last")), cutoff, horizon) is True:
            checked = num(entry.get("last"))
            block = Fact("drift", "Drift", "level %s, checked at %s" % (level, fmt_time(checked)),
                         _file(records.drift_path), "level")
            items.append(Item(item_id="drift-block", kind="drift-block", title="DRIFT BLOCK", open=True,
                              facts=[block] if block.source else []))

        # 9. Task facts
        facts = []

        def add(name, label, value, source, key="", when=""):
            if source:
                facts.append(Fact(name, label, value, source, key, when))

        add("key", "Ticket key", d["key"] or "unknown: no ticket key is recorded", entry_src, "key")
        add("plan", "Plan", plan or "unknown: no plan path is recorded", entry_src, "plan")
        add("checkout", "Checkout", checkout or "unknown: no checkout is recorded", entry_src, "checkout")
        if placed_closures:
            known = [t for t in placed_closures if t is not None]
            add("state", "State", "closed at %s" % fmt_time(min(known)) if known
                else "closed (the closure time is not recorded)", _file(records.drift_path) or entry_src, "closed")
        elif existence is None:
            add("state", "State", "unknown at the cutoff: no record places the task at or before it", entry_src,
                "closed")
        else:
            unplaced = any(placed_at(t, cutoff, horizon) is None for t in closure_times)
            add("state", "State", "open", entry_src, "closed",
                "a closure on record is not placed at or before the cutoff" if unplaced else "")
        est_key = "estimates" if d["kind"] == "3.0.x" or d["legacy"] else "estimate"
        raw_est = estimates.get(plan) if est_key == "estimates" else entry.get("estimate")
        est = num(raw_est)
        if placed_at(None, cutoff, horizon) is not True:
            est_value = "unknown at the cutoff: the estimate is not placed before it"
        elif est is None:
            est_value = "unknown: no estimate is recorded"
        else:
            est_value = format(est, ".6g") + " minutes"
        add("estimate", "Estimate", est_value, _file(records.drift_path) if est_key == "estimates" else entry_src,
            est_key)
        last = num(entry.get("last"))
        if not d["from_drift"]:
            drift_value = "unknown: drift.json holds no entry for this task"
        elif placed_at(last, cutoff, horizon) is not True:
            drift_value = "unknown at the cutoff: the last drift check is not placed before it"
        elif isinstance(level, str) and level:
            drift_value = "level %s, checked at %s" % (level, fmt_time(last))
        else:
            drift_value = "unknown: no drift level is recorded"
        add("drift", "Drift", drift_value, entry_src, "last")
        report = next((n for n in records.reports if n.endswith("-" + task_id[:8] + ".md")), None)
        if report is not None and placed_at(num(entry.get("closed")), cutoff, horizon) is True:
            add("test_report", "Test report", report, records.reports[report])     # written with the closure
        elif report is not None:
            add("test_report", "Test report", "unknown at the cutoff: the test report on record is not placed before "
                "it", records.reports[report])
        else:
            add("test_report", "Test report", "unknown: no test report is on record", entry_src)
        if mandate.source:
            facts.append(mandate)

        built.append(TaskView(task_id=task_id, key=d["key"], key_kind=d["kind"], plan=plan, checkout=checkout,
                              title=title, facts=facts,
                              state="closed" if placed_closures else "unknown" if existence is None else "open",
                              mandate_source=mandate_source, phases=phases, split=split, split_children=children,
                              runs=views, items=items, gaps=d["gaps"], latest=latest))
    built.sort(key=lambda t: (t.state == "closed", t.latest is None, -(t.latest or 0.0), t.task_id))

    # 10. PR reviews
    reviews = []
    for folder in records.pr_folders:
        slug, label, value = pr_evaluation_state(records, folder, cutoff, horizon)
        reviews.append(RunView(run_id=folder.run_id, anchor=anchor_id("run-", folder.run_id), kind="pr-review",
                               phase_run=False, phase=None, slug=slug, label=label, detail="", tone="neutral",
                               started=None, verdict=value))
    reviews.sort(key=lambda rv: _run_order(rv.started, rv.run_id))

    # 11. Gaps
    gaps = [("verifier-rejections", "Concord 3.3.0 records no verifier rejection: --plan-verdict REVISE records "
                                    "nothing, so a rejected plan shows no item here."),
            ("sessions", "Concord 3.3.0 records no session and no parent for a run, so each task's runs sit on one "
                         "session page, unknown.")]
    if records.problems:
        gaps.append(("record-problems", "; ".join(records.problems)))
    return Projection(asked=asked, cutoff=cutoff, horizon=horizon, moved=moved, records=records, tasks=built,
                      pr_reviews=reviews, gaps=gaps)


# ---------- render: pages; record text is plain text ----------

CSP = "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
VOID = frozenset(("br", "hr", "input", "link", "meta", "wbr"))


class Raw(str):
    """Markup that is already safe: built by h(), page() or the helpers below, never from record text."""


def esc(text) -> str:
    """Record text as plain text: every character with a meaning in HTML is escaped, quotes included."""
    return html.escape("" if text is None else str(text), quote=True)


def h(tag: str, attrs: Optional[dict] = None, *children) -> Raw:
    """One element. `tag` and the attribute names are constants of this file; attribute values and string children
    are escaped, Raw children are kept, None is skipped. Every page element is built with this."""
    pairs = "".join(' %s="%s"' % (name, esc(value)) for name, value in (attrs or {}).items() if value is not None)
    if tag in VOID:
        return Raw("<%s%s>" % (tag, pairs))
    inner = "".join(c if isinstance(c, Raw) else esc(c) for c in children if c is not None)
    return Raw("<%s%s>%s</%s>" % (tag, pairs, inner, tag))


def join(*parts) -> Raw:
    """Raw parts side by side; strings are escaped, None is skipped."""
    return Raw("".join(p if isinstance(p, Raw) else esc(p) for p in parts if p is not None))


def anchor_id(prefix: str, ident: str) -> str:
    """An element id made of `prefix` and `ident`, with characters outside [A-Za-z0-9._-] as "_"."""
    return prefix + re.sub(r"[^A-Za-z0-9._-]", "_", ident)


def src_link(path: str, field_name: str = "") -> Raw:
    """The source link of a fact: a file:// URI of the record (percent-encoded), labeled with its file name and
    field."""
    label = os.path.basename(path.rstrip("/")) + (" · " + field_name if field_name else "")
    ctx = live_ctx()
    if ctx is None:
        return h("a", {"class": "src", "href": Path(os.path.abspath(path)).as_uri()}, label)
    key = ctx.evidence.get(os.path.abspath(path))
    if key:
        return h("a", {"class": "src", "href": "/evidence/%s/%s" % (ctx.task_id, key)}, label)
    return h("span", {"class": "src"}, label)


def fact_html(fact: Fact) -> Raw:
    """<div class="fact" data-fact=NAME>: the label, one value, the source link, then the placement."""
    ctx = live_ctx()
    if ctx is not None and fact.observed:
        when = h("span", {"class": "when"},
                 h("span", {"class": "observed", "data-observed": iso(ctx.observed)},
                   "observed at " + fmt_time(ctx.observed)),
                 ("; " + fact.when) if fact.when else None)
    else:
        when = h("span", {"class": "when"}, fact.when) if fact.when else None
    value = h("span", {"class": "v"}, fact.value)
    if ctx is not None and fact.elapsed is not None:
        started, estimate = fact.elapsed
        value = h("span", {"class": "v", "data-elapsed-since": format(started, ".3f"),
                           "data-estimate": "" if estimate is None else format(estimate, "g")},
                  elapsed_text(ctx.now - started, estimate))
    return h("div", {"class": "fact", "data-fact": fact.name},
             h("span", {"class": "k"}, fact.label), " ", value, " ",
             src_link(fact.source, fact.field), when)


def cutoff_banner(proj: Projection) -> Raw:
    """<p class="cutoff" data-cutoff=...>: the cutoff on every page. The horizon is named (data-horizon) for a
    snapshot or when the cutoff moved back to it; otherwise it is the time of this view, which a page of live records
    at a past cutoff never holds, so that the same records and cutoff give the same pages."""
    ctx = live_ctx()
    if ctx is not None:
        return live_banner(ctx)
    snap = proj.records.snapshot and proj.records.captured is not None
    attrs = {"class": "cutoff", "data-cutoff": iso(proj.cutoff)}
    if snap or proj.moved:
        attrs["data-horizon"] = iso(proj.horizon)
    if proj.moved:
        attrs["data-moved"] = "yes"
    text = ["Records as they stood at %s." % fmt_time(proj.cutoff)]
    if snap:
        text.append("The horizon is the snapshot's capture time, %s: a fact with no time of its own is known only "
                    "there." % fmt_time(proj.horizon))
    else:
        text.append("The horizon is the time of this view: a fact with no time of its own is known only there.")
    if proj.moved:
        text.append("The cutoff asked for, %s, is later than the horizon, so the view shows the horizon."
                    % fmt_time(proj.asked))
    return h("p", attrs, " ".join(text))


def page(title: str, depth: int, banner: Raw, body: Raw, wide: bool = False) -> str:
    """A whole page: language, viewport, the content security policy (scripts only from the page's own origin: the
    static view includes none, a live page only its context's script: /assets/live.js, or /assets/decide.js on
    the control page), the stylesheet at `depth` folders up, a skip link,
    the cutoff banner and the main landmark (class wide: the full window width, for the flow map and the board)."""
    rel = "../" * depth
    ctx = live_ctx()
    head = join(h("meta", {"charset": "utf-8"}),
                h("meta", {"name": "viewport", "content": "width=device-width, initial-scale=1"}),
                h("meta", {"http-equiv": "Content-Security-Policy", "content": CSP}),
                h("meta", {"name": "referrer", "content": "no-referrer"}),
                h("title", None, title), h("link", {"rel": "stylesheet", "href": rel + "assets/govern.css"}),
                h("script", {"src": ctx.script, "defer": "defer"}) if ctx is not None else None)
    attrs = None if ctx is None else {"data-version": str(ctx.version), "data-poll-ms": str(ctx.poll_ms)}
    body_el = h("body", attrs, h("a", {"class": "skip", "href": "#main"}, "Skip to content"), banner,
                h("main", {"id": "main", "class": "wide" if wide else None}, body))
    return "<!DOCTYPE html>\n" + h("html", {"lang": "en"}, h("head", None, head), body_el) + "\n"


GOVERN_CSS = """\
:root {
  color-scheme: light dark;
  --paper: #ffffff; --surface: #f8fafc; --ink: #111827; --muted: #475569; --line: #cbd5e1; --line-soft: #e2e8f0;
  --accent: #6d28d9; --red: #b91c1c; --red-soft: #fdecec; --amber: #b45309; --amber-soft: #fef3c7;
  --green: #0f766e; --green-soft: #ccfbf1; --neutral-soft: #eef2f6;
  --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  --mono: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, monospace;
}
@media (prefers-color-scheme: dark) {
  :root {
    --paper: #0d1117; --surface: #161b22; --ink: #e6edf3; --muted: #9198a1; --line: #30363d; --line-soft: #21262d;
    --accent: #a78bfa; --red: #f87171; --red-soft: #3b1219; --amber: #fbbf24; --amber-soft: #3a2a0a;
    --green: #2dd4bf; --green-soft: #0b2f2b; --neutral-soft: #1c2128;
  }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--paper); color: var(--ink); font: 16px/1.5 var(--sans); }
main { max-width: 62rem; margin: 0 auto; padding: 1rem 1.5rem 4rem; }
a { color: var(--accent); text-underline-offset: 2px; }
a:focus-visible, summary:focus-visible { outline: 3px solid var(--accent); outline-offset: 2px; border-radius: 3px; }
.skip { position: absolute; left: -9999px; top: 0; background: var(--paper); color: var(--ink); padding: .5rem 1rem; }
.skip:focus, .skip:focus-visible { left: 1rem; top: .5rem; z-index: 10; }
.cutoff { margin: 0; padding: .6rem 1.5rem; background: var(--surface); border-bottom: 1px solid var(--line);
  color: var(--muted); font-size: .9rem; }
.cutoff[data-moved="yes"] { background: var(--amber-soft); color: var(--ink); }
nav { margin: .5rem 0 0; font-size: .9rem; }
nav a + a { margin-left: 1rem; }
h1 { font-size: 1.6rem; line-height: 1.25; margin: 1.25rem 0 .75rem; }
h2 { font-size: 1.15rem; line-height: 1.3; margin: 2rem 0 .75rem; }
p, li, .fact, pre { overflow-wrap: anywhere; }
ul { padding-left: 1.25rem; }
ul.tasks, ul.items, ul.runs, ul.phases, ul.split-children { list-style: none; padding-left: 0; }
li.task { margin: 0 0 1rem; padding: .75rem 1rem; border: 1px solid var(--line); border-radius: 10px; }
li.task[data-state="closed"] { background: var(--surface); }
li.item { margin: .4rem 0 0; padding: .35rem .6rem; border-left: 4px solid var(--red); background: var(--red-soft);
  border-radius: 4px; }
.key, .state, .last, .muted { color: var(--muted); font-size: .9rem; }
article.item { margin: 1rem 0; padding: .75rem 1rem; border: 1px solid var(--line); border-left: 4px solid var(--red);
  border-radius: 10px; }
article.item[data-open="no"] { border-left-color: var(--green); }
li.phase { margin: 0 0 .75rem; padding: .6rem .9rem; border: 1px solid var(--line-soft); border-radius: 8px; }
li.phase .planned, li.phase .observed { padding: .2rem 0; }
li.phase .observed { border-top: 1px dashed var(--line); }
section.split[data-split="missing"] { color: var(--amber); }
article.run { margin: 1rem 0; padding: .75rem 1rem; border: 1px solid var(--line); border-left: 4px solid var(--line);
  border-radius: 10px; }
article.run[data-tone="red"] { border-left-color: var(--red); }
article.run[data-tone="amber"] { border-left-color: var(--amber); }
article.run[data-tone="green"] { border-left-color: var(--green); }
article.run h2 { margin: 0 0 .5rem; font-family: var(--mono); font-size: 1rem; }
.fact { display: grid; grid-template-columns: 11rem 1fr; gap: .1rem 1rem; padding: .35rem 0;
  border-top: 1px solid var(--line-soft); }
.fact .k { color: var(--muted); }
.fact .src, .fact .when { grid-column: 2; font-size: .8rem; color: var(--muted); }
details { margin: .5rem 0 0; }
summary { cursor: pointer; color: var(--muted); }
pre { font-family: var(--mono); font-size: .85rem; white-space: pre-wrap; background: var(--surface);
  padding: .75rem; border-radius: 8px; border: 1px solid var(--line-soft); }
li.gap { margin: .35rem 0; }
@media (max-width: 40rem) {
  main { padding: .75rem 1rem 3rem; }
  .cutoff { padding: .6rem 1rem; }
  .fact { grid-template-columns: 1fr; }
  .fact .src, .fact .when { grid-column: 1; }
}
"""
SESSION_PAGE = "sessions/unknown/index.html"
PLAN_FIELDS = ("Executor", "Risk", "Size", "Files", "Follow-through")


def _count(n: int, word: str) -> str:
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def _run_href(anchor: str) -> str:
    return SESSION_PAGE + "#" + anchor


def _folder_source(proj: Projection, run_id: str) -> str:
    """The record file a PR review links: its folder's meta.json (the PR gate's record), else the first file, else
    the folder."""
    for folder in proj.records.pr_folders:
        if folder.run_id == run_id:
            if "meta.json" in folder.files:
                return folder.files["meta.json"]
            return folder.files[sorted(folder.files)[0]] if folder.files else folder.path
    return proj.records.root


def _inbox_page(proj: Projection, decisions: Optional[List[dict]] = None) -> str:
    open_items = sum(1 for t in proj.tasks for i in t.items if i.open)
    tasks = []
    flows = {t.task_id: flow_model(proj, t, decisions) for t in proj.tasks}       # step A3: the board
    for t in sorted(proj.tasks, key=lambda t: (flows[t.task_id].needs == 0, not any(i.open for i in t.items))):
        href = "tasks/%s/index.html" % t.task_id
        fl = flows[t.task_id]
        mine = [h("li", {"class": "item", "data-item": i.item_id, "data-kind": i.kind},
                  h("a", {"href": href + "#" + anchor_id("item-", i.item_id)}, i.title))
                for i in t.items if i.open]
        last = ("last observation " + fmt_time(t.latest) if t.latest is not None
                else "no observation placed at or before the cutoff")
        running = sum(1 for n in fl.nodes if n.kind == "attempt" and n.state == "running")
        tone = ("needs" if fl.needs else "running" if running else "fail" if any(r[1] == "fail" for r in fl.rail)
                else "pass" if fl.phases and fl.done == fl.phases else "")
        about = " · ".join(x for x in (os.path.basename(t.plan) if t.plan else "", _usage(t.facts, ("task_cost",))) if x)
        tasks.append(h("li", {"class": "task", "data-task": t.task_id, "data-key": t.key, "data-state": t.state,
                             "data-needs": fl.needs, "data-tone": tone or None},
                       h("a", {"href": "tasks/%s/flow.html" % t.task_id, "class": "tkname"},
                         h("strong", None, t.title or t.task_id)),
                       h("span", {"class": "muted"}, about) if about else None,
                       rail_svg(fl.rail),
                       h("p", {"class": "tkstat"},
                         h("span", {"class": ("st " + tone) if tone else "st"}, "%d of %d phases passed" % (fl.done, fl.phases)
                           + (" · %d running" % running if running else "")),
                         h("span", {"class": "need"}, _count(fl.needs, "question") + " for you") if fl.needs else None),
                       h("p", {"class": "meta"}, h("span", {"class": "key"}, t.key), " · ",
                         h("span", {"class": "state"}, t.state), " · ",
                         h("span", {"class": "last", "data-last": iso(t.latest) if t.latest is not None else ""}, last)),
                       h("ul", {"class": "items"}, *mine) if mine else None))
    reviews = [h("li", {"class": "pr-review", "data-run": rv.run_id, "data-state": rv.slug},
                 rv.run_id, " ", h("span", {"class": "state"}, rv.label), " ",
                 src_link(_folder_source(proj, rv.run_id))) for rv in proj.pr_reviews]
    gaps = [h("li", {"class": "gap", "data-gap": slug}, text) for slug, text in proj.gaps]
    body = join(
        h("div", {"class": "titlerow"}, h("h1", None, "Open items"), live_badge()),
        h("p", {"class": "muted"}, "%s in %s. What waits on you comes first." % (_count(open_items, "open item"),
                                                                                  _count(len(proj.tasks), "task"))),
        h("h2", None, "Tasks"),
        h("ul", {"class": "tasks board"}, *tasks) if tasks else h("p", None, "No task is on record at the cutoff."),
        h("h2", None, "PR reviews"),
        h("ul", {"class": "reviews"}, *reviews) if reviews else h("p", None, "No PR review is on record at the cutoff."),
        h("h2", None, "What the records cannot show"),
        h("ul", {"class": "gaps"}, *gaps))
    return page("Open items", 0, cutoff_banner(proj), body, wide=True)


def _item_article(item: Item) -> Raw:
    parts = [h("h3", None, item.title), h("p", {"class": "state"}, "Open." if item.open else "Resolved.")]
    parts += [fact_html(f) for f in item.facts]
    if not item.open and item.resolved_by:
        parts.append(h("p", None, "Resolved by ",
                       h("a", {"href": _run_href(anchor_id("run-", item.resolved_by))}, item.resolved_by), "."))
    return h("article", {"class": "item", "id": anchor_id("item-", item.item_id),
                         "data-open": "yes" if item.open else "no"}, *parts)


def _phase_item(ph: PhaseView, runs_by_anchor: Dict[str, RunView]) -> Raw:
    fields = [h("li", None, "%s: %s" % (name, ph.planned[name])) for name in PLAN_FIELDS if name in ph.planned]
    links = [h("li", None, h("a", {"href": _run_href(a)}, runs_by_anchor[a].run_id if a in runs_by_anchor else a))
             for a in ph.runs]
    planned = h("div", {"class": "planned"}, h("strong", None, "Phase %s: %s" % (ph.key, ph.title)),
                h("ul", None, *fields) if fields else None)
    observed = h("div", {"class": "observed"}, h("span", None, "Status: %s" % ph.status),
                 *[fact_html(f) for f in ph.facts],
                 h("ul", None, *links) if links else None)
    return h("li", {"class": "phase", "data-phase": ph.key, "data-after": " ".join(ph.after),
                    "data-state": ph.state or "unknown"}, planned, observed)


def _task_page(proj: Projection, t: TaskView) -> str:
    by_anchor = {rv.anchor: rv for rv in t.runs}
    head = h("header", {"class": "taskhead"}, task_crumbs(t), h("div", {"class": "titlerow"}, h("h1", None, t.title or t.task_id),
                                                              live_badge()),
             h("div", {"class": "bar"}, task_tabs(t, "records")))
    if t.split == "table":
        split_body = join(h("p", None, "The plan has a split table; it names these children."),
                          h("ul", {"class": "split-children"},
                            *[h("li", {"class": "split-child", "data-child": c}, c) for c in t.split_children]))
    elif t.split == "none":
        split_body = h("p", None, "The plan has no split table.")
    else:
        split_body = h("p", None, "No plan text is known at the cutoff, so whether and how the task split is unknown.")
    phases = ([h("ul", {"class": "phases"}, *[_phase_item(ph, by_anchor) for ph in t.phases])] if t.phases else
              [h("p", None, "No phase is on record: the plan text is missing or holds no phase heading.")])
    runs = [h("li", {"class": "run-link"}, h("a", {"href": _run_href(rv.anchor)}, rv.run_id), " ",
              h("span", {"class": "state"}, rv.label)) for rv in t.runs]
    ctx = live_ctx()
    decisions = []
    if ctx is not None and ctx.decisions:
        decisions = [h("section", {"class": "decisions"}, h("h2", None, "Decisions"),
                       h("ul", {"class": "decisions"},
                         *[h("li", {"class": "decision", "data-decision": d["id"]},
                             h("a", {"href": "decisions/" + d["id"]}, "%s: %s" % (d["id"], d.get("kind")
                               if isinstance(d.get("kind"), str) else "unknown kind")), " ",
                             first_line(d.get("text") if isinstance(d.get("text"), str) else ""))
                           for d in ctx.decisions]))]
    assignments = ([assignments_section(ctx.assignments)]
                   if ctx is not None and ctx.assignments is not None else [])   # step B
    body = join(
        head,
        h("section", {"class": "facts"}, h("h2", None, "Facts"), *[fact_html(f) for f in t.facts],
          h("ul", {"class": "gaps"}, *[h("li", {"class": "gap"}, g) for g in t.gaps]) if t.gaps else None),
        h("section", {"class": "items"}, h("h2", None, "Open items"),
          *([_item_article(i) for i in t.items] or [h("p", None, "No item is on record at the cutoff.")])),
        *decisions,
        *assignments,
        h("section", {"class": "split", "data-split": t.split}, h("h2", None, "Split"), split_body),
        h("section", {"class": "phases"}, h("h2", None, "Phases"), *phases),
        h("section", {"class": "runs"}, h("h2", None, "Runs"),
          h("ul", {"class": "runs"}, *runs) if runs else h("p", None, "No run had started by the cutoff.")))
    return page(t.title or t.task_id, 2, cutoff_banner(proj), body)


def _run_article(rv: RunView) -> Raw:
    parts = [h("h2", None, rv.run_id)] + [fact_html(f) for f in rv.facts]
    for name, text in (("Report", rv.report_excerpt), ("Prompt", rv.prompt_excerpt), ("Output", rv.output_excerpt)):
        if text:
            parts.append(h("details", None, h("summary", None, name), h("pre", None, text)))
    return h("article", {"class": "run", "id": rv.anchor, "data-run": rv.run_id, "data-kind": rv.kind,
                         "data-phase-run": {True: "yes", False: "no"}.get(rv.phase_run, "unknown"),
                         "data-state": rv.slug, "data-tone": rv.tone,
                         "data-provisional": None if rv.provisional is None else ("yes" if rv.provisional else "no")},
             *parts)


def _session_page(proj: Projection, t: TaskView) -> str:
    nav = h("nav", None, h("a", {"href": "../../index.html"}, "Task"),
            h("a", {"href": "../../../../index.html"}, "Open items"))
    body = join(nav, h("h1", None, "Session: unknown"),
                h("p", None, "Concord 3.3.0 records no session for a run, so the runs of this task sit together here."),
                *[_run_article(rv) for rv in t.runs])
    return page("Session: unknown", 4, cutoff_banner(proj), body)


def render(proj: Projection) -> Dict[str, str]:
    """{relative path: file text} of every page and the stylesheet. Build every element with h() (never by joining
    record text into markup), every page with page(title, depth, cutoff_banner(proj), body), every fact with
    fact_html(), and every link relative, so the export opens from file:// anywhere. No page holds a script, a style
    attribute, an inline event handler, an img, object, embed or iframe element, the --out path or the time of the
    view (beyond what cutoff_banner shows). Pages:

    - "index.html" (depth 0), the inbox: an h1; a ul of <li class="task" data-task=ID data-key=KEY data-state=open|
      closed|unknown> per task, each with a link to "tasks/ID/index.html" (its title), its key, its state, its last
      observation (<span class="last" data-last=ISO>), and a ul of <li class="item" data-item=ITEM data-kind=KIND> per
      OPEN item with a link to "tasks/ID/index.html#" + anchor_id("item-", ITEM); a section with a
      <li class="pr-review" data-run=RUN data-state=SLUG> per PR review (its run id, its label and a src_link to its
      folder's meta.json or first file); a section with a <li class="gap" data-gap=SLUG> per gap. Step A3: each task
      links "tasks/ID/flow.html" instead, carries data-needs (its open asks) and data-tone, an svg.rail and a
      p.tkstat, and the tasks that need you come first.
    - "tasks/ID/flow.html" (depth 2, step A3): flow_page with the decision records placed at the cutoff.
    - "tasks/ID/index.html" (depth 2), the task: a link back to "../../index.html"; the title; its facts; its gaps;
      each item (open or resolved) as <article class="item" id=anchor_id("item-", ITEM) data-open=yes|no> with its
      title, facts and, when resolved, a link to the resolving run; <section class="split" data-split=table|none|
      missing>: for a table, a ul of <li class="split-child" data-child=NAME> (the name only, never a link); for
      none, that the plan has no split table; for missing, that no plan text is known at the cutoff, so whether and
      how the task split is unknown; a ul of <li class="phase" data-phase=KEY data-after="the after keys joined by a
      space"> each holding a <div class="planned"> (the title and the plan's fields) and a <div class="observed"> (the
      status and a link per run to "sessions/unknown/index.html#ANCHOR"); a list of every run, each a link to
      "sessions/unknown/index.html#ANCHOR" with its state label.
    - "tasks/ID/sessions/unknown/index.html" (depth 4), the session page: links back to the task ("../../index.html")
      and the inbox ("../../../../index.html"); per run an <article class="run" id=ANCHOR data-run=RUN data-kind=KIND
      data-phase-run=yes|no|unknown data-state=SLUG data-tone=TONE> with an h2 of the run id, its facts, and each
      non-empty excerpt in a <details><summary>name</summary><pre>text</pre></details>.
    - "assets/govern.css": the stylesheet: light and dark by prefers-color-scheme, :focus-visible outlines, a
      narrow-screen @media (max-width: ...) layout, long words and paths wrapped, a colour per data-tone."""
    decisions = [d for d in read_decisions(proj.records.root)
                 if placed_at(num(d.get("at")), proj.cutoff, proj.horizon) is True]      # step A3, Q3
    files = {"index.html": _inbox_page(proj, decisions), "assets/govern.css": GOVERN_CSS + FLOW_CSS}
    for t in proj.tasks:
        files["tasks/%s/index.html" % t.task_id] = _task_page(proj, t)
        files["tasks/%s/flow.html" % t.task_id] = flow_page(proj, t, decisions=decisions)
        if t.runs:
            files["tasks/%s/sessions/unknown/index.html" % t.task_id] = _session_page(proj, t)
    return files


# ---------- step A3: the flow view (each task's Flow tab) ----------

LANES = ("you", "concord", "executors", "reviewers")
LANE_TITLE = {"you": "You", "concord": "Concord", "executors": "Executors", "reviewers": "Reviewers"}
ATTEMPT_CAP = 4                 # the newest attempts of a phase drawn on the flow; the Records tab keeps every run
STATE_LABEL = {"pass": "passed", "fail": "failed", "running": "running", "open": "started, no close on record",
               "awaiting": "awaiting the planner's verdict", "needs": "needs you", "blocked": "blocked on a question",
               "superseded": "superseded by a decision", "aborted": "aborted", "unknown": "unknown",
               "future": "not started", "done": "done", "decision": "decision", "refused": "refused",
               "outside": "outside the records"}
LOOP_WORDS = {"ok": "yes", "fail": "failed", "run": "running", "wait": "waiting for the verdict", "none": "not yet",
              "unknown": "unknown (the grading line lies past the report excerpt)"}
FAIL_SLUGS = ("not-launched", "close-incomplete", "ended-not-recorded", "holder-gone")
ASK_PREFIX, ASK_SUFFIX = "EXECUTOR BLOCKED: ", " (answer it in the phase's Decisions"
COL_CARD, COL_PILL, COL_X0, HEAD_H = 172, 108, 106, 40     # map: column widths, the first column's left edge, heads
CARD_W, CARD_H, TALL_H, PILL_W, PILL_H = 148, 60, 74, 96, 28
PILLS, TALLS = ("fork", "join"), ("ask", "decision")
LANE_CAPTION = {"you": "decide · answer · merge", "concord": "planner · dispatcher", "executors": "phase runs",
                "reviewers": "verify · review · PR"}
CHIP = {"pass": "PASS", "fail": "FAIL", "running": "RUNNING", "open": "OPEN", "awaiting": "AWAITING",
        "needs": "NEEDS YOU", "blocked": "BLOCKED", "superseded": "SUPERSEDED", "aborted": "ABORTED",
        "unknown": "UNKNOWN", "future": "NOT YET", "done": "DONE", "decision": "DECIDED", "refused": "REFUSED",
        "outside": "OUTSIDE"}
WHY_ROUTE = re.compile(r"/why-([A-Za-z0-9._-]+)\.html")


@dataclass
class FlowNode:
    nid: str                  # [A-Za-z0-9._-]: plan, verify, fork-S, join-S, run-<id>, future-<k>, next-<k>, ask-<id>,
    kind: str                 # review-<id>, pr-<id>, pr-none, decision-<first id>, merge, report, note (S from 1)
    lane: str                 # one of LANES
    col: int
    row: int
    title: str
    state: str                # a key of STATE_LABEL
    why: str                  # plain sentences: why the node is in its state
    phase: str = ""
    run: Optional[RunView] = None
    loop: Optional[Tuple[str, str, str]] = None   # attempts: ran, graded, verdict (loop_of)
    ask: str = ""             # asks: the executor's question
    assignment: str = ""      # the assignment the run's start state names ("" when none)
    answerable: bool = False  # live: an open ask of an assignment the task's views hold
    decisions: List[dict] = field(default_factory=list)
    earlier: int = 0          # the oldest drawn attempt: how many older attempts are not drawn
    facts: List[Fact] = field(default_factory=list)
    sub: str = ""             # the card's second line: executor, question, decision text
    chip: str = ""            # the card's status chip when CHIP[state] says less (APPROVED, CLEAN, REV 1)
    meta: str = ""            # the card's small print: cost, phase count
    badge: str = ""           # a superseded attempt's decision: "by d1"
    no: int = 0               # an attempt's number within its phase


@dataclass
class Flow:
    columns: List[Tuple[str, str, str]]     # (kind, label, sub): plan, fork, attempt, join, other, pr, close; a stage's
                                            # attempt columns after its first have the label ""
    nodes: List[FlowNode]
    edges: List[List[str]]                  # [src, dst, kind, label]; kind: flow, future, retry, ask, answer or decision
    chips: List[Tuple[str, str]]            # (data-chip, text): progress, running, needs, decisions
    needs: int                              # open asks
    done: int                               # phases done
    phases: int
    rail: List[Tuple[str, str, str, List[str]]]   # (step, state, label, the state of each phase of a parallel
                                                  # stage): plan, verified, stage-1..n, pr, report
    lenses: List[Tuple[str, str]]           # (nid, question), at most 3


def _fact_value(facts: List[Fact], name: str) -> str:
    """The value of the fact `name`; "" when it is missing or unknown."""
    f = next((f for f in facts if f.name == name), None)
    return "" if f is None or f.value.startswith("unknown") else f.value


def _usage(facts: List[Fact], names: Tuple[str, ...]) -> str:
    """A task's usage in a few words, from its usage facts (the live view adds them): the known values, tokens with
    thousands separators, then in parentheses what the sum leaves out ("1 run not yet recorded"); "" when no value is
    known. A value not yet recorded or unknown is left out."""
    parts: List[str] = []
    caveats: List[str] = []
    for name in names:
        f = next((f for f in facts if f.name == name), None)
        if f is None or f.value.startswith("unknown") or f.value == "not yet recorded":
            continue
        parts.append(f.value if name != "task_tokens" else
                     ("{:,}".format(int(f.value)) if f.value.isdigit() else f.value) + " tokens")
        if f.when and f.when not in caveats:
            caveats.append(f.when)
    return " · ".join(parts) + (" (%s)" % "; ".join(caveats) if parts and caveats else "")


def _phase_name(ph: PhaseView) -> str:
    return "%s · %s" % (ph.key, ph.title) if ph.title else "Phase %s" % ph.key


def _label(n: "FlowNode") -> str:
    """The node's name where it stands alone (a tooltip, a screen reader, a lens): its title and, after a phase's first
    attempt, the try."""
    return n.title + (" · try %d" % n.no if n.no > 1 else "")


def _hold_text(hold: dict) -> str:
    """'held by <id> (released by the owner only | released when phase N passes | release condition unknown)'."""
    cond = hold.get("release_condition")
    if cond == "owner":
        what = "released by the owner only"
    elif isinstance(cond, str) and cond.startswith("phase:"):
        what = "released when phase %s passes" % cond[len("phase:"):]
    else:
        what = "release condition unknown"
    return "held by %s (%s)" % (hold.get("id"), what)


def flow_stages(phases: List[PhaseView]) -> List[List[str]]:
    """Concord's schedule rule: a phase that waits for no phase of the plan is stage 0, else 1 + the largest stage of
    the phases it waits for (a wait on itself, on a phase the plan does not hold, or along a cycle is ignored). Each
    stage lists its phase keys in plan order; a repeated key counts once, at its first heading (concord.py's readers
    take the first)."""
    keys = list(dict.fromkeys(p.key for p in phases))
    after: Dict[str, List[str]] = {}
    for p in phases:
        after.setdefault(p.key, [a for a in p.after if a in keys and a != p.key])
    level: Dict[str, int] = {}
    stack: set = set()

    def lv(k: str) -> int:
        if k not in level:
            stack.add(k)
            level[k] = 1 + max([lv(a) for a in after[k] if a not in stack] or [-1])
            stack.discard(k)
        return level[k]

    for k in keys:
        lv(k)
    stages: List[List[str]] = [[] for _ in range(1 + max(level.values(), default=-1))]
    for k in keys:
        stages[level[k]].append(k)
    return stages


def blocked_question(report: str) -> Optional[str]:
    """The executor's question from concord.py's report line "EXECUTOR BLOCKED: <q> (answer it in the phase's
    Decisions, ...)": the text of the first such line without the advice; None when the excerpt has none (an excerpt
    not placed at the cutoff is empty, so the cutoff gates the question)."""
    for line in (report or "").splitlines():
        if line.startswith(ASK_PREFIX):
            return line[len(ASK_PREFIX):].split(ASK_SUFFIX, 1)[0].strip()
    return None


def loop_of(rv: RunView) -> Tuple[str, str, str]:
    """(ran, graded, verdict), each ok, fail, run, wait, none or unknown. ran: run for a running or open run, ok once
    closed, fail when refused, aborted or ended unrecorded. graded: rules.acceptance_tally over the run's acceptance
    results (the verdict's own once judged), ok when every command's result is the expected one; a run without
    acceptance results keeps the report excerpt's "acceptance after run:" (ok) or "ACCEPTANCE AFTER RUN:" (fail) line,
    unknown when the excerpt is cut at REPORT_HEAD without one. verdict: ok (PASS), fail (FAIL), wait (closed, awaiting
    the verdict)."""
    s = rv.slug
    ran = ("run" if s in RUNNING or s in ("closing", "open") else "ok" if s.startswith("closed-")
           else "fail" if s in FAIL_SLUGS or s.startswith("abort-recorded") else "none")
    if rv.acceptance is not None:
        record, after, nothing = rv.acceptance
        passed, _text = rules.acceptance_tally(record, after, nothing)
        graded = "ok" if passed == len(record.get("acceptance") or []) else "fail"
    else:
        lines = rv.report_excerpt.splitlines()
        graded = ("ok" if any(x.startswith("acceptance after run:") for x in lines)
                  else "fail" if any(x.startswith("ACCEPTANCE AFTER RUN:") for x in lines)
                  else "unknown" if len(rv.report_excerpt) >= REPORT_HEAD else "none")
    verdict = {"PASS": "ok", "FAIL": "fail"}.get(rv.verdict, "wait" if s == "closed-awaiting-verdict" else "none")
    return ran, graded, verdict


def review_gaps_current(meta: dict, rec: dict, cutoff: float, horizon: float) -> bool:
    """Whether a run's stored review_gaps still describes its coverage at the cutoff: the graded candidate matches and
    the number of counted reviews of it matches the record's."""
    graded = meta.get("verdict_candidate") or meta.get("candidate")
    if rec.get("candidate") != graded:
        return False
    reviews = [r for r in meta.get("reviews") or []
               if isinstance(r, dict) and r.get("verdict") in ("CLEAN", "FIX", "BLOCK")
               and placed_at(_epoch(r.get("at")), cutoff, horizon) is True
               and r.get("candidate", graded) == graded]
    return type(rec.get("reviews")) is int and rec["reviews"] == len(reviews)


def flow_model(proj: Projection, t: TaskView, decisions: Optional[List[dict]] = None,
               views: Optional[List["AssignmentView"]] = None) -> Flow:
    """The task's flow: columns left to right (plan; per stage a fork column when it holds more than one phase, as
    many attempt columns as its longest row of drawn attempts plus a pending card, a join column; other runs; PR;
    close), the nodes in four lanes and the edges between them. Pure: the static export passes the decision records
    placed at its cutoff and no views, a live page the task's records and its assignment views; only records whose
    task is t's are read (assignment ids repeat across tasks). The rules are the plan's (PLAN_gov-a3.md): an attempt
    is superseded when more committed amends list its assignment than its start state's instruction_rev, else blocked
    when its report holds an EXECUTOR BLOCKED line, else its verdict, else its run state; an ask is open until a later
    counted run of its phase (phase_run True) or an answering amend; a phase is done when rules.phase_states gives it
    PASS (PhaseView.state)."""
    decs = [d for d in (decisions or []) if d.get("task") == t.task_id]
    amends = sorted((d for d in decs if d.get("kind") == "amend" and type(d.get("seq")) is int), key=lambda d: d["seq"])
    folders = {f.run_id: f for f in proj.records.runs}
    by_key: Dict[str, PhaseView] = {}
    for ph in t.phases:
        by_key.setdefault(ph.key, ph)

    def start(rv: RunView) -> dict:
        f = folders.get(rv.run_id)
        return f.state if f is not None and isinstance(f.state, dict) else {}

    def aid_of(rv: RunView) -> str:
        a = start(rv).get("assignment")
        return a if isinstance(a, str) else ""

    derived = _derived(decs, {aid_of(rv) for rv in t.runs})

    def amends_of(aid: str) -> List[dict]:
        return [d for d in amends if aid and isinstance(d.get("affected"), list) and aid in d["affected"]]

    def superseder(rv: RunView) -> Optional[dict]:
        state = _at_rev(start(rv))
        k = state["instruction_rev"]
        if not rules.superseded(state, derived):
            return None
        info = derived.get(aid_of(rv)) or {}
        later = info.get("decisions") or []
        nxt = later[max(k, 0)] if len(later) > max(k, 0) else None
        return next((d for d in decs if d.get("id") == nxt), None)

    runs = {k: [rv for rv in t.runs if rv.kind == "phase" and rv.phase == k] for k in by_key}

    def try_no(rv: RunView) -> int:
        """The run's try number within its phase: its position among the phase's counted runs; 0 when it is not a
        counted run (a refusal before launch, an aborted run, a dry run, a lint or a review)."""
        if rv.phase_run is not True:
            return 0
        counted = [o for o in runs.get(rv.phase or "", []) if o.phase_run is True]
        return counted.index(rv) + 1 if rv in counted else 0

    other = [rv for rv in t.runs if rv.kind == "phase" and rv.phase not in by_key][-ATTEMPT_CAP:]
    aid_phase: Dict[str, str] = {}
    for v in views or []:
        if v.phases and v.phases[0] in by_key:
            aid_phase.setdefault(v.aid, v.phases[0])
    for rv in t.runs:
        if aid_of(rv) and rv.phase in by_key:
            aid_phase.setdefault(aid_of(rv), rv.phase)
    phase_aid = {k: next((a for a, p in aid_phase.items() if p == k), "") for k in by_key}
    held = {v.aid: v.holds for v in views or []}

    def holds_note(k: str) -> str:
        hs = held.get(phase_aid[k]) or []
        return " Assignment %s is %s." % (phase_aid[k], ", ".join(_hold_text(x) for x in hs)) if hs else ""

    def done(k: str) -> bool:
        return by_key[k].state == "PASS"

    def next_amend(k: str) -> Optional[dict]:
        pend = [d for d in amends_of(phase_aid[k]) if runs[k] and not any(
            rv.started is not None and num(d.get("at")) is not None and rv.started >= num(d.get("at")) for rv in runs[k])]
        return pend[-1] if pend else None

    def attempt(rv: RunView) -> Tuple[str, str]:
        sup = superseder(rv)
        if sup is not None:
            return "superseded", ("Decision %s amended assignment %s after this run started at instruction revision %d "
                                  "(now %d); its result earns no credit." % (sup["id"], aid_of(rv),
                                  start(rv)["instruction_rev"], len(amends_of(aid_of(rv)))))
        q = blocked_question(rv.report_excerpt)
        if q is not None:
            return "blocked", "The executor stopped with a question: " + q
        if rv.verdict in ("PASS", "FAIL"):
            fact = next((f.value for f in rv.facts if f.name == "verdict"), "")
            return rv.verdict.lower(), "Verdict %s. %s" % (rv.verdict, fact)
        s, why = rv.slug, rv.label + (": " + rv.detail if rv.detail else ".")
        state = ("running" if s in RUNNING or s == "closing" else "open" if s == "open"
                 else "awaiting" if s == "closed-awaiting-verdict" else "aborted" if s.startswith("abort-recorded")
                 else "fail" if s in FAIL_SLUGS else "unknown")
        return state, why

    nodes: List[FlowNode] = []
    edges: List[List[str]] = []
    cols: List[Tuple[str, str, str]] = [("plan", "Plan", "")]
    asks: List[Tuple[FlowNode, Optional[dict]]] = []

    def exe(rv: RunView) -> str:
        return _fact_value(rv.facts, "executor").split(" (", 1)[0] or "executor unknown"

    def add(n: FlowNode) -> FlowNode:
        nodes.append(n)
        return n

    def edge(a: str, b: str, kind: str = "flow", label: str = "") -> None:
        edges.append([a, b, kind, label])

    plan_state = "done" if t.mandate_source else "unknown"
    add(FlowNode("plan", "plan", "concord", 0, 0, "Plan", plan_state,
                 "The plan text is on record." if t.mandate_source else "No plan text is on record at the cutoff.",
                 facts=list(t.facts), sub=os.path.basename(t.plan or t.mandate_source) or "no plan text on record",
                 chip="GOVERNED" if views is not None else "ON RECORD" if t.mandate_source else "",
                 meta=_count(len(by_key), "phase")))
    rev = next((f for f in t.facts if f.name == "revision"), None)
    add(FlowNode("verify", "verify", "reviewers", 0, 0, "Plan approved", "pass" if rev else "unknown",
                 rev.value if rev else "No approved plan revision with its plan read is placed at or before the cutoff; "
                 "Concord 3.3.0 records no verifier rejection.", facts=[rev] if rev else [], sub="plan verifier",
                 chip="APPROVED" if rev else ""))
    edge("plan", "verify")
    if not t.phases:
        add(FlowNode("note", "note", "executors", 0, 0, "No phases", "unknown",
                     "No phase is on record: the plan text is missing or holds no phase heading.",
                     sub="no phase heading on record"))
    stages = flow_stages(t.phases)
    pos = {k: i for stage in stages for i, k in enumerate(stage)}
    exit_ = "verify"
    for si, stage in enumerate(stages, 1):
        par = len(stage) > 1
        if par:
            cols.append(("fork", "Fork", ""))
            fork = add(FlowNode("fork-%d" % si, "fork", "concord", len(cols) - 1, 0, "Fork · %d" % len(stage),
                                "done" if any(runs[k] for k in stage) else "future",
                                "Phases %s run side by side." % ", ".join(stage)))
            edge(exit_, fork.nid)
        width = max([len(runs[k][-ATTEMPT_CAP:]) + (1 if not runs[k] or next_amend(k) else 0) for k in stage] + [1])
        first = len(cols)
        afters = [a for a in dict.fromkeys(a for k in stage for a in by_key[k].after) if a in by_key and a not in stage]
        after = ("after the plan" if not afters else "after phase " + afters[0] if len(afters) == 1
                 else "after phases %s and %s" % (", ".join(afters[:-1]), afters[-1]))
        if par:
            subs = ["in parallel"] + ["retries"] * (width - 1)
        else:
            drawn0 = runs[stage[0]][-ATTEMPT_CAP:]
            subs = [after] + [("try %d" % try_no(rv) if try_no(rv) else "no try") for rv in drawn0[1:]]
            subs += ["next try"] * (width - len(subs))
        label = "Phases " + ", ".join(stage) if par else "Phase " + stage[0]
        cols += [("attempt", label if j == 0 else "", subs[j]) for j in range(width)]
        lasts = []
        for i, k in enumerate(stage):
            drawn = runs[k][-ATTEMPT_CAP:]
            cards: List[str] = []
            for j, rv in enumerate(drawn):
                state, why = attempt(rv)
                no, sup = try_no(rv), superseder(rv)
                n = add(FlowNode("run-" + anchor_id("", rv.run_id), "attempt", "executors", first + j, i,
                                 _phase_name(by_key[k]), state, why, phase=k, run=rv, loop=loop_of(rv),
                                 assignment=aid_of(rv), earlier=len(runs[k]) - len(drawn) if j == 0 else 0,
                                 facts=list(rv.facts), no=no,
                                 sub=" · ".join(x for x in (("try %d" % no, exe(rv)) if no > 1 else (exe(rv), aid_of(rv)))
                                                if x),
                                 meta=_fact_value(rv.facts, "executor_cost"),
                                 badge="by " + str(sup["id"]) if state == "superseded" and sup is not None else ""))
                if cards:
                    edge(cards[-1], n.nid, "retry")
                cards.append(n.nid)
                q = blocked_question(rv.report_excerpt)
                if q is not None:
                    later = next((r for r in runs[k][runs[k].index(rv) + 1:] if r.phase_run is True), None)
                    sup = superseder(rv) if later is None else None
                    st, w = (("done", "Retried by %s." % later.run_id) if later is not None else
                             ("done", "Answered by %s: %s" % (sup["id"], first_line(str(sup.get("text") or ""))))
                             if sup is not None else ("needs", "The executor asks: " + q))
                    report = folders[rv.run_id].files.get("report.md", "") if rv.run_id in folders else ""
                    a = add(FlowNode("ask-" + anchor_id("", rv.run_id), "ask", "you", first + j, 2 * i,
                                     "Phase %s asks" % k, st, w, phase=k, run=rv, ask=q, assignment=aid_of(rv),
                                     answerable=views is not None and st == "needs"
                                     and aid_of(rv) in [v.aid for v in views],
                                     facts=[Fact("question", "Question", q, report, "EXECUTOR BLOCKED")] if report else [],
                                     sub="“%s”" % q, chip="ANSWERED" if st == "done" else ""))
                    edge(n.nid, a.nid, "ask")
                    asks.append((a, sup))
                f = folders.get(rv.run_id)
                meta = f.meta if f is not None and isinstance(f.meta, dict) and f.meta.get("run_id") in (None, rv.run_id) else {}
                gaps_record = meta.get("review_gaps") if isinstance(meta.get("review_gaps"), dict) else None
                gaps_placed = (gaps_record is not None
                               and placed_at(_epoch(gaps_record.get("at")), proj.cutoff, proj.horizon) is True)
                reviews = meta.get("reviews") if isinstance(meta.get("reviews"), list) else []
                placed = [e for e in reviews if isinstance(e, dict) and isinstance(e.get("verdict"), str)
                          and placed_at(_epoch(e.get("at")), proj.cutoff, proj.horizon) is True]
                if gaps_placed and (placed or rv.verdict == "PASS"):
                    gaps = gaps_record.get("gaps") if isinstance(gaps_record.get("gaps"), list) else []
                    current = review_gaps_current(meta, gaps_record, proj.cutoff, proj.horizon)
                    state = ("fail" if gaps else "pass") if current else "unknown"
                    why = ("Review coverage: every file is reviewed at the needed tier." if state == "pass"
                           else "; ".join(str(g) for g in gaps) if state == "fail"
                           else "unknown at the cutoff: the stored review coverage is behind the run's reviews")
                    r = add(FlowNode("review-" + anchor_id("", rv.run_id), "review", "reviewers", first + j, i, "Review",
                                     state, why, phase=k, run=rv,
                                     facts=[Fact("review", "Review", "%s by %s" % (e["verdict"], e.get("reviewer")
                                                 or e.get("model") or "unknown reviewer"), f.files["meta.json"], "reviews")
                                            for e in placed] if f is not None and "meta.json" in f.files else [],
                                     sub="review coverage", chip={"pass": "COVERED", "fail": "GAPS"}.get(state, "")))
                    edge(n.nid, r.nid)
                elif placed and f is not None and "meta.json" in f.files:
                    last = placed[-1]["verdict"]
                    r = add(FlowNode("review-" + anchor_id("", rv.run_id), "review", "reviewers", first + j, i, "Review",
                                     {"CLEAN": "pass", "FIX": "fail", "BLOCK": "fail"}.get(last, "unknown"),
                                     "Review verdict %s." % last, phase=k, run=rv,
                                     facts=[Fact("review", "Review", "%s by %s" % (e["verdict"], e.get("reviewer")
                                                 or e.get("model") or "unknown reviewer"), f.files["meta.json"], "reviews")
                                            for e in placed],
                                     sub=str(placed[-1].get("reviewer") or placed[-1].get("model") or "reviewer unknown"),
                                     chip=last.upper()))
                    edge(n.nid, r.nid)
            pend = next_amend(k)
            if not runs[k]:
                waits = [a for a in by_key[k].after if a in by_key and a != k and not done(a)]
                why = ("Waits for phase%s %s: no PASS yet." % ("s" if len(waits) > 1 else "", ", ".join(waits)) if waits
                       else "Ready: every phase it waits for passed (or it waits for none); no run is on record yet.")
                cards.append(add(FlowNode("future-" + anchor_id("", k), "future", "executors", first, i,
                                          _phase_name(by_key[k]), "future", why + holds_note(k),
                                          phase=k, assignment=phase_aid[k],
                                          sub=" · ".join(x for x in (by_key[k].planned.get("Executor", ""),
                                                                     phase_aid[k]) if x) or "not started")).nid)
            elif pend is not None:
                n = add(FlowNode("next-" + anchor_id("", k), "next", "executors", first + len(drawn), i,
                                 _phase_name(by_key[k]), "future", "Decision %s amended assignment %s (now revision %d); "
                                 "no attempt has started since." % (pend["id"], phase_aid[k],
                                                                    len(amends_of(phase_aid[k]))) + holds_note(k),
                                 phase=k, assignment=phase_aid[k], sub="next try · " + phase_aid[k],
                                 chip="REV %d" % len(amends_of(phase_aid[k]))))
                edge(cards[-1], n.nid, "future")
                cards.append(n.nid)
            if par:
                edge(fork.nid, cards[0])
            else:
                edge(exit_, cards[0])
            lasts.append(cards[-1])
        if par:
            cols.append(("join", "Join", ""))
            waiting = [k for k in stage if not done(k)]
            join_ = add(FlowNode("join-%d" % si, "join", "concord", len(cols) - 1, 0,
                                 "Join · %d/%d" % (len(stage) - len(waiting), len(stage)),
                                 "future" if waiting else "pass",
                                 ("Waits for phase%s %s: no PASS yet." % ("s" if len(waiting) > 1 else "",
                                                                          ", ".join(waiting))) if waiting
                                 else "Every phase of the stage passed."))
            for c in lasts:
                edge(c, join_.nid)
            exit_ = join_.nid
        else:
            exit_ = lasts[0]
    if other:
        cols.append(("other", "Other runs", "phase not in the plan"))
        for i, rv in enumerate(other):
            state, why = attempt(rv)
            add(FlowNode("run-" + anchor_id("", rv.run_id), "attempt", "executors", len(cols) - 1, i, rv.run_id, state,
                         why, run=rv, loop=loop_of(rv), facts=list(rv.facts), sub=exe(rv),
                         meta=_fact_value(rv.facts, "executor_cost")))
    cols.append(("pr", "PR", ""))
    mine, prs = {rv.run_id for rv in t.runs}, []
    for rv in proj.pr_reviews:
        f = next((x for x in proj.records.pr_folders if x.run_id == rv.run_id), None)
        named = f.meta.get("runs") if f is not None and isinstance(f.meta, dict) else None
        if rv.slug != "unknown" and isinstance(named, list) and any(isinstance(r, str) and r in mine for r in named):
            state = ("pass" if rv.slug == "current" and rv.verdict == "REVIEWED"
                     else "fail" if rv.slug == "current" and rv.verdict == "FINDINGS OPEN"
                     else {"PASS": "pass", "FAIL": "fail"}.get(rv.verdict, "awaiting"))
            prs.append(add(FlowNode("pr-" + anchor_id("", rv.run_id), "pr", "reviewers", len(cols) - 1, len(prs),
                                    "PR gate", state,
                                    rv.label + ".", facts=[Fact("pr_gate", "PR gate", "%s: %s" % (rv.run_id, rv.label),
                                                                _folder_source(proj, rv.run_id), "runs")],
                                    sub=rv.label)))
    if not prs:
        prs.append(add(FlowNode("pr-none", "pr", "reviewers", len(cols) - 1, 0, "PR gate", "future",
                                "No PR gate record placed at the cutoff names a run of this task.",
                                sub="must print REVIEWED")))
    cols.append(("close", "Close", ""))
    rep = next((f for f in t.facts if f.name == "test_report"), None)
    rstate = ("done" if rep is not None and not rep.value.startswith("unknown") else
              "unknown" if t.state == "closed" else "future")
    add(FlowNode("report", "report", "concord", len(cols) - 1, 0, "Test report", rstate,
                 {"done": "The test report is on record.", "unknown": "The ticket is closed, but no test report is placed "
                  "at the cutoff.", "future": "Written when the ticket closes."}[rstate], facts=[rep] if rep else [],
                 sub=rep.value if rstate == "done" else "when the ticket closes",
                 chip="ON FILE" if rstate == "done" else ""))
    add(FlowNode("merge", "merge", "you", len(cols) - 1, 0, "Merge", "outside",
                 "Concord keeps no record of a merge: you merge the PR once --pr-status prints REVIEWED.",
                 sub="yours alone", chip="YOURS"))
    for n in prs:
        edge(exit_, n.nid)
        edge(n.nid, "merge", "future", "REVIEWED")
    edge(exit_, "report")

    groups: Dict[Tuple[str, int], List[dict]] = {}
    for d in decs:
        k = aid_phase.get(d.get("assignment")) if isinstance(d.get("assignment"), str) else None
        cards_k = [n for n in nodes if n.phase == k and n.lane == "executors"]
        if not cards_k:
            continue
        at = num(d.get("at"))
        later = [n for n in cards_k if n.kind == "attempt" and at is not None and n.run.started is not None
                 and n.run.started >= at]
        pending = [n for n in cards_k if n.kind in ("next", "future")]
        groups.setdefault((k, (later or pending or cards_k[-1:])[0].col), []).append(d)
    for (k, c), ds in groups.items():
        labels = [("rev %d" % (1 + [x["id"] for x in amends_of(d["assignment"])].index(d["id"]))
                   if d.get("kind") == "amend" and type(d.get("seq")) is int and d in amends_of(d["assignment"])
                   else d.get("kind") if d.get("kind") in ("hold", "release") and type(d.get("seq")) is int
                   else "refused") for d in ds]
        src = os.path.join(proj.records.root, "governance", "decisions.jsonl")
        dn = add(FlowNode("decision-" + ds[0]["id"], "decision", "you", c, 2 * pos[k] + 1,
                          "Decision " + ", ".join(str(d["id"]) for d in ds),
                          "refused" if all(x == "refused" for x in labels) else "decision",
                          " ".join("%s (%s): %s" % (d["id"], x, first_line(str(d.get("text") or ""))) for d, x in zip(ds, labels)),
                          phase=k, decisions=ds, sub=first_line(str(ds[-1].get("text") or "")),
                          chip=(labels[0].upper() if len(labels) == 1 else
                                "%d %s" % (len(labels), "REFUSED" if all(x == "refused" for x in labels) else "DECISIONS")),
                          facts=[Fact("decision", "Decision", "%s (%s): %s" % (d["id"], x, d.get("text") or ""), src,
                                      "id " + d["id"]) for d, x in zip(ds, labels)]))
        card = next((n for n in nodes if n.lane == "executors" and n.col == c and n.row == pos[k]), None)
        if card is not None:
            edge(dn.nid, card.nid, "decision", ", ".join(labels))
    for a, sup in asks:
        if a.state == "done" and sup is not None:
            dn = next((n for n in nodes if n.kind == "decision" and sup in n.decisions), None)
            if dn is not None:
                edge(a.nid, dn.nid, "answer")
    state = {n.nid: n.state for n in nodes}
    for e in edges:
        if e[2] not in ("retry", "ask", "answer", "decision") and "future" in (state[e[0]], state[e[1]]):
            e[2] = "future"

    needs = sum(1 for n in nodes if n.kind == "ask" and n.state == "needs")
    running = sum(1 for n in nodes if n.kind == "attempt" and n.state == "running")
    passed = sum(1 for k in by_key if done(k))
    chips = [("progress", "%d of %d phases passed" % (passed, len(by_key)))]
    chips += [("running", "%d running" % running)] if running else []
    chips += [("needs", _count(needs, "question") + " for you")] if needs else []
    chips += [("decisions", _count(len(decs), "decision"))] if decs else []

    def stage_state(keys: List[str]) -> str:
        mine_ = [n for n in nodes if n.phase in keys]
        return ("needs" if any(n.kind == "ask" and n.state == "needs" for n in mine_) else
                "pass" if all(done(k) for k in keys) else
                "running" if any(n.kind == "attempt" and n.state in ("running", "open") for n in mine_) else
                "fail" if any(by_key[k].state == "FAIL" for k in keys) else "future")

    rail = [("plan", plan_state, "Plan", []), ("verified", state["verify"], "Verified", [])]
    for si, stage in enumerate(stages, 1):
        rail.append(("stage-%d" % si, stage_state(stage), ("Phases " + ", ".join(stage)) if len(stage) > 1
                     else "Phase " + stage[0], [stage_state([k]) for k in stage] if len(stage) > 1 else []))
    rail += [("pr", prs[-1].state, "PR", []), ("report", rstate, "Report", [])]
    retried = {e[1] for e in edges if e[2] == "retry"}
    ordered = sorted(nodes, key=lambda n: (n.col, LANES.index(n.lane), n.row))
    lenses = [(n.nid, "Why is phase %s running again?" % n.phase) for n in ordered
              if n.kind == "attempt" and n.state in ("running", "open") and n.nid in retried][:1]
    lenses += [(n.nid, "What is the join of stage %s waiting for?" % n.nid.split("-", 1)[1]) for n in ordered
               if n.kind == "join" and n.state == "future"][:1]
    lenses += [(n.nid, "What is phase %s waiting for?" % n.phase) for n in ordered if n.kind == "future"][:1]
    return Flow(cols, nodes, edges, chips, needs, passed, len(by_key), rail, lenses)


def flow_causes(flow: Flow, nid: str) -> List[str]:
    """What led to nid: walking incoming edges other than ask edges, each source not passed or done (and on from it),
    then the asks those nodes raised; in flow order (column, lane, row)."""
    by = {n.nid: n for n in flow.nodes}
    into: Dict[str, List[str]] = {}
    for a, b, kind, _ in flow.edges:
        if kind != "ask":
            into.setdefault(b, []).append(a)
    seen: List[str] = []
    todo = [nid]
    while todo:
        for a in into.get(todo.pop(), []):
            if a not in seen and a != nid and by[a].state not in ("pass", "done"):
                seen.append(a)
                todo.append(a)
    seen += [b for a, b, kind, _ in flow.edges if kind == "ask" and a in [nid] + seen and b not in seen]
    return sorted(seen, key=lambda x: (by[x].col, LANES.index(by[x].lane), by[x].row))


def _short(text: str, n: int = 22) -> str:
    return text if len(text) <= n else text[:n - 1] + "…"


def _lines(text: str, n: int, k: int) -> List[str]:
    """text word by word in at most k lines of at most n characters; a cut line ends in "…"."""
    out: List[str] = []
    for w in text.split():
        if out and len(out[-1]) + 1 + len(w) <= n:
            out[-1] += " " + w
        else:
            out.append(w)
    out = [_short(x, n) for x in out]
    if len(out) > k:
        out = out[:k]
        out[-1] = out[-1][:n - 1] + "…"
    return out


def _px(v: float) -> str:
    return format(round(v, 1), "g")


ICONS = {   # 16-unit line icons, drawn by the .ico rules
    "doc": (("path", {"d": "M4 1.5h5.5L13 5v9.5H4z"}), ("path", {"d": "M9.5 1.5V5H13"}), ("path", {"d": "M6 8.5h5M6 11h5"})),
    "shield": (("path", {"d": "M8 1.5l5.5 2v4.3c0 3.2-2.3 5.6-5.5 6.7-3.2-1.1-5.5-3.5-5.5-6.7V3.5z"}),
               ("path", {"d": "M5.5 8l1.8 1.8 3.5-3.5"})),
    "cpu": (("rect", {"x": 4, "y": 4, "width": 8, "height": 8, "rx": 1.5}),
            ("path", {"d": "M6.5 1.5V4M9.5 1.5V4M6.5 12v2.5M9.5 12v2.5M1.5 6.5H4M1.5 9.5H4M12 6.5h2.5M12 9.5h2.5"})),
    "fork": (("circle", {"cx": 4.5, "cy": 3, "r": 1.6}), ("circle", {"cx": 4.5, "cy": 13, "r": 1.6}),
             ("circle", {"cx": 11.5, "cy": 5, "r": 1.6}), ("path", {"d": "M4.5 4.6v6.8M11.5 6.6c0 3-3 3.6-7 4.6"})),
    "join": (("path", {"d": "M2 3c5 0 6 5 11 5M2 13c5 0 6-5 11-5"}), ("path", {"d": "M10.5 5.6L13.5 8l-3 2.4"})),
    "ask": (("path", {"d": "M2.5 3h11v8H8l-3 2.5V11H2.5z"}), ("path", {"d": "M6.4 5.6a1.6 1.6 0 1 1 2.1 1.5c-.5.2-.6.5-.6 1"}),
            ("path", {"d": "M7.9 9.4v.1"})),
    "eye": (("path", {"d": "M1.5 8S4 3.5 8 3.5 14.5 8 14.5 8 12 12.5 8 12.5 1.5 8 1.5 8z"}),
            ("circle", {"cx": 8, "cy": 8, "r": 2})),
    "flag": (("path", {"d": "M3.5 14.5V2"}), ("path", {"d": "M3.5 2.5h8l-1.8 3 1.8 3h-8"})),
    "merge": (("circle", {"cx": 4.5, "cy": 3.5, "r": 1.7}), ("circle", {"cx": 4.5, "cy": 12.5, "r": 1.7}),
              ("circle", {"cx": 11.5, "cy": 8.5, "r": 1.7}), ("path", {"d": "M4.5 5.2v5.6M4.5 5.5c0 2.5 2.5 3 5.3 3"})),
    "pen": (("path", {"d": "M10.8 2.2l3 3L6 13H3v-3z"}), ("path", {"d": "M9.3 3.7l3 3"})),
}
KIND_ICON = {"plan": "doc", "report": "doc", "note": "doc", "verify": "shield", "attempt": "cpu", "future": "cpu",
             "next": "cpu", "fork": "fork", "join": "join", "ask": "ask", "review": "eye", "pr": "flag", "merge": "merge",
             "decision": "pen"}


def _elbow(sx: float, sy: float, gx: float, ex: float, ey: float, r: float = 8) -> str:
    """An orthogonal path with rounded corners: from (sx, sy) along y to x=gx, along x to y=ey, then to x=ex."""
    if abs(ey - sy) < 1:
        return "M%s %s H%s" % (_px(sx), _px(sy), _px(ex))
    h1, h2, v = (1 if gx >= sx else -1), (1 if ex >= gx else -1), (1 if ey > sy else -1)
    r = min(r, abs(gx - sx), abs(ex - gx), abs(ey - sy) / 2)
    return "M%s %s H%s Q%s %s %s %s V%s Q%s %s %s %s H%s" % tuple(_px(p) for p in (
        sx, sy, gx - h1 * r, gx, sy, gx, sy + v * r, ey - v * r, gx, ey, gx + h2 * r, ey, ex))


def flow_svg(flow: Flow, lens: Optional[str] = None, causes: Tuple[str, ...] = ()) -> Raw:
    """The map: four numbered lanes under a row of column heads (a stage's label spans its attempt columns; a column
    holding a running, open or needed node is marked now), orthogonal edges with rounded corners and an arrowhead per
    kind, and the nodes: cards (icon, title, second line, loop dots, status chip, small print), tall cards for
    questions and decisions, pills for forks and joins. Each node is an <a> to its drawer carrying its data; a lens
    page adds sel, cause or dim to each node and dim to each edge not between them."""
    ctx = live_ctx()
    colx: List[Tuple[int, int]] = []
    x = COL_X0
    for kind, _, _ in flow.columns:
        colx.append((x, COL_PILL if kind in PILLS else COL_CARD))
        x += colx[-1][1]
    width = x + 10
    # rows top to bottom; in the You lane the first phase's question sits lowest, next to the run that asks it
    used = {lane: sorted({n.row for n in flow.nodes if n.lane == lane}, reverse=lane == "you") or [0] for lane in LANES}
    slot = {lane: TALL_H if any(n.kind in TALLS for n in flow.nodes if n.lane == lane) else CARD_H for lane in LANES}
    pitch = {lane: slot[lane] + (12 if slot[lane] == TALL_H else 10) for lane in LANES}
    top: Dict[str, int] = {}
    lane_h: Dict[str, int] = {}
    y = HEAD_H
    for lane in LANES:
        top[lane], lane_h[lane] = y, 24 + len(used[lane]) * pitch[lane] - (pitch[lane] - slot[lane])
        y += lane_h[lane]
    height = y + 4
    box: Dict[str, Tuple[int, int, int, int]] = {}
    for n in flow.nodes:
        left, w = colx[n.col]
        bw, bh = (PILL_W, PILL_H) if n.kind in PILLS else (CARD_W, TALL_H if n.kind in TALLS else CARD_H)
        row_top = top[n.lane] + 12 + used[n.lane].index(n.row) * pitch[n.lane]
        box[n.nid] = (left + (w - bw) // 2, row_top + (slot[n.lane] - bh) // 2, bw, bh)
    keep = {lens, *causes} if lens else None
    state, col_of = {n.nid: n.state for n in flow.nodes}, {n.nid: n.col for n in flow.nodes}
    now = {n.col for n in flow.nodes if n.state in ("running", "open", "needs")}
    markers = [h("marker", {"id": "ah-" + k, "viewBox": "0 0 10 10", "refX": 8, "refY": 5, "markerWidth": 6.5,
                            "markerHeight": 6.5, "orient": "auto-start-reverse"},
                 h("path", {"class": "ah ah-" + k, "d": "M0 1L9 5 0 9z"}))
               for k in ("flow", "retry", "decision", "ask", "future")]
    parts = [h("defs", None, h("pattern", {"id": "dots", "width": 16, "height": 16, "patternUnits": "userSpaceOnUse"},
                               h("circle", {"class": "gd", "cx": 1.5, "cy": 1.5, "r": 1})), *markers),
             h("rect", {"class": "bg", "x": 0, "y": 0, "width": width, "height": height, "fill": "url(#dots)"})]
    for i, lane in enumerate(LANES):
        mid = top[lane] + lane_h[lane] / 2
        parts += [h("rect", {"class": "lane alt" if i % 2 else "lane", "data-lane": lane, "x": 0, "y": top[lane],
                             "width": width, "height": lane_h[lane]}),
                  h("text", {"class": "ln", "x": 14, "y": _px(mid - 10)}, "%02d" % (i + 1)),
                  h("text", {"class": "lt", "x": 14, "y": _px(mid + 4)}, LANE_TITLE[lane].upper()),
                  h("text", {"class": "lc", "x": 14, "y": _px(mid + 17)}, LANE_CAPTION[lane])]
    parts += [h("rect", {"class": "nowcol", "x": colx[c][0] + 4, "y": 5, "width": colx[c][1] - 8, "height": height - 9,
                         "rx": 10}) for c in sorted(now)]
    parts.append(h("line", {"class": "lsep", "x1": 100, "y1": HEAD_H, "x2": 100, "y2": height - 4}))
    i = 0
    while i < len(flow.columns):
        j = i + 1
        while j < len(flow.columns) and flow.columns[j][0] == "attempt" and not flow.columns[j][1]:
            j += 1
        left, right = colx[i][0], colx[j - 1][0] + colx[j - 1][1]
        parts.append(h("text", {"class": "ch", "data-col": i, "data-col-kind": flow.columns[i][0],
                                "x": _px((left + right) / 2), "y": 19, "text-anchor": "middle"},
                       _short(flow.columns[i][1].upper(), max(4, int((right - left - 8) / 7.2)))))
        for c in range(i, j):
            sub = " · ".join(s for s in (flow.columns[c][2], "now" if c in now else "") if s)
            if sub:
                parts.append(h("text", {"class": "cs now" if c in now else "cs", "x": _px(colx[c][0] + colx[c][1] / 2),
                                        "y": 33, "text-anchor": "middle"}, _short(sub, int((colx[c][1] - 6) / 5.6))))
        i = j
    for a, b, kind, label in flow.edges:
        (ax, ay, aw, ah), (bx, by, bw, bh) = box[a], box[b]
        if col_of[a] == col_of[b]:
            down = by > ay
            lo, hi = (ay + ah, by) if down else (by + bh, ay)
            if not any(col_of[o] == col_of[a] and o not in (a, b) and box[o][1] < hi and box[o][1] + box[o][3] > lo
                       for o in box):
                cx = ax + aw / 2
                sy, ey = (ay + ah, by - 3) if down else (ay, by + bh + 3)
                d, lx, ly, anchor = "M%s %s V%s" % (_px(cx), _px(sy), _px(ey)), cx + 7, (sy + ey) / 2, "start"
            else:   # nodes between them: out of the right side, along the gutter, into the target's right side
                gx = ax + aw + 9
                d = _elbow(ax + aw, ay + ah / 2, gx, bx + bw + 3, by + bh / 2, 6)
                lx, ly, anchor = gx - 4, (ay + ah / 2 + by + bh / 2) / 2, "end"
        else:
            fwd = col_of[a] < col_of[b]
            sx, sy, ex, ey = (ax + aw if fwd else ax), ay + ah / 2, (bx - 3 if fwd else bx + bw + 3), by + bh / 2
            gx = sx + min(9, (bx - sx) / 2) if fwd else sx - min(9, (sx - bx - bw) / 2)
            d = _elbow(sx, sy, gx, ex, ey)
            lx, ly, anchor = ((sx + ex) / 2, sy - 6, "middle") if abs(sy - ey) < 1 else (gx - 4, (sy + ey) / 2, "end")
        dim = keep is not None and not (a in keep and b in keep)
        parts.append(h("g", {"class": "edge %s%s%s" % (kind, " into-running" if state[b] == "running" else "",
                                                       " dim" if dim else ""), "data-from": a, "data-to": b,
                             "data-kind": kind},
                       h("path", {"class": "line", "d": d,
                                  "marker-end": "url(#ah-%s)" % ("decision" if kind == "answer" else kind)}),
                       h("text", {"class": "el", "x": _px(lx), "y": _px(ly), "text-anchor": anchor}, label)
                       if label else None))
    for n in flow.nodes:
        x0, y0, bw, bh = box[n.nid]
        mark = "" if keep is None else " sel" if n.nid == lens else " cause" if n.nid in causes else " dim"
        shape = "pill" if n.kind in PILLS else "tall" if n.kind in TALLS else "card"
        icon = [h(tag, attrs) for tag, attrs in ICONS[KIND_ICON.get(n.kind, "doc")]]
        body = [h("title", None, "%s: %s" % (_label(n), STATE_LABEL[n.state]))]
        if n.state in ("needs", "running"):
            body.append(h("rect", {"class": "halo", "x": x0 - 4, "y": y0 - 4, "width": bw + 8, "height": bh + 8,
                                   "rx": 18 if shape == "pill" else 13}))
        body.append(h("rect", {"class": "box", "x": x0, "y": y0, "width": bw, "height": bh,
                               "rx": 14 if shape == "pill" else 10}))
        if shape == "pill":
            body += [h("g", {"class": "ico", "transform": "translate(%s %s) scale(.85)" % (x0 + 10, _px(y0 + 7.2))}, *icon),
                     h("text", {"class": "t", "x": x0 + 29, "y": y0 + 18}, _short(n.title, 10))]
        else:
            chip = _short(n.chip or CHIP[n.state], 18)      # 18 characters end clear of the loop dots
            cw = 12 + 4.95 * len(chip)
            cx0, cy0 = x0 + bw - 8 - cw, y0 + bh - 20
            body += [h("rect", {"class": "ibox", "x": x0 + 7, "y": y0 + 6, "width": 18, "height": 18, "rx": 5}),
                     h("g", {"class": "ico", "transform": "translate(%s %s) scale(.875)" % (x0 + 9, y0 + 8)}, *icon),
                     h("text", {"class": "t", "x": x0 + 31, "y": y0 + 19}, _short(n.title, 18))]
            if shape == "tall":
                body += [h("text", {"class": "s q", "x": x0 + 9, "y": _px(y0 + 34 + 12.5 * k)}, line)
                         for k, line in enumerate(_lines(n.sub, 24, 2))]
            else:
                dots = list(n.loop) if n.loop else ["none"] * 3 if n.kind in ("future", "next") else []
                body.append(h("text", {"class": "s", "x": x0 + 9, "y": y0 + 34}, _short(n.sub, 24)) if n.sub else None)
                for k, v in enumerate(dots):
                    cx = x0 + 13 + 11 * k
                    if k:
                        body.append(h("line", {"class": "dl", "x1": _px(cx - 7.4), "y1": y0 + 47, "x2": _px(cx - 3.6),
                                               "y2": y0 + 47}))
                    body.append(h("circle", {"class": "dot d-" + v, "cx": cx, "cy": y0 + 47, "r": 3.3}))
                mx = x0 + (42 if dots else 9)
                room = int((cx0 - mx - 4) / 5.5)
                if n.meta and room > 2:
                    body.append(h("text", {"class": "m", "x": mx, "y": y0 + 50}, _short(n.meta, room)))
            body += [h("rect", {"class": "chip", "x": _px(cx0), "y": cy0, "width": _px(cw), "height": 14, "rx": 7}),
                     h("text", {"class": "ct", "x": _px(cx0 + cw / 2), "y": _px(cy0 + 10.2), "text-anchor": "middle"},
                       chip)]
            el = (next((f.elapsed for f in n.run.facts if f.elapsed is not None), None)
                  if ctx is not None and n.run is not None and n.state == "running" else None)
            if el is not None and el[1]:
                full = CARD_W - 16
                body += [h("rect", {"class": "pbg", "x": x0 + 8, "y": _px(y0 + 56.5), "width": full, "height": 2,
                                    "rx": 1}),
                         h("rect", {"class": "pfg", "x": x0 + 8, "y": _px(y0 + 56.5), "height": 2, "rx": 1,
                                    "width": int(full * min(1.0, max(0.0, ctx.now - el[0]) / (el[1] * 60))),
                                    "data-elapsed-since": format(el[0], ".3f"), "data-estimate-min": format(el[1], "g"),
                                    "data-full": full})]
            for text, bx_ in ((n.badge, None), ("+%d earlier" % n.earlier if n.earlier else "", x0 + 8)):
                if text:
                    tw = 10 + 4.95 * len(text)
                    left = x0 + bw - 6 - tw if bx_ is None else bx_
                    body += [h("rect", {"class": "badge", "x": _px(left), "y": y0 - 8, "width": _px(tw), "height": 15,
                                        "rx": 7.5}),
                             h("text", {"class": "bt", "x": _px(left + tw / 2), "y": _px(y0 + 2.6),
                                        "text-anchor": "middle"}, text)]
        parts.append(h("a", {"class": "node %s %s %s%s" % (shape, n.kind, n.state, mark), "id": "n-" + n.nid,
                             "href": "#d-" + n.nid, "data-node": n.nid, "data-kind": n.kind, "data-lane": n.lane,
                             "data-col": n.col, "data-row": n.row, "data-state": n.state,
                             "data-run": n.run.run_id if n.run is not None else None, "data-phase": n.phase or None,
                             "data-loop": " ".join(n.loop) if n.loop else None, "data-ask": n.ask or None,
                             "data-earlier": n.earlier or None,
                             "data-decision": " ".join(d["id"] for d in n.decisions) or None,
                             "aria-label": "%s: %s" % (_label(n), STATE_LABEL[n.state])}, *body))
    return h("svg", {"class": "flow", "data-columns": len(flow.columns), "viewBox": "0 0 %d %d" % (width, height),
                     "width": width, "height": height, "role": "group", "aria-label": "The task's flow"}, *parts)


def answer_form(t: TaskView, n: FlowNode) -> Raw:
    """Live, an answerable ask's drawer: the owner's words, previewed and committed as an amend of the run's
    assignment through step B's routes by live.js (Q2: the executor's question is never copied into the decision)."""
    base, tid = "/tasks/%s/decisions" % t.task_id, "answer-" + n.nid
    return h("form", {"class": "answer", "data-preview": base + "/preview", "data-commit": base,
                      "data-assignment": n.assignment, "data-kind": "amend"},
             h("h3", None, "Your answer"),
             h("label", {"for": tid}, "Recorded as an amend of assignment %s. It becomes part of the next run's "
               "instruction, so it must stand on its own: the question is not copied." % n.assignment),
             h("textarea", {"id": tid, "name": "text", "rows": "3"}),
             h("div", {"class": "actions"}, h("button", {"type": "button", "class": "preview"}, "Preview"),
               h("button", {"type": "button", "class": "send", "disabled": "disabled"}, "Send")),
             h("div", {"class": "preview-slot"}), h("p", {"class": "result", "role": "status"}))


DRAWER_KIND = {"plan": "PLAN", "verify": "PLAN VERIFIER", "attempt": "EXECUTOR RUN", "future": "PHASE NOT STARTED",
               "next": "NEXT ATTEMPT", "ask": "QUESTION FROM AN EXECUTOR", "decision": "YOUR DECISION",
               "review": "REVIEW", "pr": "PR GATE", "report": "TEST REPORT", "merge": "MERGE", "fork": "FORK",
               "join": "JOIN", "note": "PLAN"}


def drawer_html(t: TaskView, n: FlowNode) -> Raw:
    """The node's drawer (shown by :target): what it is, its title and chip, the answer box or path of an open ask,
    the status and why, the executor's question, the phase's scope, the loop step by step, its records (facts with
    their sources) and links, and a close link back to the map."""
    ctx = live_ctx()
    live = ctx is not None
    ph = next((p for p in t.phases if p.key == n.phase), None)
    rows = [(k, ph.planned[k]) for k in PLAN_FIELDS if k in ph.planned] if ph is not None else []
    v = next((v for v in ctx.assignments or [] if v.aid == n.assignment), None) if live and n.assignment else None
    if v is not None:
        rows += [("Assignment", v.aid + (" (%s)" % v.label if v.label else "")), ("Revision", str(v.rev)),
                 ("Holds", ", ".join(_hold_text(x) for x in v.holds) or "none")]
    kind = " · ".join(s for s in (DRAWER_KIND.get(n.kind, n.kind.upper()), "PHASE " + n.phase if n.phase else "",
                                  "TRY %d" % n.no if n.no else "") if s)
    head = h("header", None, h("p", {"class": "kind"}, kind),
             h("a", {"class": "close", "href": "#flow", "aria-label": "Close the details"}, "×"),
             h("h2", None, n.title), h("span", {"class": "dchip " + n.state}, n.chip or CHIP[n.state]))
    answer = None
    if n.kind == "ask" and n.state == "needs":
        answer = (answer_form(t, n) if n.answerable else
                  h("section", {"class": "answer"}, h("h3", None, "How to answer"),
                    h("p", {"class": "answer-path"}, "Answer it in the phase's Decisions (a new plan revision) and run "
                      "the phase again" + ("." if live else "; for a governed ticket, the live view (govern.py serve) "
                                                          "can record your answer as an amend."))))
    status = h("section", {"class": "status " + n.state}, h("h3", None, "Status and why"),
               h("p", {"class": "status", "data-state": n.state}, "Status: " + STATE_LABEL[n.state]),
               h("p", {"class": "why"}, n.why))
    asked = (h("section", None, h("h3", None, "The executor asks"), h("blockquote", None, n.ask))
             if n.kind == "ask" and n.ask and n.ask not in n.why else None)
    scope = None
    if ph is not None or rows:
        scope = h("section", None, h("h3", None, "Scope · what phase %s was asked to do" % ph.key if ph else "Scope"),
                  h("p", None, h("strong", None, _phase_name(ph))) if ph is not None else None,
                  h("dl", {"class": "scope"}, *[h("div", None, h("dt", None, k), h("dd", None, val)) for k, val in rows])
                  if rows else None)
    loop = (h("section", None, h("h3", None, "Loop"),
              h("ol", {"class": "loop"}, *[h("li", {"class": dot, "data-step": step, "data-dot": dot},
                                           h("strong", None, step.capitalize()), " " + LOOP_WORDS[dot])
                                         for step, dot in zip(("ran", "graded", "verdict"), n.loop)]))
            if n.loop else None)
    facts = h("section", None, h("h3", None, "Records"), *[fact_html(f) for f in n.facts]) if n.facts else None
    links = ([h("a", {"href": _run_href(n.run.anchor)}, "Run %s: report, output and prompt" % n.run.run_id)]
             if n.run is not None else [])
    links += [h("a", {"href": "index.html#" + anchor_id("item-", i.item_id)}, "Open item: " + i.title)
              for i in t.items if i.open and n.run is not None and i.run_id == n.run.run_id]
    if live:
        links += [h("a", {"href": "decisions/" + d["id"]}, "Decision " + d["id"]) for d in n.decisions]
        links.append(h("a", {"href": "why-%s.html" % n.nid}, "What led here"))
    return h("aside", {"class": "drawer", "id": "d-" + n.nid, "aria-label": "Details: " + _label(n)},
             head, answer, status, asked, scope, loop, facts, h("footer", None, *links) if links else None)


def task_crumbs(t: TaskView) -> Raw:
    """The way back to the inbox, then the task's plan file."""
    return h("nav", {"class": "crumbs", "aria-label": "Breadcrumb"}, h("a", {"href": "../../index.html"}, "Open items"),
             " / " + (os.path.basename(t.plan) if t.plan else t.task_id))


def task_tabs(t: TaskView, current: str) -> Raw:
    """The task's tabs: Flow (flow.html), Records (index.html) and, live for a task that takes decisions, Decide; the
    current tab carries class on and aria-current="page"."""
    ctx = live_ctx()
    tabs = [("flow.html", "Flow", "flow"), ("index.html", "Records", "records")]
    if ctx is not None and ctx.ticket is not None:
        tabs.append(("decide", "Decide", "decide"))
    return h("nav", {"class": "tabs", "aria-label": "Views"},
             *[h("a", {"href": href, "class": "on" if key == current else None,
                       "aria-current": "page" if key == current else None}, label) for href, label, key in tabs])


def live_badge() -> Optional[Raw]:
    return h("span", {"class": "live-badge"}, h("span", {"class": "pulse"}), "LIVE") if live_ctx() is not None else None


LEGEND_STATES = ("pass", "fail", "running", "needs", "blocked", "superseded", "decision", "future")
LEGEND_EDGES = (("flow", "work moves on"), ("decision", "your decision"), ("ask", "question to you"),
                ("retry", "retry"), ("future", "not yet"))


def flow_page(proj: Projection, t: TaskView, lens: Optional[str] = None, decisions: Optional[List[dict]] = None) -> str:
    """tasks/T/flow.html (depth 2): the header (crumbs; title, LIVE badge on live pages and chips; the first open
    question; the tabs and, live, the lens bar), the lens callout, the map with its zoom radios, the legend and one
    drawer per node. The static export passes the decision records placed at its cutoff; a live page reads its
    context's records and views."""
    ctx = live_ctx()
    views = None
    if ctx is not None:
        decisions, views = ctx.decisions, ctx.assignments
    flow = flow_model(proj, t, decisions, views)
    causes = tuple(flow_causes(flow, lens)) if lens else ()
    by = {n.nid: n for n in flow.nodes}
    chips = ([("gov", "Governance on")] if ctx is not None and ctx.ticket is not None else []) + flow.chips
    usage = _usage(t.facts, ("task_cost", "task_tokens"))
    if usage:
        chips.append(("cost", usage))
    ask = next((n for n in flow.nodes if n.kind == "ask" and n.state == "needs"), None)
    needs = (h("a", {"class": "needs", "href": "#d-" + ask.nid}, h("span", {"class": "nd"}),
               "Phase %s asks you: “%s”" % (ask.phase, ask.ask),
               h("strong", None, "Answer →" if ask.answerable else "How to answer →")) if ask is not None else None)
    lenses = callout = None
    if ctx is not None:
        lenses = h("nav", {"class": "lenses", "aria-label": "Lenses"}, h("span", {"class": "lab"}, "LENS"),
                   h("a", {"href": "flow.html", "class": None if lens else "on"}, "Map"),
                   *[h("a", {"class": "lens on" if nid == lens else "lens", "data-lens": nid,
                             "href": "why-%s.html" % nid}, q) for nid, q in flow.lenses])
    if lens:
        q = next((q for nid, q in flow.lenses if nid == lens), "What led to %s?" % _label(by[lens]))
        callout = h("section", {"class": "callout", "data-lens": lens}, h("h2", None, q),
                    h("ol", None, *[h("li", {"class": "cause", "data-cause": c}, h("a", {"href": "#d-" + c}, _label(by[c])),
                                      " (%s): %s" % (STATE_LABEL[by[c].state], by[c].why)) for c in causes])
                    if causes else h("p", None, "Nothing before it is waiting or failed."))
    head = h("header", {"class": "taskhead"}, task_crumbs(t),
             h("div", {"class": "titlerow"}, h("h1", None, t.title or t.task_id), live_badge(),
               h("ul", {"class": "chips"}, *[h("li", {"class": "chip", "data-chip": k}, v) for k, v in chips])),
             needs, h("div", {"class": "bar"}, task_tabs(t, "flow"), lenses))
    zoom = (("out", "−", "Zoom out"), ("100", "100%", "Actual size"), ("in", "+", "Zoom in"))
    stage = h("section", {"class": "flow stage", "id": "flow", "aria-label": "Flow map"},
              *[h("input", {"type": "radio", "name": "zoom", "id": "z-" + key, "aria-label": name,
                            "checked": "checked" if key == "100" else None}) for key, _, name in zoom],
              h("div", {"class": "zoombar"}, *[h("label", {"for": "z-" + key, "title": name}, text)
                                               for key, text, name in zoom]),
              h("div", {"class": "canvas"}, flow_svg(flow, lens, causes)))
    legend = h("section", {"class": "legend", "aria-label": "Legend"},
               h("ul", None, *[h("li", {"class": "k " + s}, h("span", {"class": "sw"}), STATE_LABEL[s])
                               for s in LEGEND_STATES]),
               h("ul", None, h("li", {"class": "k loopk"}, h("span", {"class": "dots"}, h("i"), h("i"), h("i")),
                               "loop: ran · graded · verdict"),
                 *[h("li", {"class": "k e-" + k}, h("span", {"class": "ln"}), text) for k, text in LEGEND_EDGES]))
    body = join(head, callout, stage, legend, h("section", {"class": "drawers"}, *[drawer_html(t, n) for n in flow.nodes]))
    return page((t.title or t.task_id) + ": flow", 2, cutoff_banner(proj), body, wide=True)


def rail_svg(rail: List[Tuple[str, str, str, List[str]]]) -> Raw:
    """The inbox's rail of a task: one step per plan, verified, stage, PR and report, coloured by state, labelled
    under it; a parallel stage branches into one dot per phase and joins again."""
    parts = []
    for i, (step, st, label, subs) in enumerate(rail):
        cx = 14 + 92 * i
        g = [h("title", None, "%s: %s" % (label, STATE_LABEL.get(st, st)))]
        if i:
            prev = rail[i - 1]
            g.append(h("line", {"class": "rl " + ("flow" if prev[1] in ("pass", "done") else "future"),
                                "x1": cx - 92 + (44 if prev[3] else 9), "y1": 32, "x2": cx - (44 if subs else 9),
                                "y2": 32}))
        if subs:
            m = len(subs)
            gap = min(21.0, 42.0 / (m - 1))
            r = min(5.5, gap / 2 - .5)
            for j, s in enumerate(subs):
                yj = 32 + (j - (m - 1) / 2) * gap
                line = "rl " + ("flow" if s in ("pass", "done") else "future")
                g += [h("path", {"class": line, "d": "M%d 32 Q%d %s %d %s H%d" % (cx - 44, cx - 34, _px(yj), cx - 26,
                                                                                _px(yj), cx - 7)}),
                      h("path", {"class": line, "d": "M%d %s H%d Q%d %s %d 32" % (cx + 7, _px(yj), cx + 26, cx + 34,
                                                                                _px(yj), cx + 44)}),
                      h("circle", {"class": "rd " + s, "cx": cx, "cy": _px(yj), "r": _px(r)})]
                if s in ("running", "needs"):
                    g.append(h("circle", {"class": "rd-halo " + s, "cx": cx, "cy": _px(yj), "r": _px(r + 3)}))
        else:
            g.append(h("circle", {"class": "rd " + st, "cx": cx, "cy": 32, "r": 7}))
            if st in ("running", "needs"):
                g.append(h("circle", {"class": "rd-halo " + st, "cx": cx, "cy": 32, "r": 10.5}))
        g.append(h("text", {"class": "rt " + st, "x": cx, "y": 78, "text-anchor": "middle"}, _short(label, 16)))
        parts.append(h("g", {"class": "step", "data-step": step, "data-state": st}, *g))
    width = 50 + 92 * (len(rail) - 1)     # room for the last label
    return h("svg", {"class": "rail", "viewBox": "0 0 %d 86" % width, "width": width, "height": 86, "role": "img",
                     "aria-label": ", ".join("%s %s" % (label, STATE_LABEL.get(st, st)) for _, st, label, _ in rail)},
             *parts)


FLOW_CSS = """\
:root {
  --accent-soft: #ede9fe; --blue: #1d4ed8; --blue-soft: #dbeafe; --lane: #f8fafc; --lane-alt: #f1f5f9; --gd: #d5dce5;
  --now: rgba(109, 40, 217, .05); --shadow: 0 18px 48px rgba(15, 23, 42, .18);
}
@media (prefers-color-scheme: dark) {
  :root {
    --accent-soft: #2a1f4a; --blue: #60a5fa; --blue-soft: #10243f; --lane: #0f141b; --lane-alt: #121821; --gd: #1f2731;
    --now: rgba(167, 139, 250, .06); --shadow: 0 18px 48px rgba(0, 0, 0, .55);
  }
}
main.wide { max-width: none; padding: .6rem 2rem 3rem; }
main.wide > .titlerow:first-child { margin: .9rem 0 .3rem; }
.taskhead nav, .bar nav { margin: 0; }
nav.crumbs { font-size: .8rem; color: var(--muted); }
.titlerow { display: flex; align-items: center; gap: .7rem; flex-wrap: wrap; margin: .15rem 0 0; }
.titlerow h1 { font-size: 1.3rem; line-height: 1.25; margin: 0; }
span.live-badge { display: inline-flex; align-items: center; gap: .35rem; font: 700 .64rem/1 var(--mono);
  letter-spacing: .08em; color: var(--green); border: 1px solid var(--green); border-radius: 999px;
  padding: .25rem .5rem .25rem .42rem; }
span.live-badge .pulse { width: .45rem; height: .45rem; border-radius: 50%; background: var(--green); }
ul.chips { list-style: none; display: flex; flex-wrap: wrap; gap: .35rem; padding: 0; margin: 0 0 0 .3rem; }
li.chip { font-size: .76rem; padding: .12rem .55rem; border-radius: 999px; background: var(--neutral-soft);
  border: 1px solid var(--line-soft); }
li.chip[data-chip="gov"] { background: var(--accent-soft); color: var(--accent); border-color: transparent; font-weight: 600; }
li.chip[data-chip="running"] { background: var(--blue-soft); color: var(--blue); border-color: transparent; font-weight: 600; }
li.chip[data-chip="needs"] { background: var(--amber-soft); color: var(--amber); border-color: transparent; font-weight: 700; }
a.needs { display: flex; align-items: center; gap: .6rem; margin: .55rem 0 0; padding: .45rem .8rem; border-radius: 10px;
  border: 1px solid var(--amber); background: var(--amber-soft); color: var(--ink); text-decoration: none;
  font-size: .86rem; }
a.needs strong { margin-left: auto; color: var(--amber); white-space: nowrap; }
a.needs .nd { flex: none; width: .55rem; height: .55rem; border-radius: 50%; background: var(--amber); }
.bar { display: flex; justify-content: space-between; align-items: center; gap: 1rem; flex-wrap: wrap;
  margin: .55rem 0 .5rem; border-bottom: 1px solid var(--line); }
nav.tabs a { display: inline-block; padding: .35rem .8rem; color: var(--muted); text-decoration: none; font-weight: 600;
  font-size: .85rem; border-bottom: 2px solid transparent; margin-bottom: -1px; }
nav.tabs a + a, nav.lenses a + a { margin-left: 0; }
nav.tabs a.on { color: var(--ink); border-bottom-color: var(--accent); }
nav.lenses { display: flex; align-items: center; flex-wrap: wrap; gap: .3rem; padding-bottom: .3rem; }
nav.lenses .lab { font: 700 .62rem/1 var(--mono); letter-spacing: .1em; color: var(--muted); margin-right: .15rem; }
nav.lenses a { font-size: .76rem; padding: .18rem .6rem; border-radius: 999px; border: 1px solid var(--line);
  color: var(--ink); text-decoration: none; }
nav.lenses a.on { background: var(--ink); color: var(--paper); border-color: var(--ink); }
section.callout { margin: 0 0 .55rem; padding: .5rem .85rem; border-radius: 10px; border: 1px solid var(--blue);
  background: var(--blue-soft); }
section.callout h2 { margin: 0 0 .2rem; font-size: .92rem; }
section.callout ol { margin: 0; padding-left: 1.1rem; font-size: .84rem; }
section.callout p { margin: .2rem 0 0; }
section.stage { position: relative; }
section.stage > input { position: absolute; opacity: 0; pointer-events: none; }
.zoombar { position: absolute; left: .55rem; top: .5rem; z-index: 2; display: flex; border: 1px solid var(--line);
  border-radius: 8px; overflow: hidden; background: var(--paper); }
.zoombar label { padding: .12rem .55rem; font: 600 .74rem/1.4 var(--mono); color: var(--muted); cursor: pointer; }
.zoombar label + label { border-left: 1px solid var(--line); }
#z-out:checked ~ .zoombar label[for="z-out"], #z-100:checked ~ .zoombar label[for="z-100"],
#z-in:checked ~ .zoombar label[for="z-in"] { background: var(--ink); color: var(--paper); }
#z-out:focus-visible ~ .zoombar label[for="z-out"], #z-100:focus-visible ~ .zoombar label[for="z-100"],
#z-in:focus-visible ~ .zoombar label[for="z-in"] { outline: 3px solid var(--accent); outline-offset: -3px; }
#z-out:checked ~ div.canvas svg.flow { zoom: .8; }
#z-in:checked ~ div.canvas svg.flow { zoom: 1.25; }
div.canvas { overflow: auto; border: 1px solid var(--line); border-radius: 12px; background: var(--paper); }
svg.flow { display: block; max-width: none; font-family: var(--sans); }
svg.flow .gd { fill: var(--gd); }
svg.flow .lane { fill: var(--lane); opacity: .55; }
svg.flow .lane.alt { fill: var(--lane-alt); opacity: .75; }
svg.flow .lsep { stroke: var(--line); }
svg.flow .ln { font: 600 10px var(--mono); fill: var(--muted); }
svg.flow .lt { font: 800 11px var(--sans); letter-spacing: .08em; fill: var(--ink); }
svg.flow .lc { font: 9.5px var(--sans); fill: var(--muted); }
svg.flow .ch { font: 700 10px var(--mono); letter-spacing: .12em; fill: var(--muted); }
svg.flow .cs { font: 10px var(--sans); fill: var(--muted); }
svg.flow .cs.now { fill: var(--accent); font-weight: 700; }
svg.flow .nowcol { fill: var(--now); stroke: var(--accent); stroke-opacity: .35; stroke-dasharray: 4 5; }
svg.flow .node { --tone: var(--muted); --soft: var(--neutral-soft); cursor: pointer; }
svg.flow .node .box { fill: var(--paper); stroke: var(--tone); stroke-width: 1.4; }
svg.flow .node .halo { fill: none; stroke: var(--tone); stroke-width: 2; stroke-opacity: .35; }
svg.flow .node .ibox { fill: var(--soft); }
svg.flow .node .ico { fill: none; stroke: var(--tone); stroke-width: 1.6; stroke-linecap: round; stroke-linejoin: round; }
svg.flow .node .t { font: 650 11px var(--sans); fill: var(--ink); }
svg.flow .node .s { font: 10px var(--sans); fill: var(--muted); }
svg.flow .node .s.q { font-style: italic; fill: var(--ink); opacity: .85; }
svg.flow .node .m { font: 9px var(--mono); fill: var(--muted); }
svg.flow .node .chip { fill: var(--soft); }
svg.flow .node .ct { font: 700 8.5px var(--mono); letter-spacing: .04em; fill: var(--tone); }
svg.flow .node .badge { fill: var(--paper); stroke: var(--tone); }
svg.flow .node .bt { font: 700 8.5px var(--mono); fill: var(--tone); }
svg.flow .node .dl { stroke: var(--line); stroke-width: 1.2; }
svg.flow .node .dot { stroke-width: 1.3; fill: transparent; stroke: var(--line); }
svg.flow .node .dot.d-ok { fill: var(--green); stroke: var(--green); }
svg.flow .node .dot.d-fail { fill: var(--red); stroke: var(--red); }
svg.flow .node .dot.d-run { fill: var(--blue); stroke: var(--blue); }
svg.flow .node .dot.d-wait { fill: var(--amber); stroke: var(--amber); }
svg.flow .node .dot.d-unknown { stroke: var(--amber); stroke-dasharray: 2 1.5; }
svg.flow .node .pbg { fill: var(--blue-soft); }
svg.flow .node .pfg { fill: var(--blue); }
svg.flow .node.pass { --tone: var(--green); --soft: var(--green-soft); }
svg.flow .node.done { --tone: var(--ink); --soft: var(--neutral-soft); }
svg.flow .node.fail { --tone: var(--red); --soft: var(--red-soft); }
svg.flow .node.fail .box { fill: var(--red-soft); }
svg.flow .node.awaiting, svg.flow .node.blocked { --tone: var(--amber); --soft: var(--amber-soft); }
svg.flow .node.decision { --tone: var(--accent); --soft: var(--accent-soft); }
svg.flow .node.decision .box { fill: var(--accent-soft); }
svg.flow .node.needs { --tone: var(--amber); --soft: var(--amber-soft); }
svg.flow .node.needs .box { stroke-width: 1.8; }
svg.flow .node.tall.needs .box { fill: var(--amber-soft); }
svg.flow .node.running, svg.flow .node.open { --tone: var(--blue); --soft: var(--blue-soft); }
svg.flow .node.running .box { stroke-width: 1.8; }
svg.flow .node.superseded .box { stroke-dasharray: 5 4; fill: var(--surface); }
svg.flow .node.superseded .t, svg.flow .node.superseded .s { text-decoration: line-through; fill: var(--muted); }
svg.flow .node.open .box, svg.flow .node.aborted .box, svg.flow .node.unknown .box,
svg.flow .node.outside .box { stroke-dasharray: 5 4; }
svg.flow .node.refused { --tone: var(--red); --soft: var(--red-soft); }
svg.flow .node.refused .box { fill: var(--red-soft); stroke-dasharray: 2 3; }
svg.flow .node.future { --tone: var(--line); }
svg.flow .node.future .box { stroke-dasharray: 5 4; fill: transparent; }
svg.flow .node.future .t { fill: var(--muted); }
svg.flow .node.future .ico, svg.flow .node.future .badge { stroke: var(--muted); }
svg.flow .node.future .ct, svg.flow .node.future .bt { fill: var(--muted); }
svg.flow a.node:hover .box { stroke-width: 2.6; }
svg.flow a.node:focus-visible { outline: none; }
svg.flow a.node:focus-visible .box { stroke: var(--accent); stroke-width: 3; }
svg.flow .node.dim { opacity: .2; }
svg.flow .node.sel .box { stroke-width: 3; }
svg.flow .node.cause .box { stroke-width: 2.2; }
svg.flow .edge .line { fill: none; stroke-width: 1.5; stroke-linecap: round; stroke-linejoin: round; }
svg.flow .edge .el { font: 600 9.5px var(--sans); paint-order: stroke; stroke: var(--paper); stroke-width: 4px;
  stroke-linejoin: round; }
svg.flow .edge.flow .line { stroke: var(--muted); }
svg.flow .edge.flow .el, svg.flow .edge.future .el { fill: var(--muted); }
svg.flow .edge.decision .line, svg.flow .edge.answer .line { stroke: var(--accent); stroke-dasharray: 6 5; stroke-width: 1.7; }
svg.flow .edge.decision .el, svg.flow .edge.answer .el { fill: var(--accent); }
svg.flow .edge.ask .line { stroke: var(--amber); stroke-dasharray: 6 5; stroke-width: 1.7; }
svg.flow .edge.ask .el { fill: var(--amber); }
svg.flow .edge.retry .line { stroke: var(--red); stroke-dasharray: 6 5; stroke-width: 1.7; }
svg.flow .edge.retry .el { fill: var(--red); }
svg.flow .edge.future .line { stroke: var(--line); stroke-dasharray: 2 5; }
svg.flow .edge.dim { opacity: .14; }
svg.flow .ah { stroke: none; }
svg.flow .ah-flow { fill: var(--muted); }
svg.flow .ah-decision { fill: var(--accent); }
svg.flow .ah-ask { fill: var(--amber); }
svg.flow .ah-retry { fill: var(--red); }
svg.flow .ah-future { fill: var(--line); }
section.legend { display: flex; flex-wrap: wrap; gap: .35rem 2rem; margin: .5rem 0 0; padding: .45rem .8rem;
  border: 1px solid var(--line-soft); border-radius: 10px; background: var(--surface); }
section.legend ul { list-style: none; display: flex; flex-wrap: wrap; gap: .2rem .95rem; padding: 0; margin: 0; }
section.legend li { font-size: .74rem; display: inline-flex; align-items: center; gap: .35rem; color: var(--muted); }
section.legend .sw { width: 1.25rem; height: .8rem; border-radius: 4px; border: 1.4px solid var(--muted); }
section.legend .pass .sw { border-color: var(--green); background: var(--green-soft); }
section.legend .fail .sw { border-color: var(--red); background: var(--red-soft); }
section.legend .running .sw { border-color: var(--blue); background: var(--blue-soft); }
section.legend .needs .sw { border-color: var(--amber); background: var(--amber-soft); }
section.legend .blocked .sw { border-color: var(--amber); }
section.legend .superseded .sw { border-style: dashed; background: var(--surface); }
section.legend .decision .sw { border-color: var(--accent); background: var(--accent-soft); }
section.legend .future .sw { border-style: dashed; border-color: var(--line); }
section.legend .dots { display: inline-flex; gap: 3px; }
section.legend .dots i { width: 7px; height: 7px; border-radius: 50%; background: var(--green); }
section.legend .dots i:last-child { background: var(--red); }
section.legend .ln { width: 1.6rem; border-top: 2px solid var(--muted); }
section.legend .e-decision .ln { border-top: 2px dashed var(--accent); }
section.legend .e-ask .ln { border-top: 2px dashed var(--amber); }
section.legend .e-retry .ln { border-top: 2px dashed var(--red); }
section.legend .e-future .ln { border-top: 2px dotted var(--line); }
aside.drawer { display: none; position: fixed; top: 12px; right: 12px; bottom: 12px; width: min(400px, calc(100vw - 24px));
  overflow-y: auto; z-index: 20; background: var(--paper); border: 1px solid var(--line); border-radius: 14px;
  box-shadow: var(--shadow); padding: .9rem 1.05rem 1.1rem; }
aside.drawer:target { display: block; }
aside.drawer header { position: relative; padding-right: 2rem; }
aside.drawer .kind { margin: 0; font: 700 .64rem/1.3 var(--mono); letter-spacing: .09em; color: var(--muted); }
aside.drawer h2 { margin: .15rem 0 .35rem; font-size: 1.12rem; line-height: 1.3; }
aside.drawer a.close { position: absolute; right: 0; top: -.2rem; font-size: 1.4rem; line-height: 1; color: var(--muted);
  text-decoration: none; padding: .1rem .35rem; border-radius: 6px; }
aside.drawer a.close:hover { background: var(--neutral-soft); color: var(--ink); }
.dchip { display: inline-block; font: 700 .64rem/1 var(--mono); letter-spacing: .05em; padding: .3rem .55rem;
  border-radius: 999px; background: var(--neutral-soft); color: var(--muted); }
.dchip.pass { background: var(--green-soft); color: var(--green); }
.dchip.running, .dchip.open { background: var(--blue-soft); color: var(--blue); }
.dchip.needs, .dchip.awaiting, .dchip.blocked { background: var(--amber-soft); color: var(--amber); }
.dchip.decision { background: var(--accent-soft); color: var(--accent); }
.dchip.fail, .dchip.refused { background: var(--red-soft); color: var(--red); }
aside.drawer section { margin: .85rem 0 0; }
aside.drawer h3 { margin: 0 0 .3rem; font: 700 .66rem/1.2 var(--mono); letter-spacing: .09em; text-transform: uppercase;
  color: var(--muted); }
aside.drawer p { margin: .25rem 0; font-size: .86rem; }
aside.drawer section.status { padding: .55rem .7rem; border-radius: 10px; border-left: 3px solid var(--line);
  background: var(--surface); }
aside.drawer section.status.pass { border-left-color: var(--green); }
aside.drawer section.status.running, aside.drawer section.status.open { border-left-color: var(--blue); }
aside.drawer section.status.needs, aside.drawer section.status.awaiting,
aside.drawer section.status.blocked { border-left-color: var(--amber); }
aside.drawer section.status.fail, aside.drawer section.status.refused { border-left-color: var(--red); }
aside.drawer section.status.superseded { border-left-color: var(--muted); }
aside.drawer section.status.decision { border-left-color: var(--accent); }
aside.drawer p.status { color: var(--muted); font-size: .78rem; }
aside.drawer blockquote { margin: .3rem 0; padding: .45rem .7rem; border-left: 3px solid var(--line); font-size: .86rem;
  background: var(--surface); border-radius: 0 8px 8px 0; overflow-wrap: anywhere; }
aside.drawer dl { margin: .3rem 0 0; }
aside.drawer dl div { display: grid; grid-template-columns: 6.2rem 1fr; gap: .5rem; padding: .22rem 0;
  border-top: 1px solid var(--line-soft); font-size: .82rem; }
aside.drawer dt { color: var(--muted); }
aside.drawer dd { margin: 0; overflow-wrap: anywhere; }
aside.drawer .fact { grid-template-columns: 6.2rem 1fr; gap: .1rem .5rem; padding: .22rem 0; font-size: .82rem; }
ol.loop { list-style: none; margin: 0; padding: 0; font-size: .83rem; }
ol.loop li { position: relative; padding: .18rem 0 .18rem 1.2rem; }
ol.loop li::before { content: ""; position: absolute; left: .1rem; top: .5rem; width: .55rem; height: .55rem;
  border-radius: 50%; border: 1.5px solid var(--line); }
ol.loop li.ok::before { background: var(--green); border-color: var(--green); }
ol.loop li.fail::before { background: var(--red); border-color: var(--red); }
ol.loop li.run::before { background: var(--blue); border-color: var(--blue); }
ol.loop li.wait::before { background: var(--amber); border-color: var(--amber); }
ol.loop li.unknown::before { border-color: var(--amber); border-style: dashed; }
aside.drawer footer { margin: 1rem 0 0; display: flex; flex-direction: column; gap: .3rem; font-size: .84rem; }
aside.drawer .answer { margin: .8rem 0 0; padding: .7rem .75rem; border: 1px solid var(--amber); border-radius: 10px;
  background: var(--amber-soft); }
aside.drawer .answer h3 { color: var(--amber); }
aside.drawer form.answer label { display: block; margin: 0 0 .35rem; font-size: .78rem; color: var(--muted); }
aside.drawer textarea { width: 100%; font: .86rem var(--sans); color: var(--ink); background: var(--paper);
  border: 1px solid var(--line); border-radius: 8px; padding: .4rem .5rem; resize: vertical; }
aside.drawer .actions { display: flex; align-items: center; gap: .5rem; margin: .45rem 0 .1rem; }
aside.drawer button { font: 650 .84rem var(--sans); border-radius: 8px; padding: .4rem .9rem; cursor: pointer; }
aside.drawer button.send { color: #fff; background: var(--amber); border: 1px solid var(--amber); }
aside.drawer button.preview { color: var(--amber); background: var(--paper); border: 1px solid var(--amber); }
aside.drawer button:disabled { opacity: .45; cursor: not-allowed; }
@media (prefers-color-scheme: dark) { aside.drawer button.send { color: #1a1300; } }
ul.board { display: grid; gap: .7rem; max-width: 64rem; margin: .8rem 0 0; }
ul.board > li.task { margin: 0; padding: .65rem .9rem .5rem; border: 1px solid var(--line);
  border-left: 4px solid var(--line); border-radius: 12px; }
ul.board > li.task[data-tone="needs"] { border-left-color: var(--amber); }
ul.board > li.task[data-tone="running"] { border-left-color: var(--blue); }
ul.board > li.task[data-tone="fail"] { border-left-color: var(--red); }
ul.board > li.task[data-tone="pass"] { border-left-color: var(--green); }
a.tkname { color: var(--ink); text-decoration: none; }
a.tkname:hover strong, a.tkname:focus-visible strong { text-decoration: underline; }
li.task > span.muted { margin-left: .45rem; }
svg.rail { display: block; margin: .35rem 0 .1rem; max-width: 100%; height: auto; }
svg.rail .rl { stroke-width: 1.8; fill: none; }
svg.rail .rl.flow { stroke: var(--muted); }
svg.rail .rl.future { stroke: var(--line); stroke-dasharray: 2 4; }
svg.rail .rd { stroke-width: 1.8; fill: var(--paper); stroke: var(--line); }
svg.rail .rd.pass, svg.rail .rd.done { stroke: var(--green); fill: var(--green-soft); }
svg.rail .rd.fail { stroke: var(--red); fill: var(--red-soft); }
svg.rail .rd.running { stroke: var(--blue); fill: var(--blue); }
svg.rail .rd.needs { stroke: var(--amber); fill: var(--amber); }
svg.rail .rd.awaiting { stroke: var(--amber); fill: var(--amber-soft); }
svg.rail .rd.future, svg.rail .rd.unknown, svg.rail .rd.outside { stroke-dasharray: 3 3; }
svg.rail .rd-halo { fill: none; stroke-width: 1.8; stroke-opacity: .35; }
svg.rail .rd-halo.running { stroke: var(--blue); }
svg.rail .rd-halo.needs { stroke: var(--amber); }
svg.rail .rt { font: 600 10.5px var(--sans); fill: var(--ink); }
svg.rail .rt.future, svg.rail .rt.unknown { fill: var(--muted); font-weight: 500; }
svg.rail .rt.fail { fill: var(--red); }
svg.rail .rt.running { fill: var(--blue); }
svg.rail .rt.needs { fill: var(--amber); }
p.tkstat { margin: 0; display: flex; gap: .7rem; flex-wrap: wrap; align-items: center; font-size: .82rem; }
.st.running { color: var(--blue); font-weight: 600; }
.st.fail { color: var(--red); font-weight: 600; }
.st.needs { color: var(--amber); font-weight: 600; }
.st.pass { color: var(--green); font-weight: 600; }
span.need { background: var(--amber-soft); color: var(--amber); font-weight: 700; padding: .08rem .5rem; border-radius: 999px; }
p.meta { margin: .3rem 0 0; font-size: .76rem; color: var(--muted); }
p.meta .key, p.meta .state, p.meta .last { font-size: inherit; }
body[data-paused="yes"] p.live::after { content: " Updates paused while you write an answer."; font-weight: 700; }
@media (prefers-reduced-motion: no-preference) {
  aside.drawer:target { animation: flow-slide .18s ease-out; }
  body[data-version] svg.flow .node .halo, body[data-version] svg.rail .rd-halo {
    animation: flow-halo 1.6s ease-in-out infinite; }
  body[data-version] svg.flow .node .dot.d-run, body[data-version] span.live-badge .pulse,
  body[data-version] a.needs .nd { animation: flow-blink 1.4s ease-in-out infinite; }
  body[data-version] svg.flow .edge.into-running .line { stroke-dasharray: 6 5; }
  body[data-version] svg.flow .edge.decision .line, body[data-version] svg.flow .edge.answer .line,
  body[data-version] svg.flow .edge.ask .line, body[data-version] svg.flow .edge.into-running .line {
    animation: flow-march 1.2s linear infinite; }
  @keyframes flow-halo { 0%, 100% { stroke-opacity: .55; } 50% { stroke-opacity: .06; } }
  @keyframes flow-blink { 0%, 100% { opacity: 1; } 50% { opacity: .35; } }
  @keyframes flow-march { to { stroke-dashoffset: -22; } }
  @keyframes flow-slide { from { transform: translateX(16px); opacity: 0; } to { transform: none; opacity: 1; } }
}
@media (max-width: 40rem) {
  main.wide { padding: .6rem 1rem 3rem; }
}
"""


# ---------- live: process checks (the governance plan's §4.2, step A2) ----------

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


# ---------- live: locks and run states (§4.1, all five rules) ----------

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


# ---------- live: the server skeleton, shared with step B (pairing, session, Host and Origin checks, headers) ----------

WRITE_HEADER = "X-Concord-Govern"
WRITE_LIMIT = 1024 * 1024      # bytes of a write request's body the server reads at most
SECURITY_HEADERS = (("Content-Security-Policy", CSP), ("X-Content-Type-Options", "nosniff"),
                    ("Referrer-Policy", "no-referrer"), ("Cache-Control", "no-store"), ("X-Frame-Options", "DENY"))
PAIR_PATH = re.compile(r"/pair/([A-Za-z0-9_-]{1,128})")


@dataclass
class Response:
    status: int
    content_type: str = "text/plain; charset=utf-8"
    body: bytes = b""
    headers: Dict[str, str] = field(default_factory=dict)


def text_response(status: int, text: str, headers: Optional[Dict[str, str]] = None) -> Response:
    return Response(status, "text/plain; charset=utf-8", (text + "\n").encode("utf-8"), dict(headers or {}))


class GovernServer(ThreadingHTTPServer):
    """The loopback server: it binds 127.0.0.1:port (0: the system picks one), makes one pairing code, and keeps the
    session tokens it issued. Paired GET requests go to app.get(path) -> Response."""
    daemon_threads = True

    def __init__(self, port: int, app):
        self.app = app
        self.code = secrets.token_urlsafe(24)
        self.code_used = False
        self.sessions: List[str] = []
        self.guard = threading.Lock()
        super().__init__(("127.0.0.1", port), Handler)
        self.port = self.server_address[1]
        self.hosts = frozenset(("127.0.0.1:%d" % self.port, "localhost:%d" % self.port))
        self.origins = frozenset("http://" + host for host in self.hosts)
        self.cookie = "govern_%d" % self.port

    def pairing_url(self) -> str:
        return "http://127.0.0.1:%d/pair/%s" % (self.port, self.code)

    def redeem(self, code: str) -> Optional[str]:
        """A new session token for the pairing code, once; None for a wrong or used code."""
        with self.guard:
            if self.code_used or not hmac.compare_digest(code.encode(), self.code.encode()):
                return None
            self.code_used = True
            token = secrets.token_urlsafe(32)
            self.sessions.append(token)
            return token

    def paired(self, cookie_header: str) -> bool:
        token = None
        for part in (cookie_header or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == self.cookie:
                token = value
        if not token:
            return False
        with self.guard:
            return any(hmac.compare_digest(token.encode(), s.encode()) for s in self.sessions)


class Handler(BaseHTTPRequestHandler):
    """Every response carries SECURITY_HEADERS. Order for GET: the Host header must be one of the server's own
    (DNS rebinding), then /pair/<code> (the one route without a session; it serves no task data), then the paired
    session, then app.get(path). Any other method is a write: it needs the Host check, the paired session, the
    X-Concord-Govern: 1 header and the server's own Origin (403 otherwise). Adding routes: a read route goes in the
    app's get(path) -> Response; a write route (step B's POST /tasks/T/decisions) is the app's optional
    write(method, path, body) -> Response, which the handler calls only once every check above has passed, with the
    path without its query and the body (at most WRITE_LIMIT bytes, by Content-Length; 413 beyond, 400 for a
    Content-Length that is not a number). An app without write (A2's) answers 405 to every write."""
    server_version = "govern"
    sys_version = ""

    def log_message(self, format, *args):     # quiet: the owner's terminal shows the pairing URL, not a request log
        pass

    def end_headers(self):
        for name, value in SECURITY_HEADERS:
            self.send_header(name, value)
        super().end_headers()

    def _send(self, resp: Response) -> None:
        self.send_response(resp.status)
        self.send_header("Content-Type", resp.content_type)
        self.send_header("Content-Length", str(len(resp.body)))
        for name, value in resp.headers.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(resp.body)

    def _host_ok(self) -> bool:
        hosts = self.headers.get_all("Host") or []
        return len(hosts) == 1 and hosts[0] in self.server.hosts

    def do_GET(self):
        if not self._host_ok():
            return self._send(text_response(403, "refused: the Host header is not this server's"))
        if not self.path.startswith("/"):
            return self._send(text_response(400, "bad request target"))
        path = self.path.split("?", 1)[0]
        pairing = PAIR_PATH.fullmatch(path)
        if pairing:
            token = self.server.redeem(pairing.group(1))
            if token is None:
                return self._send(text_response(403, "refused: this pairing code is wrong or was used"))
            return self._send(text_response(303, "paired", {
                "Location": "/", "Set-Cookie": "%s=%s; Path=/; HttpOnly; SameSite=Strict" % (self.server.cookie, token)}))
        if not self.server.paired(self.headers.get("Cookie", "")):
            return self._send(text_response(403, "refused: this browser is not paired; open the pairing URL the "
                                                 "server printed in the owner's terminal"))
        try:
            resp = self.server.app.get(path)
        except Exception:
            traceback.print_exc()
            resp = text_response(500, "internal error")
        self._send(resp)

    def _write(self):
        if not self._host_ok():
            return self._send(text_response(403, "refused: the Host header is not this server's"))
        if (not self.server.paired(self.headers.get("Cookie", "")) or self.headers.get(WRITE_HEADER) != "1"
                or self.headers.get("Origin") not in self.server.origins):
            return self._send(text_response(403, "refused: a write needs the paired session, the %s header and this "
                                                 "server's Origin" % WRITE_HEADER))
        write = getattr(self.server.app, "write", None)
        if write is None:
            return self._send(text_response(405, "the live view has no write route", {"Allow": "GET"}))
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return self._send(text_response(400, "bad Content-Length"))
        if length < 0 or length > WRITE_LIMIT:
            return self._send(text_response(413, "the request body is larger than %d bytes" % WRITE_LIMIT))
        body = self.rfile.read(length) if length else b""
        try:
            resp = write(self.command, self.path.split("?", 1)[0], body)
        except Exception:
            traceback.print_exc()
            resp = text_response(500, "internal error")
        self._send(resp)

    do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = _write


def observation_log_path() -> str:
    """${XDG_STATE_HOME:-~/.local/state}/concord/observations.jsonl; an XDG_STATE_HOME that is not absolute is
    ignored, as the XDG base directory specification says."""
    base = os.environ.get("XDG_STATE_HOME") or ""
    if not os.path.isabs(base):
        base = os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "concord", "observations.jsonl")


def serve(args) -> int:
    """`serve [--repo DIR] [--port N] [--poll S] [--probe S]`: exit 2 for a poll or probe interval that is not above
    0 or is above 3600, a --repo outside git, an observation log inside the records or the Git metadata, or a port
    it cannot listen on; else print the records and URL, the observation log and the pairing URL (in that order,
    flushed) and serve until SIGTERM or SIGINT (exit 0). It reads the records and probes once before it prints the
    pairing URL; then the monitor keeps the view current: it reads the records every poll interval and probes every
    probe interval."""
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


# ---------- live: the record cache (step A2, phase 3) ----------

def _file_stamp(path: str) -> Optional[tuple]:
    """(st_mtime_ns, st_size, st_ino) of os.stat(path); None when that raises OSError."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


class RecordCache:
    """Live records read again cheaply at each poll. load() returns what load_records(root, False, git_dir) returns
    for the same disk, but keeps a folder's RunFolder from its last read while its records cannot have changed.

    load(fresh):
    - The candidate folders are the subfolders of root that load_records takes (name not starting with ".", not in
      NOT_A_RUN, os.path.isdir), in name order. A missing or unreadable root gives empty Records, as load_records.
    - The stamp of a folder is the tuple (st_mtime_ns, st_ino) of os.stat(folder) followed by (st_mtime_ns,
      st_size, st_ino) of os.stat(<folder>/meta.json), or by None when that second stat raises OSError. An atomic
      write (a temp file renamed into place, Concord 3.4) changes the folder's mtime; Concord 3.3.0 rewrites
      meta.json in place at a verdict, which only the meta.json part shows. A folder whose own os.stat raises
      OSError is skipped.
    - A folder is read again with read_run(path) when it was never read, when its stamp differs from the stamp of
      its last read, or when its name is in `fresh` (the monitor passes the runs that are still live: their
      output.log grows in place); otherwise the RunFolder object of its last read is reused as it is.
    - Classification at every load, as load_records: a PR_FOLDER name goes to pr_folders whatever it holds; any
      other folder goes to runs only while os.path.isfile(<folder>/state.json); a folder that is neither is not
      listed.
    - drift.json: its stamp is (st_mtime_ns, st_size, st_ino) of os.stat(<root>/drift.json). While the stamp is
      unchanged the previous parse is reused, else _json_object is called again. drift_path, drift and the problem
      "drift.json: not a JSON object" follow load_records exactly: the problem is reported at every load while the
      file does not parse, and with no drift.json, drift is {} and drift_path "".
    - plan_reads and reports are listed at every load, exactly as load_records lists them.
    - Folders that are no longer candidates are forgotten (their cache entries deleted).
    - generation (an int attribute, 0 before the first load): each load compares the new Records with the previous
      load's on runs and pr_folders (lists of RunFolder compared with ==, which compares every field; a reused
      object compares equal at once), drift, drift_path, plan_reads, reports and problems. When any differs, or on
      the first load, generation grows by one.
    The returned Records has snapshot False, captured None, snapshot_plans {} and git_dir as given. Reads only;
    never raises for a missing root or for a folder that vanishes between the listing and its read."""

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
        """drift.json as load_records gives it, parsed again only when its stamp changed."""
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
        """The run and PR-gate folders, in name order; each folder is read again only when its stamp changed or its
        name is in `fresh`, and the cache keeps only the folders of this load."""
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


# ---------- live: the monitor and the observation log (step A2, phase 4) ----------

SETTLED = ("not-launched", "close-incomplete", "abort-recorded-gone", "abort-recorded-end-unverified")
PROBED = ("open", "abort-recorded", "close-incomplete")   # A1 slugs whose live state needs the lock and the probes


def settled(slug: str) -> bool:
    """True for a live state whose records change only through a new file or a meta.json write, which RecordCache's
    stamps show: a slug in SETTLED, or one starting with "closed". Every other run is read again at each poll."""
    return slug in SETTLED or slug.startswith("closed")


def target_sig(t: Target) -> tuple:
    """What makes a probe target new: (key, pid, group, json.dumps(recorded, sort_keys=True) or None when recorded
    is None). A run whose launch record now names its executor and its identity gives a new signature."""
    return (t.key, t.pid, t.group, None if t.recorded is None else json.dumps(t.recorded, sort_keys=True))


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


class ObservationLog:
    """The live view's only file (observation_log_path()): one JSON object per line, appended. A line is
    {"v": 1, "event": E, "records": R, "item": I, "kind": K, "run": RUN, "task": T, "first_observed": F,
    "since": S, "at": A, "present_at_start": P, "reason": W}, where E is "first" (the failure is observed for the
    first time; P true when it was already there at the monitor's first cycle, else false; W ""), "stretch" (a new
    stretch of observation starts; W "monitor start" after a restart or "probe gap" after a gap between probes; P
    null) or "cleared" (the item stopped being open; W "no longer applies" when its condition is gone, or
    "resolved by <run id>"; P null); R is the records root, resolved; I, K, RUN, T, F and S come from the
    SilentItem (F and S in epoch seconds); A is the time of the event."""

    def __init__(self, path: str, records: str):
        """path: the log file; records: the records root this monitor serves, resolved (serve passes
        os.path.realpath(root): a --repo through a symbolic link, or a linked worktree, whose git common dir git
        prints resolved, reach the same records by another path, and a restart must find their lines). Lines of
        other records stay in the file and are ignored."""
        self.path = path
        self.records = records
        self._warned = False

    def restore(self) -> Dict[str, float]:
        """{item id: first_observed} for each item of these records whose last line (in file order) is a "first" or
        a "stretch" line; an item whose last line is "cleared" is left out. A line is skipped when it does not
        parse as a JSON object, when its "records" is not this records root, or when it lacks a str "item", an
        "event" among the three events or a number "first_observed" (num()). A missing or unreadable file: {}."""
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
        """Append one line (see the class): json.dumps(line, sort_keys=True) and "\\n", after os.makedirs of the
        parent folder (exist_ok=True); the file is opened in append mode and closed after the line. Never raises:
        on OSError it prints "govern.py: warning: cannot write the observation log <path>: <error>; going on
        without it" to stderr the first time only, and drops the line."""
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


@dataclass
class Published:
    """What one monitor cycle publishes. The routes read the latest one and never the monitor's working state."""
    version: int                  # grows by one whenever a page would change (Monitor.cycle step 8)
    observed: float               # wall time (time.time()) at the start of the cycle
    probed: Optional[float]       # wall time of the last scheduled probe round
    poll: float
    probe: float
    root: str                     # the records root
    proj: Projection              # project() of the records (no live overlay: overlay() adds it)
    live: Dict[str, LiveState]    # {run id: live state} of every run in proj.records.runs
    runs: Dict[str, Tuple[RunFolder, RunAtCutoff]]   # {run id: (its RunFolder, place_run(run, observed, observed))}
    items: List[SilentItem]       # a copy (dataclasses.replace) of every tracked item, open or resolved, by item id


class Monitor:
    """Keeps the live view current (§4.1 to §4.3). serve() runs cycle() once before it prints the pairing URL, then
    start() runs it every `poll` seconds on a daemon thread. The order inside a cycle is fixed, so that a run that
    closes normally never shows a false end: a 3.4 close writes meta.json and report.md before it releases the lock,
    and the dispatcher exits after that.

    __init__(root, common, poll, probe, log, inject): root is the records root, common the git common dir, log an
    ObservationLog, inject the test probe file (Prober(inject)). It makes a RecordCache(root, common), a Prober, one
    cids dict for project(), a threading.Lock guarding the published state and a threading.Event to stop.

    cycle() -> Published:
    1. now = time.time(); count the cycle. The first cycle also sets first_at = now and restored = log.restore().
       Read the locks: read_locks(common).
    2. Scheduled probe round, when due: on the first cycle, when now - probed >= probe, or when now < probed (the
       clock went back). There is a gap when probed is set and (now - probed > 2 * probe or now < probed). The
       targets are self.targets(<the previous cycle's records>, locks, now), [] on the first cycle; verdicts =
       prober.round(targets) (a new dict, so that targets that vanished are dropped); seen = {target_sig(t) for t
       in targets}; probed = now.
    3. Read the records: records = cache.load(fresh), fresh being the run ids whose live state in the previous cycle
       is not settled().
    4. New targets at once: of self.targets(records, locks, now), those whose target_sig is not in seen are probed
       now (prober.round(new)); their verdicts are added to verdicts and their signatures to seen. A run that
       appeared this cycle, or whose launch record now names its executor, is never shown as not probed yet.
    5. Projection: when cache.generation differs from the generation of the last projection, proj =
       project(records, now, now, cids) with the monitor's one cids dict; otherwise the previous proj is kept.
    6. Live states, for each run in records.runs: f = place_run(run, now, now); holder, lock_ok =
       find_holder(locks, run); launch = read_launch(run) when run_state(f)[0] is in PROBED, else None; ls =
       live_state(f, run, holder, lock_ok, launch, verdicts, nothing_since.get(run id), now, probe). Rule 5's
       grace: when ls.slug is "ended-not-recorded" and the run is not in nothing_since, or now is earlier than
       nothing_since[run id] (the clock went back), set nothing_since[run id] = now and compute ls again with that
       first_seen (it is then provisional); for any other slug, drop the run from nothing_since. Runs that are no
       longer in records.runs are dropped from nothing_since.
    7. Silent items. A run whose ls.silent is not "" and whose ls.provisional is False, and whose RunView is in one
       of proj's tasks, has the item "silent-<ls.silent>-<run id>": kind ls.silent, that task's id, the RunView's
       phase. It is resolved (open question Q2) by the first RunView in that task's runs (oldest first) with the
       same phase (not None), phase_run True, verdict "PASS" and a started later than the failed run's (both not
       None); resolved_by is that run's id. Then, in item id order:
       - an item not tracked yet: when it is resolved, track it with open False, that resolved_by, first_observed
         and since now, present_at_start False, and write nothing; else when restored holds its id (pop it), track
         it with that first_observed, since now and present_at_start False, and write a "stretch" line with reason
         "monitor start"; else track it with first_observed = since = now and present_at_start = (this is the first
         cycle, or kind is "ended-not-recorded" and nothing_since[run id] == first_at), and write a "first" line;
       - a tracked open item that is now resolved: open False, resolved_by set, and a "cleared" line with reason
         "resolved by <run id>";
       - a tracked open item, in a cycle with a gap (step 2): since = now, and a "stretch" line with reason
         "probe gap";
       - a tracked item that this cycle does not give (its condition is gone): forget it, and when it was open
         write a "cleared" line with reason "no longer applies".
    8. Version: the signature is (the generation of the projection, the sorted (run id, slug, label, detail,
       provisional) of every live state, the sorted (item id, open, resolved_by, first_observed, since) of every
       tracked item, and the stamp (st_mtime_ns, st_size, st_ino) of <root>/governance/decisions.jsonl, or None
       when that os.stat raises OSError). When it differs from the last cycle's signature, version grows by one;
       the first cycle gives version 1.
    9. Publish a Published (copies of the items) under the lock, and return it. Keep records, the live states and
       the rest for the next cycle.

    start(): a daemon threading.Thread that loops: it waits on stop_event for poll seconds, or less when the next
    probe round is due sooner (probed + probe - time.time(), at least 0), returns once stop_event is set, and runs
    cycle() otherwise. So probe rounds keep their interval when poll is longer than probe, and a probe gap means a
    real stall (the machine slept). An exception in a cycle prints its traceback.format_exc() to stderr when it
    differs from the last one printed, and the loop goes on with the last published state. stop(): sets stop_event
    and joins the thread (timeout 5 s) when it was started. latest(): the last Published (under the lock), None
    before the first cycle."""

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
        self.verdicts: Dict[str, Verdict] = {}     # {target key: Verdict} of the last round and the new targets since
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
        """The processes to probe: for each run in records.runs whose run_state(place_run(run, now, now))[0] is in
        PROBED, the values of run_roles(run, holder, read_launch(run)), holder from find_holder(locks, run); in run
        order, then role order."""
        out: List[Target] = []
        for run in records.runs:
            if run_state(place_run(run, now, now))[0] not in PROBED:
                continue
            holder, _ = find_holder(locks, run)
            out.extend(run_roles(run, holder, read_launch(run)).values())
        return out

    def cycle(self) -> Published:
        now = time.time()                                                      # step 1
        first = self.cycles == 0
        self.cycles += 1
        if first:
            self.first_at = now
            self.restored = self.log.restore()
        locks = read_locks(self.common)

        gap = False                                                            # step 2
        if self.probed is None or now < self.probed or now - self.probed >= self.probe:
            gap = self.probed is not None and (now - self.probed > 2 * self.probe or now < self.probed)
            targets = [] if self.records is None else self.targets(self.records, locks, now)
            self.verdicts = self.prober.round(targets)
            self.seen = {target_sig(t) for t in targets}
            self.probed = now

        fresh = [rid for rid, ls in self.live.items() if not settled(ls.slug)]   # step 3
        records = self.cache.load(fresh)

        new = [t for t in self.targets(records, locks, now) if target_sig(t) not in self.seen]   # step 4
        if new:
            self.verdicts.update(self.prober.round(new))
            self.seen.update(target_sig(t) for t in new)

        if self.proj_gen != self.cache.generation:                             # step 5
            self.proj = project(records, now, now, self.cids)
            self.proj_gen = self.cache.generation
        proj = self.proj

        runs: Dict[str, Tuple[RunFolder, RunAtCutoff]] = {}                    # step 6
        live: Dict[str, LiveState] = {}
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
        listed = {run.run_id for run in records.runs}
        self.nothing_since = {rid: t for rid, t in self.nothing_since.items() if rid in listed}

        views: Dict[str, Tuple[RunView, TaskView]] = {}                        # step 7
        for t in proj.tasks:
            for rv in t.runs:
                views[rv.run_id] = (rv, t)
        current: Dict[str, SilentItem] = {}
        for rid, ls in live.items():
            if not ls.silent or ls.provisional or rid not in views:
                continue
            rv, t = views[rid]
            resolved = ""
            if rv.phase is not None and rv.started is not None:
                for other in t.runs:
                    if (other.phase == rv.phase and other.phase_run is True and other.verdict == "PASS"
                            and other.started is not None and other.started > rv.started):
                        resolved = other.run_id
                        break
            item_id = "silent-%s-%s" % (ls.silent, rid)
            current[item_id] = SilentItem(item_id, ls.silent, rid, t.task_id, rv.phase, now, now, False, True,
                                          resolved)
        for item_id in sorted(set(current) | set(self.tracked)):
            cand = current.get(item_id)
            old = self.tracked.get(item_id)
            if old is None:
                if cand.resolved_by:
                    cand.open = False
                    self.tracked[item_id] = cand
                elif item_id in self.restored:
                    cand.first_observed = self.restored.pop(item_id)
                    cand.present_at_start = False
                    self.tracked[item_id] = cand
                    self.log.write("stretch", cand, now, "monitor start")
                else:
                    cand.present_at_start = first or (cand.kind == "ended-not-recorded"
                                                      and self.nothing_since.get(cand.run_id) == self.first_at)
                    self.tracked[item_id] = cand
                    self.log.write("first", cand, now, "")
            elif cand is None:
                del self.tracked[item_id]
                if old.open:
                    self.log.write("cleared", old, now, "no longer applies")
            elif old.open and cand.resolved_by:
                old.open = False
                old.resolved_by = cand.resolved_by
                self.log.write("cleared", old, now, "resolved by %s" % cand.resolved_by)
            elif old.open and gap:
                old.since = now
                self.log.write("stretch", old, now, "probe gap")

        stamp = _file_stamp(os.path.join(self.root, "governance", "decisions.jsonl"))   # step 8
        sig = (self.proj_gen,
               tuple(sorted((rid, ls.slug, ls.label, ls.detail, ls.provisional) for rid, ls in live.items())),
               tuple(sorted((k, it.open, it.resolved_by, it.first_observed, it.since)
                            for k, it in self.tracked.items())),
               stamp)
        if sig != self.signature:
            self.version += 1
            self.signature = sig

        pub = Published(version=self.version, observed=now, probed=self.probed, poll=self.poll, probe=self.probe,
                        root=self.root, proj=proj, live=dict(live), runs=runs,
                        items=[replace(self.tracked[k]) for k in sorted(self.tracked)])   # step 9
        with self.lock:
            self.published = pub
        self.records = records
        self.live = live
        return pub

    def latest(self) -> Optional[Published]:
        with self.lock:
            return self.published

    def start(self) -> None:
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
    """The /state document: {"v": 1, "version": pub.version, "observed": pub.observed, "probed": pub.probed,
    "poll": pub.poll, "probe": pub.probe, "items": [{"id": item_id, "kind": kind, "task": task_id, "run": run_id,
    "first_observed": first_observed, "since": since} for each OPEN item of pub.items, in item id order]}."""
    return {"v": 1, "version": pub.version, "observed": pub.observed, "probed": pub.probed, "poll": pub.poll,
            "probe": pub.probe,
            "items": [{"id": it.item_id, "kind": it.kind, "task": it.task_id, "run": it.run_id,
                       "first_observed": it.first_observed, "since": it.since}
                      for it in sorted((i for i in pub.items if i.open), key=lambda i: i.item_id)]}


class LiveApp:
    """The routes of the live view (GovernServer calls get(path) for a paired GET; the query is already stripped).
    Each request reads monitor.latest() once and renders from that Published; nothing here changes the monitor.
    Before the first publication (latest() is None) every route answers 503 "the first read of the records has not
    finished".

    Routes ("T" a task id of the overlaid projection, else 404; "D" a decision id matching DECISION_ID in full):
    - "/state": 200, state_json(pub) as json.dumps(..., sort_keys=True), "application/json; charset=utf-8".
    - "/assets/govern.css": GOVERN_CSS + LIVE_CSS, "text/css; charset=utf-8"; "/assets/live.js": LIVE_JS,
      "text/javascript; charset=utf-8".
    - "/" and "/index.html": 200, the inbox (_inbox_page of the overlaid projection) with the context of task
      "_inbox", "text/html; charset=utf-8".
    - "/tasks/T" and "/tasks/T/": 302 to "/tasks/T/flow.html" (step A3).
    - "/tasks/T/flow.html" (step A3): flow_page with the same context as the task page; "/tasks/T/why-<nid>.html":
      flow_page with the lens on node nid, 404 when nid is no node of the flow.
    - "/tasks/T/index.html": 200, _task_page with the context of T and its decisions (read_decisions).
    - "/tasks/T/sessions/unknown" and "/tasks/T/sessions/unknown/": 302 to ".../index.html" when T has runs, else 404.
    - "/tasks/T/sessions/unknown/index.html": 200, _session_page when T has runs, else 404.
    - "/tasks/T/decisions/D": 200, decision_page for the record of read_decisions(root) whose id is D and task is T
      (the first one in file order), else 404.
    - "/evidence/T/K": 200, the first EVIDENCE_CAP bytes of the file registered under K for T, as they are,
      "text/plain; charset=utf-8"; 404 when K is not registered for T, or the file is no longer a regular file.
    - "/assets/decide.js" (step B): DECIDE_JS, "text/javascript; charset=utf-8"; "/assets/govern.css" ends
      with DECIDE_CSS.
    - "/tasks/T/decide" and "/tasks/T/decide/aN" (step B): the control page (_decide). The task page and the
      decision page of a task that takes decisions (resolve_ticket) get its ticket in their context, and the
      task page its assignment tree (_views).
    - any other path: 404 "not found".
    Writes (step B): write(method, path, body).

    The overlaid projection and the registry are computed once per published version: self.cached holds
    (version, overlay(pub), evidence_registry(...)), replaced under self.lock when pub.version differs. A page is
    rendered with LIVE set to its LiveContext and reset afterwards, in a finally."""

    def __init__(self, monitor: Monitor):
        self.monitor = monitor
        self.lock = threading.Lock()
        self.cached: Optional[Tuple[int, Projection, Dict[str, Dict[str, str]]]] = None
        self.commit_lock = threading.Lock()   # step B: file_lock is re-entrant per process, so two threads'
                                              # commits would both pass the decision lock without this one

    def _view(self, pub: Published) -> Tuple[Projection, Dict[str, Dict[str, str]]]:
        with self.lock:
            if self.cached is None or self.cached[0] != pub.version:
                proj = overlay(pub)
                self.cached = (pub.version, proj, evidence_registry(proj, pub.root))
            return self.cached[1], self.cached[2]

    def _ctx(self, pub: Published, registry: Dict[str, Dict[str, str]], task_id: str,
             decisions: Optional[List[dict]] = None, script: str = "/assets/live.js",
             ticket: Optional["TicketRef"] = None,
             assignments: Optional[List["AssignmentView"]] = None) -> "LiveContext":
        return LiveContext(task_id, {path: key for key, path in registry.get(task_id, {}).items()}, pub.version,
                           int(pub.poll * 1000), pub.observed, pub.probed, time.time(), pub.root,
                           list(decisions or []), script, ticket, assignments)

    def _html(self, ctx: "LiveContext", render) -> Response:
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
            return Response(302, headers={"Location": base + "/flow.html"})          # step A3, Q1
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
        if WRITE_ROUTE.fullmatch(path):              # step B: the decision routes take POST only
            return text_response(405, "this route takes POST only", {"Allow": "POST"})
        pub = self.monitor.latest()
        if pub is None:
            return text_response(503, "the first read of the records has not finished")
        if path == "/state":
            return Response(200, "application/json; charset=utf-8",
                            json.dumps(state_json(pub), sort_keys=True).encode("utf-8"))
        if path == "/assets/govern.css":
            return Response(200, "text/css; charset=utf-8", (GOVERN_CSS + LIVE_CSS + DECIDE_CSS + FLOW_CSS).encode("utf-8"))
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
    def _views(ref: Optional["TicketRef"], proj: Projection) -> Optional[List["AssignmentView"]]:
        """The task page's assignment tree: assignment_views(ref, proj); None when ref is None or the backend stops
        (SystemExit), so the page shows no assignments section rather than failing."""
        if ref is None:
            return None
        try:
            return assignment_views(ref, proj)
        except SystemExit:
            return None

    def _decide(self, pub: Published, proj: Projection, registry: Dict[str, Dict[str, str]], t: TaskView,
                selected: Optional[str]) -> Response:
        """/tasks/T/decide (depth 2) and /tasks/T/decide/aN (depth 3, aN preselected): the control page, rendered
        with the context script /assets/decide.js; 404 when T takes no decisions or aN is not one of its
        assignments; 500 when the backend stops."""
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
        """Step B's write routes. Handler._write calls it only once the Host, the paired session, the
        X-Concord-Govern header and the server's Origin have passed, with the path without its query and the body
        (at most WRITE_LIMIT bytes).
        - POST /tasks/T/decisions/preview: 200, the impact preview (preview_section of impact()) as an HTML
          fragment, "text/html; charset=utf-8"; it records nothing.
        - POST /tasks/T/decisions: commit_decision(ref.checkout, ref.plan, request) under self.commit_lock, the
          request being the body with source "owner-page"; commit_answer maps the result (201 with Location, 200,
          409, 422, 400).
        Either path: another method 405 (Allow: POST; get gives a GET the same answer); before the first publication
        503; a T that resolve_ticket does not resolve 404; a body that is not a UTF-8 JSON object, holds text that
        UTF-8 cannot encode (a lone surrogate escape such as \\ud800), or holds a field outside DECISION_FIELDS (the
        preview) or COMMIT_FIELDS (the commit), 400, and nothing is recorded; a SystemExit from the backend 500. The
        preview answers its errors as plain text, the commit as JSON {"status": "error", "error", "message",
        "link": null}, which the page shows. Any other path: 405 (Allow: GET), A2's answer to a write."""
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
            backend().test_pause("commit-lock")      # inert unless a test sets CONCORD_TEST_PAUSE (concord.py)
            with self.commit_lock:
                result = backend().commit_decision(ref.checkout, ref.plan, dict(request, source="owner-page"))
        except SystemExit:
            return bad(500, "the backend stopped; its message is in the server's terminal")
        return commit_answer(ref, result)


# ---------- live: pages (step A2, phase 5) ----------

@dataclass
class LiveContext:
    """What a live page needs beyond the projection. LiveApp sets it (LIVE.set, then LIVE.reset) only while it
    renders one page; with no context (the static view) every render function gives A1's output unchanged."""
    task_id: str                  # the task whose registered records the page may link ("_inbox" for the inbox)
    evidence: Dict[str, str]      # {absolute path: key} of the records registered for task_id
    version: int
    poll_ms: int                  # int(poll * 1000)
    observed: float
    probed: Optional[float]
    now: float                    # time.time() when the page is rendered (elapsed facts)
    root: str                     # the records root
    decisions: List[dict] = field(default_factory=list)   # the task's decisions, on its task page only
    script: str = "/assets/live.js"   # the page's one script; the control page's is /assets/decide.js (step B)
    ticket: Optional["TicketRef"] = None   # step B: the task takes decisions (resolve_ticket)
    assignments: Optional[List["AssignmentView"]] = None   # step B: the task page's assignment tree


LIVE = contextvars.ContextVar("govern_live", default=None)


def live_ctx() -> Optional[LiveContext]:
    """The LiveContext of the page being rendered in this thread; None for the static view."""
    return LIVE.get()


LIVE_TONE = {"closing": "amber", "holder-unverified": "amber", "opened-unverified": "amber", "unknown": "amber",
             "abort-recorded-end-unverified": "amber", "holder-gone": "red", "ended-not-recorded": "red",
             "close-incomplete": "red", "abort-recorded-executor-running": "red"}
EVIDENCE_CAP = 8 * 1024 * 1024        # bytes of a record the evidence route serves at most
TASK_ROUTE = re.compile(r"/tasks/([0-9a-f]{16}|unmatched)(/.*)?")
EVIDENCE_ROUTE = re.compile(r"/evidence/([0-9a-f]{16}|unmatched|_inbox)/([0-9a-f]{16})")
DECISION_ID = re.compile(r"d[0-9]{1,9}")


def live_banner(ctx: LiveContext) -> Raw:
    """<p class="live" data-version=V>Live view: records <span class="observed" data-observed=ISO>observed at
    TIME</span>, processes probed at <span class="probed">TIME</span>. This page updates itself every N s.</p>,
    TIME by fmt_time (the probed span holds "not yet" when ctx.probed is None), ISO by iso(ctx.observed), N =
    format(ctx.poll_ms / 1000, "g"). Built with h() and join(). On a page whose script is not live.js (step B's
    control page) the last sentence is instead: This page does not update itself, so nothing you type is lost;
    reload it to see newer records."""
    if ctx.script == "/assets/live.js":
        tail = ". This page updates itself every %s s." % format(ctx.poll_ms / 1000, "g")
    else:
        tail = ". This page does not update itself, so nothing you type is lost; reload it to see newer records."
    return h("p", {"class": "live", "data-version": str(ctx.version)},
             "Live view: records ",
             h("span", {"class": "observed", "data-observed": iso(ctx.observed)}, "observed at " + fmt_time(ctx.observed)),
             ", processes probed at ",
             h("span", {"class": "probed"}, fmt_time(ctx.probed) if ctx.probed is not None else "not yet"),
             tail)


def overlay(pub: Published) -> Projection:
    """A deep copy of pub.proj with the live view's additions: copy.deepcopy(pub.proj, {id(pub.proj.records):
    pub.proj.records}) (the Records are shared, never copied); pub.proj itself is never changed.
    For each task, for each RunView whose run id is in pub.live (ls below):
    - slug, label and detail from ls; tone "amber" when ls.provisional, else LIVE_TONE.get(slug), else
      STATE_TONE.get(slug, "neutral"); provisional = ls.provisional;
    - its "state" fact: value = label, followed by ": " + detail when detail is not ""; observed = True; its source,
      field and when stay as they are.
    Then each PhaseView with runs gets as status the label of its newest run (the RunView whose anchor is
    ph.runs[-1]). Then the task's silent items: for each item of pub.items whose task_id is the task's, in item id
    order, Item(item_id, "silent", "Phase <phase, or 'unknown'>: <the live label of its run>", open, resolved_by,
    run_id, facts) with these facts: a copy of the run's "state" fact as changed above; Fact("first_observed",
    "First observed", fmt_time(first_observed) + (" (already present when the monitor started)" when
    present_at_start), <the state fact's source>); Fact("since", "Observed since", fmt_time(since), <the state
    fact's source>). They go after the task's "fail" items and before its "drift-block" item. Last, phase 6:
    add_progress(<the copy>, pub): elapsed time against the estimate in the Passes block of the plan file in the
    task's checkout (a plan read leaves that block out), and usage. Returns the copy."""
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
    """{task id: {key: absolute path}}, plus the entry "_inbox": the records each page may serve through
    /evidence/<task id>/<key>. For each task: the source of every fact in its facts, in each of its items' facts,
    in each of its phases' facts and in each of its runs' facts, the report.md and meta.json of each of its runs and
    _folder_source of each PR review whose gate record names one of them (the flow drawers' facts), and
    <root>/governance/decisions.jsonl. For "_inbox": _folder_source(proj, run id) of each PR review. A path is registered, under the key
    sha16(os.path.abspath(path)), only when it is servable: os.lstat shows a regular file (stat.S_ISREG; a symbolic
    link is not one, and a path whose lstat raises OSError is not servable) and either its os.path.realpath lies
    inside os.path.realpath(root) (compare with a trailing os.sep) or it is the task's mandate_source (the plan
    file the phases come from)."""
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


def read_decisions(root: str) -> List[dict]:
    """The decision records step B appends to <root>/governance/decisions.jsonl, in file order (records.read_jsonl):
    each record with a str "id" and a str "task", as the dispatcher's task_decisions reads them. A missing or
    unreadable file gives []."""
    return [record for record in records.read_jsonl(os.path.join(root, "governance", "decisions.jsonl"))
            if isinstance(record.get("id"), str) and isinstance(record.get("task"), str)]


def decision_page(proj: Projection, d: dict) -> str:
    """The read-only page of one of step B's decisions, at /tasks/<task>/decisions/<id> (depth 3; A2 adds no
    control): page("Decision <id>", 3, cutoff_banner(proj), body). The body: a nav with the links "../index.html"
    ("Task") and "../../../index.html" ("Open items"); h1 "Decision <id>: <kind>"; then one fact_html per field the
    record holds, each Fact(name, label, value, <root>/governance/decisions.jsonl, "id " + <id>), in this order:
    kind ("Kind": the kind, or for a refusal "refusal of a <request_kind> request" when request_kind is a str),
    text ("Text"), source ("Source": "the owner, on the governance page" for "owner-page", "relayed by the agent"
    for "relayed", else the value as it is), channel ("Channel": for an object with a str mode, as concord.py's
    channel() writes it, "<mode> (<reason>)", with ", workspace <cmux_workspace>" after the reason when that is a str,
    e.g. "advisory (no enforced approval exists)", and "<mode>" alone when the reason is not a str), assignment
    ("Assignment"), phase ("Phase": a relayed refusal names it), seq ("Sequence": "none (never committed)" for null),
    expected_seq
    ("Expected sequence"), at ("Recorded at": fmt_time(num(at))), release_condition ("Release condition"), hold
    ("Hold"), scope ("Scope"), affected ("Affected": a list joined with ", "), refused ("Refused"). A value that is
    a str is shown as it is, a number with str(); any other value with json.dumps(value, sort_keys=True). All text
    goes through h() and fact_html (plain text, never markup). Step B: with a live context whose ticket is set,
    the facts are followed by states_section(ctx.ticket, d)."""
    src = os.path.join(proj.records.root, "governance", "decisions.jsonl")
    kind = d.get("kind")

    def shown(value) -> str:
        if isinstance(value, str):
            return value
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
        return json.dumps(value, sort_keys=True)

    def fact(name: str, label: str, value: str) -> Fact:
        return Fact(name, label, value, src, "id " + d["id"])

    facts: List[Fact] = []
    if "kind" in d:
        if kind == "refusal" and isinstance(d.get("request_kind"), str):
            facts.append(fact("kind", "Kind", "refusal of a %s request" % d["request_kind"]))
        else:
            facts.append(fact("kind", "Kind", shown(kind)))
    if "text" in d:
        facts.append(fact("text", "Text", shown(d["text"])))
    if "source" in d:
        source = d["source"]
        value = ("the owner, on the governance page" if source == "owner-page"
                 else "relayed by the agent" if source == "relayed" else shown(source))
        facts.append(fact("source", "Source", value))
    if "channel" in d:
        channel = d["channel"]
        if isinstance(channel, dict) and isinstance(channel.get("mode"), str):
            value = channel["mode"]
            if isinstance(channel.get("reason"), str):
                workspace = channel.get("cmux_workspace")
                value += " (%s%s)" % (channel["reason"],
                                      ", workspace " + workspace if isinstance(workspace, str) else "")
        else:
            value = shown(channel)
        facts.append(fact("channel", "Channel", value))
    if "assignment" in d:
        facts.append(fact("assignment", "Assignment", shown(d["assignment"])))
    if "phase" in d:
        facts.append(fact("phase", "Phase", shown(d["phase"])))
    if "seq" in d:
        facts.append(fact("seq", "Sequence", "none (never committed)" if d["seq"] is None else shown(d["seq"])))
    if "expected_seq" in d:
        facts.append(fact("expected_seq", "Expected sequence", shown(d["expected_seq"])))
    if "at" in d:
        facts.append(fact("at", "Recorded at", fmt_time(num(d["at"]))))
    if "release_condition" in d:
        facts.append(fact("release_condition", "Release condition", shown(d["release_condition"])))
    if "hold" in d:
        facts.append(fact("hold", "Hold", shown(d["hold"])))
    if "scope" in d:
        facts.append(fact("scope", "Scope", shown(d["scope"])))
    if "affected" in d:
        affected = d["affected"]
        value = ", ".join(shown(x) for x in affected) if isinstance(affected, list) else shown(affected)
        facts.append(fact("affected", "Affected", value))
    if "refused" in d:
        facts.append(fact("refused", "Refused", shown(d["refused"])))
    nav = h("nav", None, h("a", {"href": "../index.html"}, "Task"),
            h("a", {"href": "../../../index.html"}, "Open items"))
    kind_text = kind if isinstance(kind, str) else "unknown kind"
    ctx = live_ctx()
    states = states_section(ctx.ticket, d) if ctx is not None and ctx.ticket is not None else None   # step B
    body = join(nav, h("h1", None, "Decision %s: %s" % (d["id"], kind_text)), *[fact_html(f) for f in facts],
                states)
    return page("Decision %s" % d["id"], 3, cutoff_banner(proj), body)


LIVE_CSS = """\
.live { margin: 0; padding: .6rem 1.5rem; background: var(--surface); border-bottom: 1px solid var(--line);
  color: var(--muted); font-size: .9rem; }
.live[data-lost="yes"] { background: var(--amber-soft); color: var(--ink); }
span.src { font-size: .8rem; color: var(--muted); grid-column: 2; }
article.run[data-provisional="yes"] { border-left-style: dashed; }
li.decision { margin: .35rem 0; }
@media (max-width: 40rem) {
  .live { padding: .6rem 1rem; }
  span.src { grid-column: 1; }
}
"""
LIVE_JS = """\
(function () {
  "use strict";
  // The page script of the live view (served at /assets/live.js). It polls /state; when the version moves it fetches
  // the page and swaps its main part and its banner for the parts it parsed, as nodes, keeping the flow map's zoom,
  // scroll and open drawer; between versions it updates the observed and elapsed texts and the progress bars. No swap
  // happens while an answer box holds text, has focus or waits for the server (body[data-paused]). An answer box
  // previews the owner's words through step B's preview route and sends them with the preview's sequence and key.
  // Every text it sets is plain text (textContent).
  var version = Number(document.body.getAttribute("data-version") || "0");
  var pollMs = Number(document.body.getAttribute("data-poll-ms")) || 2000;

  function fmt(epoch) {
    return new Date(epoch * 1000).toISOString().slice(0, 19).replace("T", " ") + " UTC";
  }

  function since(el) {
    return Math.max(0, Date.now() / 1000 - Number(el.getAttribute("data-elapsed-since")));
  }

  function elapsed(el) {
    var seconds = since(el);
    var m = Math.floor(seconds / 60);
    var s = Math.floor(seconds % 60);
    var est = el.getAttribute("data-estimate");
    el.textContent = "elapsed " + m + " min " + (s < 10 ? "0" : "") + s + " s" +
      (est ? " of " + est + " min estimated" : ", no estimate in the plan's Passes block");
  }

  function tick(state) {
    var stamps = document.querySelectorAll("[data-observed]");
    for (var i = 0; i < stamps.length; i++) {
      stamps[i].textContent = "observed at " + fmt(state.observed);
      stamps[i].setAttribute("data-observed", new Date(state.observed * 1000).toISOString().slice(0, 19) + "Z");
    }
    var probed = document.querySelector("p.live span.probed");
    if (probed) {
      probed.textContent = state.probed ? fmt(state.probed) : "not yet";
    }
    var clocks = document.querySelectorAll("span[data-elapsed-since]");
    for (var j = 0; j < clocks.length; j++) {
      elapsed(clocks[j]);
    }
    var bars = document.querySelectorAll("rect.pfg");
    for (var k = 0; k < bars.length; k++) {
      var est = Number(bars[k].getAttribute("data-estimate-min")) * 60;
      var part = est > 0 ? Math.min(1, since(bars[k]) / est) : 0;
      bars[k].setAttribute("width", String(Math.round(Number(bars[k].getAttribute("data-full")) * part)));
    }
  }

  function paused() {
    var boxes = document.querySelectorAll("form.answer");
    for (var i = 0; i < boxes.length; i++) {
      var text = boxes[i].querySelector("textarea");
      if (boxes[i].hasAttribute("data-busy") || (text && (text.value !== "" || text === document.activeElement))) {
        return true;
      }
    }
    return false;
  }

  function swap(state) {
    return fetch(location.pathname, {credentials: "same-origin", cache: "no-store"}).then(function (res) {
      if (!res.ok) {
        tick(state);
        return null;
      }
      return res.text().then(function (text) {
        var doc = new DOMParser().parseFromString(text, "text/html");
        var main = document.getElementById("main");
        var banner = document.querySelector("p.live");
        var newMain = doc.getElementById("main");
        var newBanner = doc.querySelector("p.live");
        if (!main || !banner || !newMain || !newBanner) {
          throw new Error("the page has no live parts");
        }
        if (paused()) {
          tick(state);
          return null;
        }
        var zoom = document.querySelector("input[name=zoom]:checked");
        var canvas = document.querySelector("div.canvas");
        var left = canvas ? canvas.scrollLeft : 0;
        var top = canvas ? canvas.scrollTop : 0;
        var pageX = window.scrollX;
        var pageY = window.scrollY;
        main.replaceWith(document.importNode(newMain, true));
        banner.replaceWith(document.importNode(newBanner, true));
        document.title = doc.title;
        version = Number(doc.body.getAttribute("data-version") || "0");
        document.body.setAttribute("data-version", String(version));
        var kept = zoom ? document.getElementById(zoom.id) : null;
        if (kept) {
          kept.checked = true;
        }
        canvas = document.querySelector("div.canvas");
        if (canvas) {
          canvas.scrollLeft = left;
          canvas.scrollTop = top;
        }
        // Only an open drawer is re-targeted (its :target died with the old node); the page keeps its scroll.
        var open = null;
        if (location.hash.indexOf("#d-") === 0) {
          try {
            open = document.getElementById(decodeURIComponent(location.hash.slice(1)));
          } catch (err) {
            open = null;
          }
        }
        if (open && open.matches("aside.drawer")) {
          location.replace(location.hash);
        }
        window.scrollTo(pageX, pageY);
        return null;
      });
    });
  }

  function poll() {
    fetch("/state", {credentials: "same-origin", cache: "no-store"}).then(function (res) {
      if (!res.ok) {
        throw new Error("state " + res.status);
      }
      return res.json();
    }).then(function (state) {
      var banner = document.querySelector("p.live");
      if (banner) {
        banner.removeAttribute("data-lost");
      }
      var hold = paused();
      document.body.setAttribute("data-paused", hold ? "yes" : "no");
      if (state.version !== version && !hold) {
        return swap(state);
      }
      tick(state);
      return null;
    }).catch(function () {
      var banner = document.querySelector("p.live");
      if (banner) {
        banner.setAttribute("data-lost", "yes");
      }
    }).then(function () {
      setTimeout(poll, pollMs);
    });
  }

  function post(url, body) {
    return fetch(url, {method: "POST", credentials: "same-origin", cache: "no-store",
      headers: {"Content-Type": "application/json", "X-Concord-Govern": "1"}, body: body});
  }

  function say(box, message) {
    var out = box.querySelector("p.result");
    if (out) {
      out.textContent = message;
    }
  }

  function proposal(box) {
    return JSON.stringify({kind: box.getAttribute("data-kind"), assignment: box.getAttribute("data-assignment"),
      text: box.querySelector("textarea").value});
  }

  function busy(box, request) {
    box.setAttribute("data-busy", "yes");
    return request.then(function () {
      box.removeAttribute("data-busy");
    });
  }

  function preview(box) {
    var send = box.querySelector("button.send");
    var text = proposal(box);
    send.disabled = true;
    return busy(box, post(box.getAttribute("data-preview"), text).then(function (res) {
      return res.text().then(function (body) {
        if (!res.ok) {
          say(box, "The preview failed: HTTP " + res.status + " " + body);
          return;
        }
        var fresh = new DOMParser().parseFromString(body, "text/html").getElementById("preview");
        var slot = box.querySelector("div.preview-slot");
        if (!fresh || !slot) {
          say(box, "The preview failed: the answer holds no preview.");
          return;
        }
        var shown = document.importNode(fresh, true);
        shown.removeAttribute("id");
        while (slot.firstChild) {
          slot.removeChild(slot.firstChild);
        }
        slot.appendChild(shown);
        box.previewed = text;
        box.seq = Number(fresh.getAttribute("data-expected-seq"));
        box.key = fresh.getAttribute("data-key");
        send.disabled = fresh.getAttribute("data-ready") !== "yes";
        say(box, send.disabled ? "This answer cannot be sent; see the preview." : "");
      });
    }).catch(function () {
      say(box, "No answer from the server; nothing was previewed.");
    }));
  }

  function send(box) {
    var button = box.querySelector("button.send");
    button.disabled = true;
    if (!box.previewed || proposal(box) !== box.previewed) {
      say(box, "The answer changed since the preview; preview again.");
      return null;
    }
    var body = JSON.parse(box.previewed);
    body.expected_seq = box.seq;
    // After a send that got no answer, the same words keep that send's key even through a new preview: if the lost
    // send landed, the backend answers duplicate instead of recording the decision twice.
    body.key = box.lost && box.lost.text === box.previewed ? box.lost.key : box.key;
    var sent = {text: box.previewed, key: body.key};
    return busy(box, post(box.getAttribute("data-commit"), JSON.stringify(body)).then(function (res) {
      return res.text().then(function (text) {
        var answer = null;
        try {
          answer = JSON.parse(text);
        } catch (err) {
          answer = null;
        }
        if (answer && typeof answer === "object" && typeof answer.status === "string") {
          say(box, typeof answer.message === "string" ? answer.message : "Answer: " + answer.status);
          box.lost = null;
          if (answer.status === "committed" || answer.status === "duplicate") {
            box.querySelector("textarea").value = "";
          }
        } else {
          say(box, "The server refused the request: HTTP " + res.status + " " + text);
        }
        box.previewed = null;
      });
    }).catch(function () {
      box.lost = sent;
      button.disabled = false;
      say(box, "No answer from the server. Send again, or a new preview of the same words, keeps the same key, so " +
          "it cannot record the answer twice.");
    }));
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest ? event.target.closest("form.answer button") : null;
    if (button && !button.disabled) {
      var box = button.closest("form.answer");
      if (button.classList.contains("preview")) {
        preview(box);
      } else if (button.classList.contains("send")) {
        send(box);
      }
    }
  });
  document.addEventListener("input", function (event) {
    var box = event.target.closest ? event.target.closest("form.answer") : null;
    if (box && box.previewed && proposal(box) !== box.previewed) {
      box.querySelector("button.send").disabled = true;
    }
  });
  document.addEventListener("submit", function (event) {
    if (event.target.matches && event.target.matches("form.answer")) {
      event.preventDefault();
    }
  });

  setTimeout(poll, pollMs);
})();
"""


# ---------- live: progress and usage (step A2, phase 6) ----------

RUNNING = ("executor-running", "dispatcher-active", "holder-unverified", "opened-unverified")
PENDING = RUNNING + ("closing",)      # a run that may still write its closing record
PASSES_HEAD = re.compile(r"^#{1,6}\s*Passes\b.*$", re.I | re.M)
PASS_LINE = re.compile(r"Phase\s+(\d+(?:\.\d+)*)\s+\S+\s+(\d+(?:\.\d+)?)\s*min")


def pass_estimates(text: str) -> Dict[str, float]:
    """{phase key: estimated minutes} from the plan's Passes block: the text after the first PASSES_HEAD line up to
    the next HEADING line, or the end; each PASS_LINE match gives the key group(1) and float(group(2)); the first
    match of a key wins. No Passes heading: {}."""
    head = PASSES_HEAD.search(text)
    if head is None:
        return {}
    rest = text[head.end():]
    stop = HEADING.search(rest)
    block = rest if stop is None else rest[:stop.start()]
    found: Dict[str, float] = {}
    for m in PASS_LINE.finditer(block):
        found.setdefault(m.group(1), float(m.group(2)))
    return found


def elapsed_text(seconds: float, estimate: Optional[float]) -> str:
    """"elapsed M min SS s of E min estimated": M the whole minutes, SS the remaining whole seconds as two digits,
    E format(estimate, "g"); with estimate None, "elapsed M min SS s, no estimate in the plan's Passes block".
    Negative seconds (a clock that went back) count as 0. Example: elapsed_text(95.7, 20.0) == "elapsed 1 min 35 s of
    20 min estimated"."""
    whole = int(max(0.0, seconds))
    minutes, secs = divmod(whole, 60)
    text = "elapsed %d min %02d s" % (minutes, secs)
    if estimate is None:
        return text + ", no estimate in the plan's Passes block"
    return text + " of " + format(estimate, "g") + " min estimated"


def run_usage(run: RunFolder, f: RunAtCutoff, slug: str, key: str) -> Tuple[str, Optional[float]]:
    """One run's share of a usage total, for key "executor_cost" or "executor_tokens": ("none", None) for a run
    that was not launched (slug "not-launched": no executor ran); ("known", value) when f.meta_ok and
    num(run.meta[key]) is not None; ("pending", None) when f.meta_file is not True and slug is in PENDING (the run
    may still close); else ("unknown", None)."""
    if slug == "not-launched":
        return "none", None
    meta = run.meta if f.meta_ok and isinstance(run.meta, dict) else {}
    value = num(meta.get(key))
    if value is not None:
        return "known", value
    if f.meta_file is not True and slug in PENDING:
        return "pending", None
    return "unknown", None


def usage_value(entries: List[Tuple[str, Optional[float]]], shown) -> Tuple[str, str]:
    """(value, when) of a usage total over run_usage entries. With known values: shown(their sum), and when names
    the rest, "<_count(n, 'run')> not yet recorded" and "<_count(n, 'run')> unknown" joined by "; " ("" when there
    is no other entry; "none" entries are never named). With none known: "not yet recorded" when an entry is
    pending (when: the unknown part as above, or ""); else "unknown: no closing record of these runs records it"
    when an entry is unknown; else "unknown: no run that started an executor is on record"."""
    pending = sum(1 for tag, _ in entries if tag == "pending")
    unknown = sum(1 for tag, _ in entries if tag == "unknown")
    known = [value for tag, value in entries if tag == "known"]
    unknown_part = _count(unknown, "run") + " unknown" if unknown else ""
    if known:
        rest = "; ".join(part for part in (_count(pending, "run") + " not yet recorded" if pending else "",
                                            unknown_part) if part)
        return shown(sum(known)), rest
    if pending:
        return "not yet recorded", unknown_part
    if unknown:
        return "unknown: no closing record of these runs records it", ""
    return "unknown: no run that started an executor is on record", ""


def add_progress(proj: Projection, pub: Published) -> None:
    """Called by overlay() on its copy, after the live states are applied; changes that copy. For each task:
    Every fact it changes or creates has observed=True (§6: every live fact shows when it was observed).
    - Run usage: each RunView whose run is in pub.runs and whose run_usage(run, f, rv.slug, key)[0] is "pending"
      gets the value "not yet recorded" (and when "") on its fact named key, for key "executor_cost" and
      "executor_tokens".
    - Elapsed: estimates = pass_estimates(<plan text>), the text read as UTF-8 with errors="replace" from the plan
      file in the checkout, os.path.join(t.checkout, t.plan) (the file impact() reads), when the task names both and
      _file() finds that file (as step 6 of project() requires); otherwise, or when it cannot be read, from
      t.mandate_source when it is not ""; {} when no text is read. A plan read leaves the Passes block out
      (concord.py's approval_text: schedule prose that may change without a new approval), so a ticket with an
      approved revision takes its phases from the revision and its estimates from the checkout's plan file. For
      each phase with runs whose newest
      RunView (anchor ph.runs[-1]) has a slug in RUNNING and a started time, append to ph.facts Fact("elapsed",
      "Elapsed", "", <that run's state.json path, run.files["state.json"], else its first file, else run.path>,
      "started", observed=True, elapsed=(started, estimates.get(ph.key))).
    - Phase usage: for each phase with runs, over the run_usage entries of the RunViews whose anchor is in ph.runs
      (runs not in pub.runs are left out): append Fact("phase_cost", "Phase cost", value, source, "executor_cost",
      when) with value and when from usage_value(entries, lambda v: "$" + format(v, ".6g")), and Fact("phase_tokens",
      "Phase tokens", ..., "executor_tokens", ...) with lambda v: str(int(v)). source: the meta.json of the newest
      of those runs whose RunFolder files hold one, else the newest one's state.json, else its first file, else its
      folder.
    - Task usage: Fact("task_cost", "Task cost", ...) and Fact("task_tokens", "Task tokens", ...) the same way over
      every RunView of the task (any kind), appended to t.facts. A task with no run gets neither."""
    def folder_source(folder: Optional[RunFolder]) -> str:
        if folder is None:
            return pub.root
        if "state.json" in folder.files:
            return folder.files["state.json"]
        return folder.files[sorted(folder.files)[0]] if folder.files else folder.path

    def usage_source(folders: List[RunFolder]) -> str:
        for folder in reversed(folders):
            if "meta.json" in folder.files:
                return folder.files["meta.json"]
        return folder_source(folders[-1] if folders else None)

    def usage_facts(dest: List[Fact], prefix: str, label: str, rvs: List[RunView]) -> None:
        rows = [(rv, pub.runs[rv.run_id]) for rv in rvs if rv.run_id in pub.runs]
        source = usage_source([folder for _, (folder, _f) in rows])
        for key, suffix, word, shown in (("executor_cost", "_cost", "cost", lambda v: "$" + format(v, ".6g")),
                                         ("executor_tokens", "_tokens", "tokens", lambda v: str(int(v)))):
            entries = [run_usage(folder, f, rv.slug, key) for rv, (folder, f) in rows]
            value, when = usage_value(entries, shown)
            dest.append(Fact(prefix + suffix, label + " " + word, value, source, key, when, observed=True))

    for t in proj.tasks:
        by_anchor = {rv.anchor: rv for rv in t.runs}
        for rv in t.runs:                                     # run usage: "not yet recorded" while pending
            if rv.run_id not in pub.runs:
                continue
            folder, f = pub.runs[rv.run_id]
            for key in ("executor_cost", "executor_tokens"):
                if run_usage(folder, f, rv.slug, key)[0] != "pending":
                    continue
                for fact in rv.facts:
                    if fact.name == key:
                        fact.value, fact.when, fact.observed = "not yet recorded", "", True
        plan_file = _file(os.path.join(t.checkout, t.plan)) if t.checkout and t.plan else ""
        plan_text = _read_text(plan_file) if plan_file else None
        if plan_text is None and t.mandate_source:     # fallback: the mandate; a plan read has no Passes block
            plan_text = _read_text(t.mandate_source)
        estimates = pass_estimates(plan_text) if plan_text is not None else {}
        for ph in t.phases:
            if not ph.runs:
                continue
            newest = by_anchor.get(ph.runs[-1])
            if newest is not None and newest.slug in RUNNING and newest.started is not None:
                folder = pub.runs[newest.run_id][0] if newest.run_id in pub.runs else None
                ph.facts.append(Fact("elapsed", "Elapsed", "", folder_source(folder), "started", observed=True,
                                     elapsed=(newest.started, estimates.get(ph.key))))
            usage_facts(ph.facts, "phase", "Phase", [by_anchor[a] for a in ph.runs if a in by_anchor])
        if t.runs:
            usage_facts(t.facts, "task", "Task", t.runs)


# ---------- step B: the decision control (the governance plan's §8.5) ----------
#
# The live view's one writable control. A task takes decisions when it resolves to a governed ticket with at least one
# assignment (resolve_ticket). Its task page shows the assignment tree; /tasks/T/decide[/aN] is the control page;
# POST /tasks/T/decisions/preview renders the impact preview and records nothing; POST /tasks/T/decisions commits
# through concord.py's commit_decision. The backend (concord.py) decides: this section reads its records through its
# functions and never reimplements a check.

DECIDE_ROUTE = re.compile(r"/decide(?:/(a[0-9]{1,9}))?")      # the rest of a task path that shows the control page
DECISION_FIELDS = ("kind", "assignment", "text", "scope", "release_condition", "hold")   # what the page proposes
COMMIT_FIELDS = DECISION_FIELDS + ("expected_seq", "key")
COMMIT_STATUS = {"committed": 201, "duplicate": 200, "stale": 409, "refused": 422, "error": 400}
_BACKEND: List[object] = []
_BACKEND_LOCK = threading.Lock()


def backend():
    """concord.py of this folder, loaded once (importlib, module name "concord_backend") and kept; the decision
    control calls its functions and never reimplements them. A load that fails raises."""
    with _BACKEND_LOCK:
        if not _BACKEND:
            import importlib.util
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "concord.py")
            spec = importlib.util.spec_from_file_location("concord_backend", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _BACKEND.append(mod)
        return _BACKEND[0]


@dataclass
class TicketRef:
    """A task that takes decisions: the checkout and plan commit_decision needs, and the records root they resolve
    to (the root the server reads)."""
    task_id: str
    checkout: str
    plan: str
    root: Path                     # realpath of the records root; the backend's functions take it as a Path


def resolve_ticket(pub: "Published", task_id: str) -> Optional[TicketRef]:
    """The ticket of task `task_id` when it takes decisions, else None: the published projection holds the task with
    key kind "ticket" (live records, not a snapshot); its checkout is a directory whose checkout id (read_checkout_id,
    which never creates one) joined with "::" and its plan is the task's key, and sha16 of that key is the task id;
    the checkout's git common dir joined with "concord" is the records root the server reads (compared by realpath);
    and the store holds at least one assignment of the task. Only reads: it never calls concord.py's runs_root, which
    creates folders and sets a global. A SystemExit from the backend counts as None."""
    t = next((t for t in pub.proj.tasks if t.task_id == task_id), None)
    if t is None or t.key_kind != "ticket" or pub.proj.records.snapshot or not t.checkout or not t.plan:
        return None
    cid = read_checkout_id(t.checkout)
    if cid is None or t.key != cid + "::" + t.plan or sha16(t.key) != task_id:
        return None
    common = _git_out(t.checkout, "--git-common-dir")
    if common is None:
        return None
    root = os.path.realpath(os.path.join(os.path.abspath(t.checkout), common, "concord"))
    if root != os.path.realpath(pub.root):
        return None
    root = Path(root)
    try:
        if not backend().task_assignments(root, task_id):
            return None
    except SystemExit:
        return None
    return TicketRef(task_id, os.path.abspath(t.checkout), t.plan, root)


@dataclass
class RunLine:
    """One run of an assignment, as the task page and the impact preview show it."""
    run_id: str
    phase: Optional[str]           # the start state's phase as text (RunView.phase)
    label: str                     # its state label on the live pages (RunView.label)
    verdict: str                   # RunView.verdict ("" when none)
    instruction_rev: Optional[int]  # the start state's instruction_rev; None when it records none
    superseded: bool               # instruction_rev is below the assignment's current revision
    files: List[str]               # meta.json "changed", "created" and "deleted": the str entries, sorted, unique


@dataclass
class AssignmentView:
    """One assignment of the task, with what the backend derives for it now."""
    aid: str
    parent: Optional[str]
    phases: List[str]              # the phase keys of its scope, as text
    label: str                     # the intended worker: the record's label ("" when none)
    rev: int                       # its instruction revision now
    instruction: str               # its effective instruction now
    holds: List[dict]              # its active holds: {"id", "release_condition", "assignment"} (the hold's selection)
    runs: List[RunLine]            # its runs on the task's page, oldest first
    children: List[str]            # the assignments whose parent it is, in record order


def assignment_views(ref: TicketRef, proj: Projection) -> List[AssignmentView]:
    """The task's assignments in record order, b = backend(), from one read of the store:
    - records = b.task_assignments(ref.root, ref.task_id) (a dict in record order); decisions =
      b.task_decisions(ref.root, ref.task_id); derived = b.derive(ref.root, ref.task_id, records, decisions) ({id:
      {"rev", "instruction", "decisions", "holds", "parent", "phases", "label"}}); hold records: the committed
      decisions (b.committed) whose kind is "hold", by id.
    - aid: the id; parent: the record's "parent" when it is a str, else None; phases: [str(p) for p in the record's
      scope["phases"]] (a missing or malformed scope gives []); label: the record's "label" when it is a str, else
      ""; rev and instruction from derive; holds: one dict per id in derive's "holds", in that order: {"id": the id,
      "release_condition": the hold record's "release_condition" (None when absent), "assignment": the hold
      record's "assignment"}; children: the ids whose parent is aid, in record order.
    - runs: the TaskView of proj whose task_id is ref.task_id (no such task: no runs); for each of its RunViews rv
      whose kind is "phase", oldest first, the RunFolder of proj.records.runs (a list) with the same run_id; when
      that folder's state is a dict whose "assignment" equals aid: RunLine(rv.run_id, rv.phase, rv.label,
      rv.verdict, the state's "instruction_rev" when it is an int (not a bool), else None, superseded = that int is
      not None and below rev, files = sorted(set(the str entries of the meta's "changed", "created" and "deleted"
      lists)), [] when meta is None).
    """
    b = backend()
    records = b.task_assignments(ref.root, ref.task_id)
    decisions = b.task_decisions(ref.root, ref.task_id)
    derived = b.derive(ref.root, ref.task_id, records, decisions)
    hold_recs = {r["id"]: r for r in b.committed(decisions) if r.get("kind") == "hold"}
    task = next((t for t in proj.tasks if t.task_id == ref.task_id), None)
    folders = {rf.run_id: rf for rf in proj.records.runs}
    views: List[AssignmentView] = []
    for aid, rec in records.items():
        found = derived.get(aid) or {}
        rev = found.get("rev", 0)
        scope = rec.get("scope")
        phases = ([str(p) for p in scope["phases"]] if isinstance(scope, dict) and isinstance(scope.get("phases"), list)
                  else [])
        holds = [{"id": hid, "release_condition": (hold_recs.get(hid) or {}).get("release_condition"),
                  "assignment": (hold_recs.get(hid) or {}).get("assignment")} for hid in found.get("holds") or []]
        runs: List[RunLine] = []
        for rv in (task.runs if task is not None else []):
            folder = folders.get(rv.run_id) if rv.kind == "phase" else None
            state = folder.state if folder is not None else None
            if not isinstance(state, dict) or state.get("assignment") != aid:
                continue
            irev = state.get("instruction_rev")
            irev = irev if isinstance(irev, int) and not isinstance(irev, bool) else None
            files: List[str] = []
            if isinstance(folder.meta, dict):
                for name in ("changed", "created", "deleted"):
                    entries = folder.meta.get(name)
                    if isinstance(entries, list):
                        files.extend(e for e in entries if isinstance(e, str))
            runs.append(RunLine(rv.run_id, rv.phase, rv.label, rv.verdict, irev,
                                rules.superseded(_at_rev(state), derived), sorted(set(files))))
        views.append(AssignmentView(
            aid, rec.get("parent") if isinstance(rec.get("parent"), str) else None, phases,
            rec.get("label") if isinstance(rec.get("label"), str) else "", rev, str(found.get("instruction") or ""),
            holds, runs, [a for a, r in records.items() if r.get("parent") == aid]))
    return views


@dataclass
class Impact:
    """The impact preview of one proposed decision (§8.5)."""
    proposal: dict                 # the proposal as sent: the DECISION_FIELDS it holds
    latest_seq: int                # the task's latest sequence when the preview was built
    key: str                       # a fresh idempotency key for the commit: secrets.token_hex(16)
    errors: List[str]              # why the request cannot commit (assess_decision)
    refused: List[Tuple[str, str]]  # what the backend will refuse and record: (code, text) (assess_decision)
    views: List[AssignmentView]    # every assignment of the task, in record order
    affected: List[AssignmentView]  # the assignments it would govern, in record order
    independent: List[AssignmentView]  # every other assignment, in record order
    rev_after: Dict[str, int]      # {affected id: its revision once the decision commits}
    recheck: List[RunLine]         # an amend: the affected runs whose PASS stops counting
    credited: List[RunLine]        # the affected runs whose verdict is PASS
    written: List[Tuple[str, str]]  # (run id, file) of each file each affected run wrote
    gate: str                      # "unchanged", "new-revision" or "none"
    estimate: Optional[float]      # the ticket's recorded estimate in minutes (drift.json), None when none
    redo: List[Tuple[str, Optional[float]]]  # an amend: (phase, minutes from the plan's Passes block or None)
    channel: dict                  # the backend's channel(): {"mode", "reason", ...}
    hold: Optional[dict]           # a release: the committed hold it names (assess_decision's "hold")


def impact(ref: TicketRef, proj: Projection, proposal: dict) -> Impact:
    """The impact preview of `proposal` (the request body: some of DECISION_FIELDS), b = backend(); it writes
    nothing and never runs --estimate:
    - assignments = b.task_assignments(ref.root, ref.task_id), decisions = b.task_decisions(ref.root, ref.task_id),
      latest = b.latest_seq(decisions); text = the plan on disk (os.path.join(ref.checkout, ref.plan), read as
      UTF-8; "" when unreadable); (approved, rev) = b.ticket_approved(ref.root, ref.task_id, text).
    - When rev is None, or neither b.governed(approved) nor b.ticket_governed(ref.root, ref.task_id, text) holds
      (the check commit_decision makes first): errors = ["%s has no approved revision with a `Governance: on` line"
      % ref.plan], refused = [], hold = None, affected ids = []. Otherwise found = b.assess_decision(ref.root,
      ref.task_id, ref.plan, approved, rev, assignments, decisions, dict(proposal, key="preview",
      expected_seq=latest, source="owner-page")), and errors, refused, hold and the affected ids are found's
      "errors", "refused" (as tuples), "hold" and "affected".
    - views = assignment_views(ref, proj); affected = the views whose aid is among the affected ids, in record
      order; independent = the other views, in record order.
    - An amend commits a new revision only when it has no errors and no refusals (amends = kind "amend", not
      errors, not refused): rev_after = {v.aid: v.rev + 1 if amends else v.rev} for v in affected.
    - credited: the RunLines of the affected views (view order, then run order) whose verdict is "PASS"; recheck:
      when amends, the credited lines that are not superseded, else [].
    - written: (line.run_id, f) for each file f of each RunLine of the affected views (view order, run order, file
      order).
    - gate: for an amend, "new-revision" when a refused code is "widens", else "unchanged"; for any other kind
      "none".
    - estimate: num() of proj.records.drift["tickets"][ref.task_id]["estimate"] when each step is a dict holding
      it, else None.
    - redo: (line.phase, minutes) for each recheck line whose phase is not None, each phase once, in that order;
      minutes = pass_estimates(text).get(line.phase) (None when absent).
    - channel = b.channel(); key = secrets.token_hex(16); proposal (a copy) and latest_seq as above.
    """
    b = backend()
    assignments = b.task_assignments(ref.root, ref.task_id)
    decisions = b.task_decisions(ref.root, ref.task_id)
    latest = b.latest_seq(decisions)
    try:
        with open(os.path.join(ref.checkout, ref.plan), encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError):
        text = ""
    approved, rev = b.ticket_approved(ref.root, ref.task_id, text)
    if rev is None or not (b.governed(approved) or b.ticket_governed(ref.root, ref.task_id, text)):
        errors = ["%s has no approved revision with a `Governance: on` line" % ref.plan]
        refused: List[Tuple[str, str]] = []
        hold, affected_ids = None, []
    else:
        found = b.assess_decision(ref.root, ref.task_id, ref.plan, approved, rev, assignments, decisions,
                                  dict(proposal, key="preview", expected_seq=latest, source="owner-page"))
        errors = list(found["errors"])
        refused = [tuple(r) for r in found["refused"]]
        hold, affected_ids = found["hold"], list(found["affected"])
    views = assignment_views(ref, proj)
    affected = [v for v in views if v.aid in affected_ids]
    independent = [v for v in views if v.aid not in affected_ids]
    kind = proposal.get("kind")
    amends = kind == "amend" and not errors and not refused
    credited = [line for v in affected for line in v.runs if line.verdict == "PASS"]
    recheck = [line for line in credited if not line.superseded] if amends else []
    minutes = pass_estimates(text)
    redo: List[Tuple[str, Optional[float]]] = []
    for line in recheck:
        if line.phase is not None and line.phase not in [p for p, _ in redo]:
            redo.append((line.phase, minutes.get(line.phase)))
    tickets = proj.records.drift.get("tickets") if isinstance(proj.records.drift, dict) else None
    entry = tickets.get(ref.task_id) if isinstance(tickets, dict) else None
    return Impact(
        proposal=dict(proposal), latest_seq=latest, key=secrets.token_hex(16), errors=errors, refused=refused,
        views=views, affected=affected, independent=independent,
        rev_after={v.aid: v.rev + 1 if amends else v.rev for v in affected}, recheck=recheck, credited=credited,
        written=[(line.run_id, f) for v in affected for line in v.runs for f in line.files],
        gate=("new-revision" if any(code == "widens" for code, _ in refused) else "unchanged") if kind == "amend"
        else "none",
        estimate=num(entry.get("estimate")) if isinstance(entry, dict) else None, redo=redo, channel=b.channel(),
        hold=hold)


def channel_label(ch) -> str:
    """"<mode> (<reason>)" of a channel record or of channel(); "unknown" when it is not a dict with a str mode."""
    if not isinstance(ch, dict) or not isinstance(ch.get("mode"), str):
        return "unknown"
    return "%s (%s)" % (ch["mode"], ch["reason"]) if isinstance(ch.get("reason"), str) else ch["mode"]


def assignments_section(views: List[AssignmentView]) -> Raw:
    """<section class="assignments">: h2 "Assignments"; a p: "Each assignment's instruction is its delegated scope
    followed by the owner's amendments, in order. " followed by h("a", {"href": "decide"}, "Decide on an
    assignment"); then the tree: h("ul", {"class": "assignments"}, ...) holding the root views (parent None, or a
    parent that is not among the views) in record order. Each view is one
    h("li", {"class": "assignment", "data-assignment": aid, "data-parent": parent (None leaves it out),
    "data-revision": str(rev)}, ...) holding, in order:
    - h("span", {"class": "who"}, "<aid>: phase <phases joined with ', '>" + (" (<label>)" when label) +
      ", instruction revision <rev>") ("phase none" when phases is empty);
    - for each hold: " ", h("span", {"class": "hold", "data-hold": id}, "held by <id> (" + ("released by the owner
      only" when release_condition == "owner", "released when phase N passes" for "phase:N", else "release
      condition unknown") + ")");
    - " ", h("a", {"href": "decide/" + aid}, "Decide");
    - when it has runs: h("ul", {"class": "runs"}, *[h("li", {"class": "run", "data-run": run_id, "data-superseded":
      "yes"/"no"}, "<run_id>: <label>" + (", verdict <verdict>" when verdict) + (", superseded (instruction revision
      <instruction_rev>)" when superseded))]);
    - when it has children: a nested h("ul", {"class": "assignments"}, ...) of its children's li, the same way.
    Each view is shown once: a child already shown (a hand-edited parent cycle) is left out. All text goes through
    h() (plain text, never markup)."""
    by_id = {v.aid: v for v in views}
    shown = set()
    roots = [v for v in views if v.parent is None or v.parent not in by_id]

    hold_text = _hold_text

    def node(v: AssignmentView) -> Raw:
        who = "%s: phase %s%s, instruction revision %s" % (
            v.aid, ", ".join(v.phases) if v.phases else "none", " (%s)" % v.label if v.label else "", v.rev)
        parts = [h("span", {"class": "who"}, who)]
        for hold in v.holds:
            parts.append(" ")
            parts.append(h("span", {"class": "hold", "data-hold": hold.get("id")}, hold_text(hold)))
        parts.append(" ")
        parts.append(h("a", {"href": "decide/" + v.aid}, "Decide"))
        if v.runs:
            lines = []
            for r in v.runs:
                text = "%s: %s" % (r.run_id, r.label)
                if r.verdict:
                    text += ", verdict %s" % r.verdict
                if r.superseded:
                    text += ", superseded (instruction revision %s)" % r.instruction_rev
                lines.append(h("li", {"class": "run", "data-run": r.run_id,
                                      "data-superseded": "yes" if r.superseded else "no"}, text))
            parts.append(h("ul", {"class": "runs"}, *lines))
        shown.add(v.aid)
        kids = [by_id[c] for c in v.children if c in by_id and c not in shown]
        shown.update(k.aid for k in kids)
        if kids:
            parts.append(h("ul", {"class": "assignments"}, *[node(k) for k in kids]))
        return h("li", {"class": "assignment", "data-assignment": v.aid, "data-parent": v.parent,
                        "data-revision": str(v.rev)}, *parts)

    return h("section", {"class": "assignments"},
             h("h2", None, "Assignments"),
             h("p", None, "Each assignment's instruction is its delegated scope followed by the owner's amendments, "
                          "in order. ", h("a", {"href": "decide"}, "Decide on an assignment")),
             h("ul", {"class": "assignments"}, *[node(v) for v in roots]))


def decide_page(proj: Projection, t: TaskView, views: List[AssignmentView], selected: Optional[str], ch: dict,
                depth: int) -> str:
    """The control page: page("Decide: " + (t.title or t.task_id), depth, cutoff_banner(proj), body), depth 2 at
    /tasks/T/decide and 3 at /tasks/T/decide/aN (rel = "../" * (depth - 2)). The body, in order:
    - h("nav", None, h("a", {"href": rel + "index.html"}, "Task"), h("a", {"href": "../" * depth + "index.html"},
      "Open items"));
    - h("h1", None, "Decide on " + (t.title or t.task_id));
    - h("p", {"class": "channel"}, "Approval channel: " + channel_label(ch) + ". The backend checks each decision
      again when you commit, and records what this channel cannot take as a refusal.");
    - h("form", {"id": "decide", "data-preview": "/tasks/%s/decisions/preview" % t.task_id, "data-commit":
      "/tasks/%s/decisions" % t.task_id}, ...) holding, in order:
      - h("label", {"for": "assignment"}, "Assignment"), h("select", {"id": "assignment", "name": "assignment"},
        one h("option", {"value": aid, "selected": "selected" for the selected one, else None}, "<aid>: phase
        <phases joined with ', ', or none>" + (" (<label>)" when label) + ", revision <rev>" + (", held by <ids
        joined with ', '>" when held)) per view in record order); the selected one is `selected` when it is a view's aid, else
        the first view;
      - h("fieldset", None, h("legend", None, "Decision"), then for each of ("amend", "change the instruction"),
        ("hold", "hold the work"), ("release", "release a hold"): h("label", None, h("input", {"type": "radio",
        "name": "kind", "value": kind, "checked": "checked" for amend, else None}), " " + text));
      - h("label", {"for": "text"}, "Your words (for an amend, the new instruction)"), h("textarea", {"id": "text",
        "name": "text", "rows": "4"}, "");
      - h("label", {"for": "files"}, "Amend only: restrict the files to (comma-separated; empty keeps the delegated
        files)"), h("input", {"id": "files", "name": "files", "type": "text"});
      - h("label", {"for": "release_condition"}, "Hold only: released when"), h("select", {"id":
        "release_condition", "name": "release_condition"}, h("option", {"value": "owner"}, "the owner releases it
        (an owner hold)"), then per phase key k of t.phases: h("option", {"value": "phase:" + k}, "phase " + k + "
        passes"));
      - h("label", {"for": "hold"}, "Release only: the hold"), h("select", {"id": "hold", "name": "hold"}, one
        h("option", {"value": id, "data-assignment": the hold's assignment}, "<id>: hold on <assignment>" + (", an
        owner hold" when its release_condition is "owner", ", released when phase N passes" for "phase:N", else ",
        release condition unknown"))
        per active hold of the task (the holds of all views, each id once, in view order); none: one
        h("option", {"value": "", "disabled": "disabled"}, "no active hold"));
      - h("button", {"id": "preview-btn", "type": "button"}, "Preview"), h("button", {"id": "commit-btn", "type":
        "button", "disabled": "disabled"}, "Commit");
    - h("section", {"id": "preview", "data-ready": "no"}, h("p", None, "Preview the decision to see its impact
      before you commit."));
    - h("section", {"id": "result", "aria-live": "polite"}).
    The page is rendered with a LiveContext whose script is "/assets/decide.js" (LiveApp sets it)."""
    rel = "../" * (depth - 2)
    ids = [v.aid for v in views]
    chosen = selected if selected in ids else (ids[0] if ids else None)

    def phases_of(v: AssignmentView) -> str:
        return "phase %s" % (", ".join(v.phases) if v.phases else "none")

    options = []
    for v in views:
        text = "%s: %s" % (v.aid, phases_of(v))
        if v.label:
            text += " (%s)" % v.label
        text += ", revision %s" % v.rev
        if v.holds:
            text += ", held by %s" % ", ".join(str(x.get("id")) for x in v.holds)
        options.append(h("option", {"value": v.aid, "selected": "selected" if v.aid == chosen else None}, text))
    kinds = []
    for kind, text in (("amend", "change the instruction"), ("hold", "hold the work"), ("release", "release a hold")):
        kinds.append(h("label", None, h("input", {"type": "radio", "name": "kind", "value": kind,
                                                  "checked": "checked" if kind == "amend" else None}), " " + text))
    conds = [h("option", {"value": "owner"}, "the owner releases it (an owner hold)")]
    for ph in t.phases:
        conds.append(h("option", {"value": "phase:" + ph.key}, "phase " + ph.key + " passes"))
    seen = set()
    holds = []
    for v in views:
        for x in v.holds:
            if x.get("id") in seen:
                continue
            seen.add(x.get("id"))
            cond = x.get("release_condition")
            if cond == "owner":
                tail = ", an owner hold"
            elif isinstance(cond, str) and cond.startswith("phase:"):
                tail = ", released when phase %s passes" % cond[len("phase:"):]
            else:
                tail = ", release condition unknown"
            holds.append(h("option", {"value": x.get("id"), "data-assignment": x.get("assignment")},
                           "%s: hold on %s%s" % (x.get("id"), x.get("assignment"), tail)))
    if not holds:
        holds.append(h("option", {"value": "", "disabled": "disabled"}, "no active hold"))
    title = t.title or t.task_id
    form = h("form", {"id": "decide", "data-preview": "/tasks/%s/decisions/preview" % t.task_id,
                      "data-commit": "/tasks/%s/decisions" % t.task_id},
             h("label", {"for": "assignment"}, "Assignment"),
             h("select", {"id": "assignment", "name": "assignment"}, *options),
             h("fieldset", None, h("legend", None, "Decision"), *kinds),
             h("label", {"for": "text"}, "Your words (for an amend, the new instruction)"),
             h("textarea", {"id": "text", "name": "text", "rows": "4"}, ""),
             h("label", {"for": "files"}, "Amend only: restrict the files to (comma-separated; empty keeps the "
                                          "delegated files)"),
             h("input", {"id": "files", "name": "files", "type": "text"}),
             h("label", {"for": "release_condition"}, "Hold only: released when"),
             h("select", {"id": "release_condition", "name": "release_condition"}, *conds),
             h("label", {"for": "hold"}, "Release only: the hold"),
             h("select", {"id": "hold", "name": "hold"}, *holds),
             h("button", {"id": "preview-btn", "type": "button"}, "Preview"),
             h("button", {"id": "commit-btn", "type": "button", "disabled": "disabled"}, "Commit"))
    body = join(
        h("nav", None, h("a", {"href": rel + "index.html"}, "Task"),
          h("a", {"href": "../" * depth + "index.html"}, "Open items")),
        h("h1", None, "Decide on " + title),
        h("p", {"class": "channel"}, "Approval channel: " + channel_label(ch) + ". The backend checks each decision "
                                     "again when you commit, and records what this channel cannot take as a refusal."),
        form,
        h("section", {"id": "preview", "data-ready": "no"},
          h("p", None, "Preview the decision to see its impact before you commit.")),
        h("section", {"id": "result", "aria-live": "polite"}))
    return page("Decide: " + title, depth, cutoff_banner(proj), body)


def preview_section(imp: Impact) -> Raw:
    """h("section", {"id": "preview", "data-ready": "no" when imp.errors else "yes", "data-expected-seq":
    str(imp.latest_seq), "data-key": imp.key}, ...) holding, in order:
    - h("h2", None, "Impact preview");
    - errors (when any): h("div", {"class": "errors"}, h("p", None, "This request cannot be committed:"),
      h("ul", None, *[h("li", {"class": "error"}, e) for e in imp.errors]));
    - refusals (when any): h("div", {"class": "refusals"}, h("p", None, "The backend will refuse this and record the
      refusal:"), h("ul", None, *[h("li", {"class": "will-refuse", "data-code": code}, text) for code, text in
      imp.refused]));
    - the change: h("div", {"class": "change"}, h("h3", None, "The change"), h("p", None, S), h("blockquote",
      {"class": "words"}, str(proposal "text") or "")) where S is, by proposal["kind"]: amend: "New instruction for
      <assignment> and the assignments below it" + (": files restricted to <files joined with ', '>" when
      proposal["scope"] is a dict whose "files" is a non-empty list); hold: "Hold on <assignment> and the assignments
      below it, released " + ("by the owner only" for "owner", "when phase N passes" for "phase:N", else "under an
      unknown condition"); release: "Release hold <proposal hold>" + (" (on <imp.hold's affected joined with ',
      '>)" when imp.hold is a dict); anything else: "Unknown kind <kind>";
    - who is affected: h("div", {"class": "affected"}, h("h3", None, "Who is affected"), h("ul", None, *[one
      h("li", {"class": "affected", "data-assignment": aid, "data-revision-now": str(rev), "data-revision-after":
      str(imp.rev_after.get(aid, rev))}, "<aid>: phase <phases>" + (" (<label>)" when label) + ", instruction
      revision <rev> → <after>" + (", held by <ids>" when held), RUNS) per affected view])) or, with no affected
      view, h("p", None, "No assignment."); <phases> is the phases joined with ', ', or "none";
      RUNS is h("ul", None, *[h("li", {"class": "run", "data-run": run_id}, "<run_id>: <label>" + (", verdict V"
      when verdict) + (", superseded" when superseded))]) when the view has runs, else None;
    - independent work: h("div", {"class": "independent"}, h("h3", None, "Independent work that continues"),
      h("ul", None, *[h("li", {"class": "independent", "data-assignment": aid}, "<aid>: phase <phases>" + ("
      (<label>)" when label), RUNS)])) or h("p", None, "None.") inside the div when there is none;
    - evidence to check again: h("div", {"class": "recheck"}, h("h3", None, "Evidence to check again"), either
      h("ul", None, *[h("li", {"class": "recheck", "data-run": run_id}, "Phase <phase>, run <run_id>: its PASS
      stops counting once this commits; the phase must pass again")]) or h("p", None, "None: no PASS of the
      affected work stops counting.")); a run whose phase is None shows phase "unknown", here and below;
    - gate cost: h("div", {"class": "gate"}, h("h3", None, "Gate cost"), h("p", {"class": "gate", "data-gate":
      imp.gate}, G)), G for "unchanged": "No approved phase text changes, so no new verifier run or go is needed;
      the amended instruction binds the affected assignments' next runs."; "new-revision": "This widens the
      delegated files: that needs a new plan revision, a verifier APPROVE and the owner's go. Here the backend
      refuses it and records the refusal."; "none" (and any other value): "No gate: a hold stops new runs of the
      affected assignments until it is released, and a release lets them start again.";
    - effects past undoing: h("div", {"class": "undo"}, h("h3", None, "Effects past undoing"), h("p", None, "Files
      already written:"), h("ul", None, *[h("li", {"class": "written", "data-run": run, "data-file": f}, f + " (run
      " + run + ")")]) or h("p", None, "None recorded."), h("p", {"class": "external", "data-recorded": "no"},
      "External actions: not recorded; Concord keeps no record of actions outside the checkout."), h("p", None,
      "Runs already credited:"), h("ul", None, *[h("li", {"class": "credited", "data-run": run_id}, "<run_id>
      (phase <phase>): PASS")]) or h("p", None, "None."));
    - ETA change: h("div", {"class": "eta"}, h("h3", None, "ETA change"), h("p", {"class": "eta", "data-estimate":
      format(imp.estimate, "g") when not None else ""}, ("Recorded estimate: <format(estimate, 'g')> min." when
      not None else "No estimate is recorded.") + " The preview never runs --estimate."), then when imp.redo:
      h("ul", None, *[h("li", {"class": "redo", "data-phase": phase, "data-minutes": format(m, "g") when not None
      else ""}, "Phase <phase> passes again: " + ("<m> min by the plan's Passes block" when not None else "no
      minutes in the plan's Passes block"))]), else h("p", None, "ETA change: unknown."));
    - h("p", {"class": "channel"}, "Approval channel: " + channel_label(imp.channel) + ". The backend checks the
      decision again when you commit.").
    All text goes through h() (plain text, never markup)."""
    prop = imp.proposal if isinstance(imp.proposal, dict) else {}
    kind = prop.get("kind")

    def phases_of(v: AssignmentView) -> str:
        return "phase %s" % (", ".join(v.phases) if v.phases else "none")

    def runs_of(v: AssignmentView):
        if not v.runs:
            return None
        lines = []
        for r in v.runs:
            text = "%s: %s" % (r.run_id, r.label)
            if r.verdict:
                text += ", verdict %s" % r.verdict
            if r.superseded:
                text += ", superseded"
            lines.append(h("li", {"class": "run", "data-run": r.run_id}, text))
        return h("ul", None, *lines)

    def cond_text(cond, owner: str, phase: str, other: str) -> str:
        if cond == "owner":
            return owner
        if isinstance(cond, str) and cond.startswith("phase:"):
            return phase % cond[len("phase:"):]
        return other

    parts = [h("h2", None, "Impact preview")]
    if imp.errors:
        parts.append(h("div", {"class": "errors"}, h("p", None, "This request cannot be committed:"),
                       h("ul", None, *[h("li", {"class": "error"}, e) for e in imp.errors])))
    if imp.refused:
        parts.append(h("div", {"class": "refusals"},
                       h("p", None, "The backend will refuse this and record the refusal:"),
                       h("ul", None, *[h("li", {"class": "will-refuse", "data-code": code}, text)
                                       for code, text in imp.refused])))
    # the change
    if kind == "amend":
        s = "New instruction for %s and the assignments below it" % prop.get("assignment")
        scope = prop.get("scope")
        if isinstance(scope, dict) and isinstance(scope.get("files"), list) and scope["files"]:
            s += ": files restricted to %s" % ", ".join(str(f) for f in scope["files"])
    elif kind == "hold":
        s = "Hold on %s and the assignments below it, released %s" % (
            prop.get("assignment"),
            cond_text(prop.get("release_condition"), "by the owner only", "when phase %s passes",
                      "under an unknown condition"))
    elif kind == "release":
        s = "Release hold %s" % prop.get("hold")
        if isinstance(imp.hold, dict):
            s += " (on %s)" % ", ".join(str(a) for a in (imp.hold.get("affected") or []))
    else:
        s = "Unknown kind %s" % kind
    words = prop.get("text")
    parts.append(h("div", {"class": "change"}, h("h3", None, "The change"), h("p", None, s),
                   h("blockquote", {"class": "words"}, str(words) if words else "")))
    # who is affected
    if imp.affected:
        items = []
        for v in imp.affected:
            after = imp.rev_after.get(v.aid, v.rev)
            text = "%s: %s%s, instruction revision %s \u2192 %s" % (
                v.aid, phases_of(v), " (%s)" % v.label if v.label else "", v.rev, after)
            if v.holds:
                text += ", held by %s" % ", ".join(str(x.get("id")) for x in v.holds)
            items.append(h("li", {"class": "affected", "data-assignment": v.aid, "data-revision-now": str(v.rev),
                                  "data-revision-after": str(after)}, text, runs_of(v)))
        inner = h("ul", None, *items)
    else:
        inner = h("p", None, "No assignment.")
    parts.append(h("div", {"class": "affected"}, h("h3", None, "Who is affected"), inner))
    # independent work
    if imp.independent:
        inner = h("ul", None, *[h("li", {"class": "independent", "data-assignment": v.aid},
                                  "%s: %s%s" % (v.aid, phases_of(v), " (%s)" % v.label if v.label else ""),
                                  runs_of(v)) for v in imp.independent])
    else:
        inner = h("p", None, "None.")
    parts.append(h("div", {"class": "independent"}, h("h3", None, "Independent work that continues"), inner))
    # evidence to check again
    if imp.recheck:
        inner = h("ul", None, *[h("li", {"class": "recheck", "data-run": r.run_id},
                                  "Phase %s, run %s: its PASS stops counting once this commits; the phase must pass "
                                  "again" % (r.phase if r.phase is not None else "unknown", r.run_id))
                                for r in imp.recheck])
    else:
        inner = h("p", None, "None: no PASS of the affected work stops counting.")
    parts.append(h("div", {"class": "recheck"}, h("h3", None, "Evidence to check again"), inner))
    # gate cost
    gates = {
        "unchanged": "No approved phase text changes, so no new verifier run or go is needed; the amended "
                     "instruction binds the affected assignments' next runs.",
        "new-revision": "This widens the delegated files: that needs a new plan revision, a verifier APPROVE and the "
                        "owner's go. Here the backend refuses it and records the refusal.",
        "none": "No gate: a hold stops new runs of the affected assignments until it is released, and a release lets "
                "them start again.",
    }
    parts.append(h("div", {"class": "gate"}, h("h3", None, "Gate cost"),
                   h("p", {"class": "gate", "data-gate": imp.gate}, gates.get(imp.gate, gates["none"]))))
    # effects past undoing
    if imp.written:
        wrote = h("ul", None, *[h("li", {"class": "written", "data-run": run, "data-file": f},
                                  "%s (run %s)" % (f, run)) for run, f in imp.written])
    else:
        wrote = h("p", None, "None recorded.")
    if imp.credited:
        cred = h("ul", None, *[h("li", {"class": "credited", "data-run": r.run_id},
                                 "%s (phase %s): PASS" % (r.run_id, r.phase if r.phase is not None else "unknown"))
                               for r in imp.credited])
    else:
        cred = h("p", None, "None.")
    parts.append(h("div", {"class": "undo"}, h("h3", None, "Effects past undoing"),
                   h("p", None, "Files already written:"), wrote,
                   h("p", {"class": "external", "data-recorded": "no"},
                     "External actions: not recorded; Concord keeps no record of actions outside the checkout."),
                   h("p", None, "Runs already credited:"), cred))
    # ETA change
    est = imp.estimate
    eta_text = ("Recorded estimate: %s min." % format(est, "g") if est is not None else "No estimate is recorded.")
    eta = [h("h3", None, "ETA change"),
           h("p", {"class": "eta", "data-estimate": format(est, "g") if est is not None else ""},
             eta_text + " The preview never runs --estimate.")]
    if imp.redo:
        lines = []
        for phase, m in imp.redo:
            text = "Phase %s passes again: " % phase
            text += ("%s min by the plan's Passes block" % format(m, "g") if m is not None
                     else "no minutes in the plan's Passes block")
            lines.append(h("li", {"class": "redo", "data-phase": phase,
                                  "data-minutes": format(m, "g") if m is not None else ""}, text))
        eta.append(h("ul", None, *lines))
    else:
        eta.append(h("p", None, "ETA change: unknown."))
    parts.append(h("div", {"class": "eta"}, *eta))
    parts.append(h("p", {"class": "channel"}, "Approval channel: " + channel_label(imp.channel) +
                   ". The backend checks the decision again when you commit."))
    return h("section", {"id": "preview", "data-ready": "no" if imp.errors else "yes",
                         "data-expected-seq": str(imp.latest_seq), "data-key": imp.key}, *parts)


def states_section(ref: TicketRef, d: dict) -> Raw:
    """h("section", {"class": "states"}, h("h2", None, "Instruction states"), h("p", None, "Each state is shown only
    from its own evidence; a state the worker's adapter cannot report shows as not observable."), ...): rows =
    backend().instruction_states(ref.root, ref.task_id, d["id"]); for each (aid, entries) of rows in order:
    h("h3", None, aid), h("ul", None, *[h("li", {"class": "state", "data-assignment": aid, "data-state":
    e["state"], "data-run": e["run"] (None leaves it out)}, e["state"] + (" (run " + e["run"] + ")" when e["run"]) +
    ": " + e["evidence"]) for e in entries]); when rows is empty, h("p", None, "This decision was not committed, so
    it reached no assignment.") instead. A SystemExit from the backend gives h("p", None, "The instruction states
    could not be read.")."""
    head = [h("h2", None, "Instruction states"),
            h("p", None, "Each state is shown only from its own evidence; a state the worker's adapter cannot report "
                         "shows as not observable.")]
    try:
        rows = backend().instruction_states(ref.root, ref.task_id, d["id"])
    except SystemExit:
        return h("section", {"class": "states"}, *head, h("p", None, "The instruction states could not be read."))
    if not rows:
        return h("section", {"class": "states"}, *head,
                 h("p", None, "This decision was not committed, so it reached no assignment."))
    out = []
    for aid, entries in rows.items():
        lines = []
        for e in entries:
            text = str(e["state"])
            if e["run"]:
                text += " (run %s)" % e["run"]
            text += ": %s" % e["evidence"]
            lines.append(h("li", {"class": "state", "data-assignment": aid, "data-state": e["state"],
                                  "data-run": e["run"]}, text))
        out.append(h("h3", None, aid))
        out.append(h("ul", None, *lines))
    return h("section", {"class": "states"}, *head, *out)


def json_response(status: int, obj: dict, headers: Optional[Dict[str, str]] = None) -> Response:
    return Response(status, "application/json; charset=utf-8", json.dumps(obj, sort_keys=True).encode("utf-8"),
                    dict(headers or {}))


def commit_answer(ref: TicketRef, result: dict) -> Response:
    """The write route's answer to commit_decision's result: its fields plus "message" (one plain sentence the page
    shows) and "link" (the decision page, or None); committed 201 with Location, duplicate 200, stale 409, refused 422,
    anything else 400 with status "error"."""
    status = result.get("status") if result.get("status") in COMMIT_STATUS else "error"
    d = result.get("decision") if isinstance(result.get("decision"), dict) else {}
    did = d.get("id") if isinstance(d.get("id"), str) else None
    link = "/tasks/%s/decisions/%s" % (ref.task_id, did) if did else None
    if status == "committed":
        message = "Committed as %s (sequence %s): %s on %s, affecting %s." % (
            did, d.get("seq"), d.get("kind"), d.get("assignment"), ", ".join(map(str, d.get("affected") or [])))
    elif status == "duplicate":
        message = "Already recorded as %s (%s): this retry recorded nothing new." % (
            did, "sequence %s" % d["seq"] if type(d.get("seq")) is int else "refused, no sequence")
    elif status == "stale":
        message = ("Nothing committed: the task's decisions moved on to sequence %s since the preview. Preview again "
                   "to see them." % result.get("latest_seq"))
    elif status == "refused":
        message = "Refused and recorded as %s, with no sequence: %s." % (did, d.get("refused"))
    else:
        message = "Not committed: %s." % (result.get("error") or "the backend gave no result")
    out = dict(result, status=status, message=message, link=link)
    return json_response(COMMIT_STATUS[status], out, {"Location": link} if status == "committed" and link else None)


# The control page's script, served at /assets/decide.js (the CSP allows scripts from the page's own origin only).
# Plain ES2017 in one IIFE, "use strict", no library. It never uses innerHTML, outerHTML, insertAdjacentHTML,
# document.write, eval or new Function, never builds markup from strings, and does not contain those words. Steps:
# - form = #decide (none: return); previewUrl/commitUrl from its data-preview/data-commit; previewBtn = #preview-btn,
#   commitBtn = #commit-btn, result = #result; previewed = null (the JSON text of the previewed proposal); pending =
#   null (the JSON text of a commit sent without a final answer).
# - proposal(): kind = the checked input[name=kind] (default "amend"); {kind, assignment: #assignment's value, text:
#   #text's value}; amend: files = #files' value split at ",", trimmed, empty ones dropped; when any, scope = {files};
#   hold: release_condition = #release_condition's value; release: hold = #hold's selected option's value and, when
#   that option has data-assignment, assignment = it.
# - post(url, text): fetch(url, {method: "POST", credentials: "same-origin", cache: "no-store", headers:
#   {"Content-Type": "application/json", "X-Concord-Govern": "1"}, body: text}).
# - say(message, link): remove every child of result, then append a p whose textContent is message and, when link,
#   an a (href = link, textContent "Open the decision page").
# - Preview click: text = JSON.stringify(proposal()); commitBtn.disabled = true; post(previewUrl, text); when the
#   answer is ok, parse its text with new DOMParser().parseFromString(t, "text/html"), take its #preview, replace the
#   current #preview with document.importNode(it, true) (replaceWith), set previewed = text and pending = null, and
#   enable commitBtn only when the new #preview's data-ready is "yes"; an answer that is not ok: say("The preview
#   failed: HTTP " + status + " " + its text); a network failure: say("No answer from the server; nothing was
#   previewed.").
# - input and change events on the form: when previewed is not null and JSON.stringify(proposal()) !== previewed,
#   commitBtn.disabled = true. The form's submit event: preventDefault.
# - Commit click: when previewed is null or JSON.stringify(proposal()) !== previewed: commitBtn.disabled = true and
#   say("The form changed since the preview; preview again."); stop. When pending is null: body =
#   JSON.parse(previewed), body.expected_seq = Number(#preview's data-expected-seq), body.key = lost.key when lost is
#   not null and lost.text === previewed, else #preview's data-key, pending = JSON.stringify(body). commitBtn.disabled
#   = true; post(commitUrl, pending); read the answer's text; when it parses as JSON with a string status: say(its
#   message (else "Answer: " + status), its link) and lost = null; then previewed = null and pending = null (a final
#   answer: the next commit needs a new preview); when it does not parse: say("The server refused the request: HTTP "
#   + status + " " + text), previewed = null, pending = null. A network failure: lost = {text: the previewed text,
#   key: the key sent}, commitBtn.disabled = false and say("No answer from the server. Commit again, or a new preview
#   of the same proposal, keeps the same key, so it cannot commit twice.") (pending is kept; a commit that may have
#   landed keeps its key through a new preview of the same proposal, so the backend answers duplicate instead of
#   recording it twice).
DECIDE_JS = """\
(function () {
  "use strict";
  // The page script of the control page (served at /assets/decide.js). Preview posts the proposal and swaps in the
  // answer's impact preview as nodes; Commit sends the previewed proposal with the preview's sequence and key. Every
  // text it shows is plain text (textContent).
  var form = document.getElementById("decide");
  if (!form) {
    return;
  }
  var previewUrl = form.getAttribute("data-preview");
  var commitUrl = form.getAttribute("data-commit");
  var previewBtn = document.getElementById("preview-btn");
  var commitBtn = document.getElementById("commit-btn");
  var result = document.getElementById("result");
  var previewed = null;
  var pending = null;
  var lost = null;

  function value(id) {
    var el = document.getElementById(id);
    return el ? el.value : "";
  }

  function proposal() {
    var checked = form.querySelector("input[name=kind]:checked");
    var kind = checked ? checked.value : "amend";
    var p = {kind: kind, assignment: value("assignment"), text: value("text")};
    if (kind === "amend") {
      var files = value("files").split(",").map(function (s) {
        return s.trim();
      }).filter(function (s) {
        return s !== "";
      });
      if (files.length) {
        p.scope = {files: files};
      }
    } else if (kind === "hold") {
      p.release_condition = value("release_condition");
    } else if (kind === "release") {
      p.hold = value("hold");
      var sel = document.getElementById("hold");
      var opt = sel ? sel.options[sel.selectedIndex] : null;
      if (opt && opt.hasAttribute("data-assignment")) {
        p.assignment = opt.getAttribute("data-assignment");
      }
    }
    return p;
  }

  function post(url, text) {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: {"Content-Type": "application/json", "X-Concord-Govern": "1"},
      body: text
    });
  }

  function say(message, link) {
    while (result.firstChild) {
      result.removeChild(result.firstChild);
    }
    var p = document.createElement("p");
    p.textContent = message;
    result.appendChild(p);
    if (link) {
      var a = document.createElement("a");
      a.setAttribute("href", link);
      a.textContent = "Open the decision page";
      result.appendChild(a);
    }
  }

  previewBtn.addEventListener("click", function () {
    var text = JSON.stringify(proposal());
    commitBtn.disabled = true;
    post(previewUrl, text).then(function (res) {
      return res.text().then(function (body) {
        if (!res.ok) {
          say("The preview failed: HTTP " + res.status + " " + body);
          return;
        }
        var doc = new DOMParser().parseFromString(body, "text/html");
        var fresh = doc.getElementById("preview");
        var current = document.getElementById("preview");
        if (!fresh || !current) {
          say("The preview failed: the answer holds no preview.");
          return;
        }
        current.replaceWith(document.importNode(fresh, true));
        previewed = text;
        pending = null;
        commitBtn.disabled = document.getElementById("preview").getAttribute("data-ready") !== "yes";
      });
    }).catch(function () {
      say("No answer from the server; nothing was previewed.");
    });
  });

  function changed() {
    if (previewed !== null && JSON.stringify(proposal()) !== previewed) {
      commitBtn.disabled = true;
    }
  }

  form.addEventListener("input", changed);
  form.addEventListener("change", changed);
  form.addEventListener("submit", function (event) {
    event.preventDefault();
  });

  commitBtn.addEventListener("click", function () {
    if (previewed === null || JSON.stringify(proposal()) !== previewed) {
      commitBtn.disabled = true;
      say("The form changed since the preview; preview again.");
      return;
    }
    if (pending === null) {
      var body = JSON.parse(previewed);
      var shown = document.getElementById("preview");
      body.expected_seq = Number(shown.getAttribute("data-expected-seq"));
      // After a commit that got no answer, the same proposal keeps that commit's key even through a new preview:
      // if the lost commit landed, the backend answers duplicate instead of recording the decision twice.
      body.key = lost !== null && lost.text === previewed ? lost.key : shown.getAttribute("data-key");
      pending = JSON.stringify(body);
    }
    var sent = {text: previewed, key: JSON.parse(pending).key};
    commitBtn.disabled = true;
    post(commitUrl, pending).then(function (res) {
      return res.text().then(function (text) {
        var answer = null;
        try {
          answer = JSON.parse(text);
        } catch (err) {
          answer = null;
        }
        if (answer && typeof answer === "object" && typeof answer.status === "string") {
          say(typeof answer.message === "string" ? answer.message : "Answer: " + answer.status,
              typeof answer.link === "string" ? answer.link : null);
          lost = null;
        } else {
          say("The server refused the request: HTTP " + res.status + " " + text);
        }
        previewed = null;
        pending = null;
      });
    }).catch(function () {
      lost = sent;
      commitBtn.disabled = false;
      say("No answer from the server. Commit again, or a new preview of the same proposal, keeps the same key, so " +
          "it cannot commit twice.");
    });
  });
})();
"""

# The control page's styles, appended to GOVERN_CSS + LIVE_CSS at /assets/govern.css: form#decide label { display:
# block; margin: .8rem 0 .25rem; font-weight: 600; } form#decide fieldset { border: 1px solid var(--line); padding:
# .5rem 1rem; margin: .8rem 0; } form#decide fieldset label { display: inline; font-weight: 400; margin-right: 1rem; }
# form#decide textarea, form#decide input[type=text], form#decide select { width: 100%; max-width: 40rem; font: inherit;
# } form#decide button { margin: 1rem .5rem 0 0; font: inherit; padding: .35rem 1rem; } section#preview, section#result
# { margin: 1.25rem 0; } li.will-refuse, li.error { color: var(--red); } p.channel { color: var(--muted); }
# blockquote.words { border-left: 3px solid var(--line); margin: .5rem 0; padding: .25rem .75rem; white-space:
# pre-wrap; } span.hold { color: var(--amber); } li.run[data-superseded="yes"] { color: var(--muted); }
DECIDE_CSS = """\
form#decide label { display: block; margin: .8rem 0 .25rem; font-weight: 600; }
form#decide fieldset { border: 1px solid var(--line); padding: .5rem 1rem; margin: .8rem 0; }
form#decide fieldset label { display: inline; font-weight: 400; margin-right: 1rem; }
form#decide textarea, form#decide input[type=text], form#decide select { width: 100%; max-width: 40rem; font: inherit; }
form#decide button { margin: 1rem .5rem 0 0; font: inherit; padding: .35rem 1rem; }
section#preview, section#result { margin: 1.25rem 0; }
li.will-refuse, li.error { color: var(--red); }
p.channel { color: var(--muted); }
blockquote.words { border-left: 3px solid var(--line); margin: .5rem 0; padding: .25rem .75rem; white-space: pre-wrap; }
span.hold { color: var(--amber); }
li.run[data-superseded="yes"] { color: var(--muted); }
"""


WRITE_ROUTE = re.compile(r"/tasks/([0-9a-f]{16}|unmatched)/decisions(/preview)?")


# ---------- command line ----------

def parse_at(text: str) -> float:
    """--at as epoch seconds: a number, or ISO-8601 (a trailing "Z" is UTC; a time without a zone is local time).
    Raise ValueError when it is neither."""
    text = (text or "").strip()
    try:
        value = float(text)
    except ValueError:
        value = None
    if value is None:
        stamp = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            value = datetime.fromisoformat(stamp).timestamp()    # a time without a zone is local time
        except (ValueError, OverflowError, OSError):
            raise ValueError("not a time: %s" % text)
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError("not a finite time: %s" % text)
    try:
        datetime.fromtimestamp(value, timezone.utc)              # a time the pages cannot show is no time
    except (ValueError, OverflowError, OSError):
        raise ValueError("time out of range: %s" % text)
    return value


def write_export(out: str, files: Dict[str, str]) -> None:
    """Write `files` ({relative path: text}) into `out` as UTF-8, then the manifest MANIFEST: a first line
    "# govern.py view: the files this export holds", then each written path, sorted, one per line. Before writing,
    read the manifest an earlier export left (if any): every path it lists that `files` does not hold is removed
    (only paths inside `out`), then each folder that became empty, deepest first, but never `out` itself. A file
    the manifest does not list is never touched. Each page, and the manifest last, is written whole through a new
    file in its own folder, so a symlink planted at a page or the manifest is replaced, never followed."""
    real_out = os.path.realpath(out)
    prefix = real_out.rstrip(os.sep) + os.sep

    def inside(rel: str) -> Optional[str]:
        """The path of `rel` under `out` when it is a relative path with no ".." part that stays inside `out`."""
        if not rel or os.path.isabs(rel) or ".." in re.split(r"[\\/]", rel):
            return None
        full = os.path.join(out, rel)
        real = os.path.join(os.path.realpath(os.path.dirname(full)), os.path.basename(full))
        return full if real.startswith(prefix) else None

    mask = os.umask(0)          # read the umask once (view is single-threaded): pages keep the mode open() gave them
    os.umask(mask)

    def write_whole(full: str, text: str) -> None:
        """Write `text` to `full` as UTF-8 with "\n" line ends through a temporary file in its own folder, then
        replace `full` with it. The file keeps the mode a plain open() left it: an existing regular file's own mode,
        else 0666 less the umask (not mkstemp's 0600). Remove the temporary file on any error and re-raise."""
        try:
            st = os.lstat(full)
            mode = stat.S_IMODE(st.st_mode) if stat.S_ISREG(st.st_mode) else 0o666 & ~mask
        except FileNotFoundError:
            mode = 0o666 & ~mask
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(full), prefix="." + os.path.basename(full) + "-",
                                   suffix=".tmp")
        try:
            os.fchmod(fd, mode)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            os.replace(tmp, full)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise

    manifest = os.path.join(out, MANIFEST)
    old = _read_text(manifest) if os.path.isfile(manifest) else None
    emptied = set()
    for line in (old or "").splitlines()[1:]:
        rel = line.strip()
        full = inside(rel) if rel and rel != MANIFEST and not rel.startswith("#") else None
        if full is None or rel in files:
            continue
        if os.path.isfile(full) or os.path.islink(full):
            try:
                os.remove(full)
            except OSError:
                continue
            parent = os.path.dirname(rel)
            while parent:
                emptied.add(parent)
                parent = os.path.dirname(parent)
    for rel in sorted(emptied, key=lambda p: (-p.count("/") - p.count(os.sep), p)):
        full = inside(rel)
        if full is not None and os.path.isdir(full) and not os.path.islink(full):
            try:
                os.rmdir(full)                 # only an empty folder goes
            except OSError:
                pass
    os.makedirs(out, exist_ok=True)
    written = []
    for rel in sorted(files):
        full = inside(rel)
        if full is None:
            raise ValueError("refusing to write outside --out: %s" % rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        write_whole(full, files[rel])
        written.append(rel)
    write_whole(manifest, "# govern.py view: the files this export holds\n"
                + "".join(rel + "\n" for rel in written))


def _guarded_by(path: str, folders: List[str]) -> Optional[str]:
    """The first of `folders` that `path` is or lies inside, else None: by realpath prefix, and by file identity
    (st_dev, st_ino) for every existing ancestor of `path`, since a case-insensitive file system (the macOS default)
    spells one folder in several ways."""
    real = os.path.realpath(path)
    for folder in folders:
        if (real + os.sep).startswith(os.path.realpath(folder).rstrip(os.sep) + os.sep):
            return folder
    ids = {}
    for folder in folders:
        try:
            st = os.stat(folder)
        except OSError:
            continue
        ids.setdefault((st.st_dev, st.st_ino), folder)
    cur = real
    while True:
        try:
            st = os.stat(cur)
        except OSError:
            st = None
        if st is not None and (st.st_dev, st.st_ino) in ids:
            return ids[(st.st_dev, st.st_ino)]
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def main(argv=None) -> int:
    """`view [--repo DIR] [--records DIR] [--at TIME] --out DIR` (argparse; no subcommand, an unknown option or a
    missing --out exits 2 with the usage). --repo (default ".") and --records cannot both be given. Order, writing
    nothing until every check passed: now = time.time() (once); asked = parse_at(--at) or now (unreadable: exit 2,
    "govern.py: unreadable --at ..."); live records: find_records(--repo) (ValueError: exit 2 with its message, which
    names --repo); a snapshot: --records must be a directory (else exit 2 naming --records). --out guard (exit 2,
    naming --out): realpath(--out) must not be inside realpath of the records root, the git common dir (live), or
    the snapshot root; an existing --out must be a directory that is empty or holds MANIFEST. Then load_records,
    project(records, asked, now), render, write_export, print "govern.py: wrote N files to OUT" and exit 0."""
    top = argparse.ArgumentParser(prog="govern.py", description="Read-only views of Concord's records.")
    sub = top.add_subparsers(dest="command", metavar="{view,serve}")
    sub.required = True
    parser = sub.add_parser("view", help="render the records into static HTML pages")
    parser.add_argument("--repo", default=None, metavar="DIR", help="the checkout whose records to read (default .)")
    parser.add_argument("--records", default=None, metavar="DIR", help="a records snapshot folder instead of --repo")
    parser.add_argument("--at", default=None, metavar="TIME", help="the cutoff: epoch seconds or ISO-8601 (default now)")
    parser.add_argument("--out", required=True, metavar="DIR", help="the export folder")
    live = sub.add_parser("serve", help="serve the pages live on 127.0.0.1, kept current, with process checks")
    live.add_argument("--repo", default=None, metavar="DIR", help="the checkout whose records to read (default .)")
    live.add_argument("--port", default=0, type=int, metavar="N", help="the port (default 0: the system picks one)")
    live.add_argument("--poll", default=2.0, type=float, metavar="S", help="seconds between record reads (default 2)")
    live.add_argument("--probe", default=5.0, type=float, metavar="S",
                      help="seconds between process probes of open runs (default 5)")
    args = top.parse_args(argv)
    if args.command == "serve":
        return serve(args)
    if args.repo is not None and args.records is not None:
        parser.error("use --repo or --records, not both")

    def fail(message: str) -> int:
        print("govern.py: " + message, file=sys.stderr)
        return 2

    now = time.time()
    asked = now
    if args.at is not None:
        try:
            asked = parse_at(args.at)
        except ValueError:
            return fail("unreadable --at %s (use epoch seconds or ISO-8601)" % args.at)
    snapshot = args.records is not None
    common = None
    if snapshot:
        if not os.path.isdir(args.records):
            return fail("--records %s is not a directory" % args.records)
        root = os.path.abspath(args.records)
        guarded = [root]
    else:
        try:
            root, common = find_records(args.repo if args.repo is not None else ".")
        except ValueError as err:
            return fail(str(err))
        guarded = [root, common]
    hit = _guarded_by(args.out, guarded)
    if hit is not None:
        return fail("--out %s is inside the records or the Git metadata (%s)" % (args.out, hit))
    if os.path.lexists(args.out):
        if not os.path.isdir(args.out):
            return fail("--out %s exists and is not a directory" % args.out)
        if os.listdir(args.out) and not os.path.isfile(os.path.join(args.out, MANIFEST)):
            return fail("--out %s is not empty and holds no %s file from an earlier view" % (args.out, MANIFEST))
    records = load_records(root, snapshot, common)
    files = render(project(records, asked, now))
    try:
        write_export(args.out, files)
    except (OSError, ValueError) as err:
        print("govern.py: cannot write --out %s: %s" % (args.out, err), file=sys.stderr)
        return 1
    print("govern.py: wrote %d files to %s" % (len(files), args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
