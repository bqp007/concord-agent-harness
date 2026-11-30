#!/usr/bin/env python3
"""Concord task governance, step A1: a static, read-only view of Concord's records.

    python3 concord/govern.py view [--repo DIR] [--records DIR] [--at TIME] --out DIR

The view projects the records Concord 3.3.0 and earlier wrote (the tickets in drift.json, the run folders, the plan
reads, the test reports) into static HTML pages: an inbox of the owner's open items, a page per task, and a page per
session with each run as an anchor on it. It renders them as they stood at a cutoff time (--at, now by default): a
fact shows only when it can be placed at or before the cutoff, by its own timestamp, by a bound, or by the capture time
of a records snapshot (--records); otherwise it shows as unknown. It writes nothing but the export folder, makes no
model call and needs nothing beyond the standard library (Python 3.9+).

Four parts, in this order: records (read-only loaders), states (the run states and the cutoff placement, pure
functions that later steps reuse), model (the projection into tasks, sessions, runs and items) and render (the pages;
record text is always plain text, and no page holds a script).
"""

import argparse
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

REPORT_HEAD = 4000     # characters of report.md the view keeps (the excerpt and the NOT RUN reason)
OUTPUT_TAIL = 4000     # characters of the end of output.log the view keeps
OUTPUT_READ = 65536    # bytes read from the end of output.log (the tail and the RESOURCE LIMIT line)
PROMPT_HEAD = 4000     # characters of prompt.txt the view keeps
DRIFT_KEYS = ("tickets", "verdicts", "estimates", "reports")   # drift.json keys that are not a 3.0.x checkout entry
NOT_A_RUN = ("ledger", "plan-reads", "reports", "notes", "plans")  # record folders that hold no run
MANIFEST = ".govern-view"
TICKET_ID = re.compile(r"[0-9a-f]{16}")
PR_FOLDER = re.compile(r"pr\d+-")
PHASE_HEAD = re.compile(r"^(#{1,6})\s*Phase\s+(\d+(?:\.\d+)*)\b.*$", re.I | re.M)   # as concord.py
AFTER_LEAD = re.compile(r"\s*(?:and\s+)?(?:(?:phases?\s*|p\s*)?\d+(?:\.\d+)*"
                        r"(?:\s*(?:&|\band\b)\s*|\s+)?)*", re.I)                      # as concord.py
FIELD_LINE = re.compile(r"^\s*(?:[-*]\s+)?\**\s*(Executor|Risk|Size|Files|Follow-through|After)\s*\**\s*:\s*\**\s*"
                        r"(.*?)\s*$", re.I | re.M)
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
    text = _read_text(os.path.join(os.path.abspath(repo_path), out, "concord-id"))
    return (text.strip() or None) if text is not None else None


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
                       not_run=not_run, refusal=refusal, did_not_start=run.did_not_start, verdict=verdict,
                       verdict_value=value if verdict is True else "", cause=cause, usage=usage, frontier=frontier,
                       started=started, close_after=close_after, close_before=close_before, at_horizon=at_horizon,
                       notes=notes)


def refused(f: RunAtCutoff) -> Optional[bool]:
    """Rule 1 at the cutoff, tri-state: a NOT RUN report with its abort marker, or a closing record (meta.json) whose
    output.log says the run did not start. A watchdog stop also ends with code 125, but its log says the run was
    stopped: the RESOURCE LIMIT line decides, not the code."""
    return or3(and3(f.not_run, f.report, f.aborted), and3(bool(f.did_not_start), f.meta_file))


def run_state(f: RunAtCutoff, probes=None) -> Tuple[str, str, str]:
    """(slug, label, detail) of a run at the cutoff: the governance plan's §4.1, rules 1 to 3, with step A1's
    differences (no process probes, no holder, a run that cannot be read again). The first rule that applies wins,
    and a rule that may apply (unknown at the cutoff) makes the state unknown. `probes` is for the live view's rules
    4 and 5 and is None in A1.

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
    """Whether the run counts as one of its plan's phase runs at the cutoff (concord.py's counted_run): not aborted,
    no dry run, lint or review, and (A1) not refused, which is no attempt either."""
    if kind != "phase":
        return False
    return and3(not3(f.aborted), not3(refused(f)))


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


def run_view(run: RunFolder, f: RunAtCutoff) -> RunView:
    """The run as its session page shows it at the cutoff: its state and every fact the cutoff lets it show, each
    with its source record; a value that cannot be placed at or before the cutoff, or is not recorded, starts with
    "unknown". Excerpts show only once the record they quote is placed before the cutoff."""
    slug, label, detail = run_state(f)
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
        verdict = f.verdict_value + (" (%s)" % f.cause if f.cause else "")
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
    return RunView(run_id=run.run_id, anchor=anchor_id("run-", run.run_id), kind=kind, phase_run=counted_at(kind, f),
                   phase=phase, slug=slug, label=label, detail=detail, tone=STATE_TONE.get(slug, "neutral"),
                   started=f.started, verdict=f.verdict_value if f.verdict is True else "", facts=facts,
                   report_excerpt=run.report_text if f.report is True else "",
                   prompt_excerpt=run.prompt_head if exists else "",
                   output_excerpt=run.output_tail if closed or f.at_horizon else "")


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
    planned: Dict[str, str]   # {"Executor", "Risk", "Size", "Files", "Follow-through"}: the plan's values as written
    runs: List[str] = field(default_factory=list)   # anchors of its phase runs at the cutoff, oldest first
    status: str = "no phase run"                    # the label of its newest phase run, or "no phase run"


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


def _top_split(value: str) -> List[str]:
    """`value` split at "," and ";" that stand outside parentheses."""
    parts, cur, depth = [], [], 0
    for ch in value:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch in ",;" and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts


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
    """The phases of a plan text, in order: one PhaseView per PHASE_HEAD match. key is the number as written; title
    the rest of the heading line after the number with leading spaces, "-", "–", "—" and ":" stripped. The phase body
    runs from the line after the heading to the next HEADING line or the end. planned: for each FIELD_LINE match in
    the body whose name is Executor, Risk, Size, Files or Follow-through, the first value per name, keyed by the
    name as spelled in this docstring; a missing field is left out. after: the first After value in the body, split
    into items at "," and ";" outside parentheses; for each item, the numbers (`\\d+(?:\\.\\d+)*`) inside the
    AFTER_LEAD match at the start of the part before any "(" (concord.py's est_after rule), in order, no repeats."""
    text = text or ""
    names = {"executor": "Executor", "risk": "Risk", "size": "Size", "files": "Files",
             "follow-through": "Follow-through"}
    phases = []
    for head in PHASE_HEAD.finditer(text):
        title = head.group(0)[head.end(2) - head.start():].lstrip(" \t-–—:").strip()
        start = head.end() + 1
        nxt = HEADING.search(text, start)
        body = text[start:nxt.start() if nxt else len(text)]
        planned, after_value = {}, None
        for fm in FIELD_LINE.finditer(body):
            name = fm.group(1).lower()
            if name in names:
                planned.setdefault(names[name], fm.group(2))
            elif name == "after" and after_value is None:
                after_value = fm.group(2)
        after = []
        for item in _top_split(after_value or ""):
            lead = AFTER_LEAD.match(item.split("(", 1)[0])
            for number in re.findall(r"\d+(?:\.\d+)*", lead.group(0) if lead else ""):
                if number not in after:
                    after.append(number)
        phases.append(PhaseView(key=head.group(2), title=title, after=after, planned=planned))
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


def project(records: Records, asked: float, now: float) -> Projection:
    """The projection of `records` at the cutoff `asked` (epoch seconds); `now` is the time of the view, taken once.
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

    cids = {}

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
        in_force = sorted(((i, r) for i, r in enumerate(revisions)
                           if placed_at(num(r.get("at")), cutoff, horizon) is True), reverse=True,
                          key=lambda p: (num(p[1].get("n")) if num(p[1].get("n")) is not None else float("-inf"),
                                         p[0]))
        if in_force:                    # the newest revision placed before the cutoff; no other revision stands in
            rev = in_force[0][1]
            digest, at, n = rev.get("hash"), num(rev.get("at")), num(rev.get("n"))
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
            phases = parse_phases(text)
            for ph in phases:
                mine = [rv for rv in views if rv.phase_run is True and rv.phase == ph.key]
                ph.runs = [rv.anchor for rv in mine]
                if mine:
                    ph.status = mine[-1].label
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
        slug, label, value = pr_review_state(folder, cutoff, horizon)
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
VOID = frozenset(("br", "hr", "link", "meta", "wbr"))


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
    return h("a", {"class": "src", "href": Path(os.path.abspath(path)).as_uri()}, label)


def fact_html(fact: Fact) -> Raw:
    """<div class="fact" data-fact=NAME>: the label, one value, the source link, then the placement."""
    return h("div", {"class": "fact", "data-fact": fact.name},
             h("span", {"class": "k"}, fact.label), " ", h("span", {"class": "v"}, fact.value), " ",
             src_link(fact.source, fact.field), h("span", {"class": "when"}, fact.when) if fact.when else None)


def cutoff_banner(proj: Projection) -> Raw:
    """<p class="cutoff" data-cutoff=...>: the cutoff on every page. The horizon is named (data-horizon) for a
    snapshot or when the cutoff moved back to it; otherwise it is the time of this view, which a page of live records
    at a past cutoff never holds, so that the same records and cutoff give the same pages."""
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


def page(title: str, depth: int, banner: Raw, body: Raw) -> str:
    """A whole page: language, viewport, the content security policy (no script can run, none is included), the
    stylesheet at `depth` folders up, a skip link, the cutoff banner and the main landmark."""
    rel = "../" * depth
    head = join(h("meta", {"charset": "utf-8"}),
                h("meta", {"name": "viewport", "content": "width=device-width, initial-scale=1"}),
                h("meta", {"http-equiv": "Content-Security-Policy", "content": CSP}),
                h("meta", {"name": "referrer", "content": "no-referrer"}),
                h("title", None, title), h("link", {"rel": "stylesheet", "href": rel + "assets/govern.css"}))
    body_el = h("body", None, h("a", {"class": "skip", "href": "#main"}, "Skip to content"), banner,
                h("main", {"id": "main"}, body))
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


def _inbox_page(proj: Projection) -> str:
    open_items = sum(1 for t in proj.tasks for i in t.items if i.open)
    tasks = []
    for t in proj.tasks:
        href = "tasks/%s/index.html" % t.task_id
        mine = [h("li", {"class": "item", "data-item": i.item_id, "data-kind": i.kind},
                  h("a", {"href": href + "#" + anchor_id("item-", i.item_id)}, i.title))
                for i in t.items if i.open]
        last = ("last observation " + fmt_time(t.latest) if t.latest is not None
                else "no observation placed at or before the cutoff")
        tasks.append(h("li", {"class": "task", "data-task": t.task_id, "data-key": t.key, "data-state": t.state},
                       h("a", {"href": href}, t.title or t.task_id), " ", h("span", {"class": "key"}, t.key), " ",
                       h("span", {"class": "state"}, t.state), " ",
                       h("span", {"class": "last", "data-last": iso(t.latest) if t.latest is not None else ""}, last),
                       h("ul", {"class": "items"}, *mine) if mine else None))
    reviews = [h("li", {"class": "pr-review", "data-run": rv.run_id, "data-state": rv.slug},
                 rv.run_id, " ", h("span", {"class": "state"}, rv.label), " ",
                 src_link(_folder_source(proj, rv.run_id))) for rv in proj.pr_reviews]
    gaps = [h("li", {"class": "gap", "data-gap": slug}, text) for slug, text in proj.gaps]
    body = join(
        h("h1", None, "Open items"),
        h("p", None, "%s in %s." % (_count(open_items, "open item"), _count(len(proj.tasks), "task"))),
        h("h2", None, "Tasks"),
        h("ul", {"class": "tasks"}, *tasks) if tasks else h("p", None, "No task is on record at the cutoff."),
        h("h2", None, "PR reviews"),
        h("ul", {"class": "reviews"}, *reviews) if reviews else h("p", None, "No PR review is on record at the cutoff."),
        h("h2", None, "What the records cannot show"),
        h("ul", {"class": "gaps"}, *gaps))
    return page("Open items", 0, cutoff_banner(proj), body)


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
                 h("ul", None, *links) if links else None)
    return h("li", {"class": "phase", "data-phase": ph.key, "data-after": " ".join(ph.after)}, planned, observed)


def _task_page(proj: Projection, t: TaskView) -> str:
    by_anchor = {rv.anchor: rv for rv in t.runs}
    nav = h("nav", None, h("a", {"href": "../../index.html"}, "Open items"))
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
    body = join(
        nav,
        h("h1", None, t.title or t.task_id),
        h("section", {"class": "facts"}, h("h2", None, "Facts"), *[fact_html(f) for f in t.facts],
          h("ul", {"class": "gaps"}, *[h("li", {"class": "gap"}, g) for g in t.gaps]) if t.gaps else None),
        h("section", {"class": "items"}, h("h2", None, "Open items"),
          *([_item_article(i) for i in t.items] or [h("p", None, "No item is on record at the cutoff.")])),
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
                         "data-state": rv.slug, "data-tone": rv.tone}, *parts)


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
      folder's meta.json or first file); a section with a <li class="gap" data-gap=SLUG> per gap.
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
    files = {"index.html": _inbox_page(proj), "assets/govern.css": GOVERN_CSS}
    for t in proj.tasks:
        files["tasks/%s/index.html" % t.task_id] = _task_page(proj, t)
        if t.runs:
            files["tasks/%s/sessions/unknown/index.html" % t.task_id] = _session_page(proj, t)
    return files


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
    the manifest does not list is never touched."""
    real_out = os.path.realpath(out)
    prefix = real_out.rstrip(os.sep) + os.sep

    def inside(rel: str) -> Optional[str]:
        """The path of `rel` under `out` when it is a relative path with no ".." part that stays inside `out`."""
        if not rel or os.path.isabs(rel) or ".." in re.split(r"[\\/]", rel):
            return None
        full = os.path.join(out, rel)
        real = os.path.join(os.path.realpath(os.path.dirname(full)), os.path.basename(full))
        return full if real.startswith(prefix) else None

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
        with open(full, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(files[rel])
        written.append(rel)
    with open(manifest, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("# govern.py view: the files this export holds\n" + "".join(rel + "\n" for rel in written))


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
    top = argparse.ArgumentParser(prog="govern.py", description="A static, read-only view of Concord's records.")
    sub = top.add_subparsers(dest="command", metavar="view")
    sub.required = True
    parser = sub.add_parser("view", help="render the records into static HTML pages")
    parser.add_argument("--repo", default=None, metavar="DIR", help="the checkout whose records to read (default .)")
    parser.add_argument("--records", default=None, metavar="DIR", help="a records snapshot folder instead of --repo")
    parser.add_argument("--at", default=None, metavar="TIME", help="the cutoff: epoch seconds or ISO-8601 (default now)")
    parser.add_argument("--out", required=True, metavar="DIR", help="the export folder")
    args = top.parse_args(argv)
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
