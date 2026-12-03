"""The records as the view reads them: one records folder, its run folders and the cutoff, what stood at a time.
Read-only; every reader takes a missing or unreadable file."""
import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from .. import records, rules


REPORT_HEAD = 4000     # characters of report.md the view keeps (the excerpt and the NOT RUN reason)
OUTPUT_TAIL = 4000     # characters of the end of output.log the view keeps
OUTPUT_READ = 65536    # bytes read from the end of output.log (the tail and the RESOURCE LIMIT line)
PROMPT_HEAD = 4000     # characters of prompt.txt the view keeps
DRIFT_KEYS = ("tickets", "verdicts", "estimates", "reports")   # drift.json keys that are not a 3.0.x checkout entry
NOT_A_RUN = ("ledger", "plan-reads", "reports", "notes", "plans")  # record folders that hold no run
TICKET_ID = re.compile(r"[0-9a-f]{16}")
PR_FOLDER = re.compile(r"pr\d+-")
HEADING = re.compile(r"^#{1,6}\s", re.M)
GIT_TIMEOUT = 30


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
    three-valued placement): a phase run with no abort marker placed before the cutoff that was not refused before it
    started. A dry run, lint or review never counts."""
    if kind != "phase":
        return False
    return not3(or3(f.aborted, refused(f)))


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


def anchor_id(prefix: str, ident: str) -> str:
    """An element id made of `prefix` and `ident`, with characters outside [A-Za-z0-9._-] as "_"."""
    return prefix + re.sub(r"[^A-Za-z0-9._-]", "_", ident)


def read_decisions(root: str) -> List[dict]:
    """The decision records step B appends to <root>/governance/decisions.jsonl, in file order (records.read_jsonl):
    each record with a str "id" and a str "task", as the dispatcher's task_decisions reads them. A missing or
    unreadable file gives []."""
    return [record for record in records.read_jsonl(os.path.join(root, "governance", "decisions.jsonl"))
            if isinstance(record.get("id"), str) and isinstance(record.get("task"), str)]
