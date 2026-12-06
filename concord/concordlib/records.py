"""Readers of Concord's on-disk records: run state and meta, JSON lines, the lock, the checkout id, the fork record and
a PR's recorded evaluations.

The module reads records only. It uses the standard library only, calls no `die`, keeps no module state, writes nothing
and runs no git. Callers pass the paths they resolved. A missing or unreadable file reads as None, or as the empty value
that the reader's docstring names; only lock_holders raises RecordError, so a damaged lock never reads as free.
"""

import contextlib
import json
from pathlib import Path


class RecordError(Exception):
    """A record file that cannot be read or is malformed."""


def read_json(path):
    """The JSON object in `path`, or None when the file is missing, unreadable or holds no object."""
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(Path(path).read_text())
        if isinstance(data, dict):
            return data
    return None


def run_executed(run_dir, st):
    """Whether a run may have changed its checkout: a session run past its registration, or an executor run whose
    launch record exists. A run refused or stopped before its executor started changed nothing."""
    return not st.get("registering") and (st.get("mode") == "session" or (Path(run_dir) / "launch.json").exists())


def run_records(root, name="meta.json", pattern="*"):
    """[(run folder, record)] of the folders of `root` that match `pattern` and hold a readable `name`, by name."""
    found = ((path.parent, read_json(path)) for path in sorted(Path(root).glob(f"{pattern}/{name}")))
    return [(run, record) for run, record in found if record is not None]


def read_jsonl(path):
    """The JSON objects of a JSON-lines file, in order; a missing or unreadable file reads [], and an unreadable line
    (an append torn by a crash) is skipped."""
    out = []
    with contextlib.suppress(OSError), open(path, "rb") as fh:
        for raw in fh:
            with contextlib.suppress(ValueError, UnicodeDecodeError):
                rec = json.loads(raw)
                if isinstance(rec, dict):
                    out.append(rec)
    return out


def pr_key(n, slug):
    """The ledger key of PR n of the repository `slug` (owner/name; GitHub ignores case, so this does too): one PR
    number in two repositories keeps two ledgers. A PR with no slug (origin is no GitHub URL) keeps `pr<N>`."""
    s = (slug or "").lower().replace("/", "~")
    return f"pr{n}@{s}" if s else f"pr{n}"


def pr_evaluations(root, pr, slug):
    """The recorded evaluations of PR `pr` of the repository `slug`, in file order; malformed lines are skipped. The
    log is <root>/ledger/<pr_key>.status.jsonl, beside the PR's ledger file <pr_key>.json."""
    return read_jsonl(Path(root) / "ledger" / f"{pr_key(pr, slug)}.status.jsonl")


def lock_holders(path):
    """The holders of a concord.lock file, or [] when it is missing. A file written before 2026-11-15 holds one holder
    and reads as one holder with no files (so that run can still be finished or aborted). A file that cannot be read
    as a lock raises RecordError, so a damaged lock never reads as free."""
    path = Path(path)
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise RecordError(
            f"{path} cannot be read as a lock ({exc.__class__.__name__}): it may hold live runs, so nothing starts or "
            "ends beside it; delete it once no run of this checkout is active") from exc
    if not isinstance(data, dict):
        raise RecordError(f"{path} cannot be read as a lock (not a JSON object): delete it once no run of this checkout "
                          "is active")
    if isinstance(data.get("holders"), list):
        return [h for h in data["holders"] if isinstance(h, dict)]
    if not data.get("run"):
        return []
    return [{"pid": data.get("pid"), "child": data.get("child"), "run": data.get("run"),
             "manual": bool(data.get("manual")), "repo": data.get("repo"), "files": [], "shared": []}]


def read_checkout_id(gitdir):
    """The stripped concord-id of a git folder, or None when it is absent. It creates nothing and follows no fork
    origin."""
    try:
        return (Path(gitdir) / "concord-id").read_text().strip()
    except OSError:
        return None


def read_fork_record(gitdir):
    """{"snapshot", "origin", "branch", "head"} from the .wt-fork file of a fork made by wt.py; {} when it is absent or
    unreadable. The parse stays lenient: a line without a value reads as an empty value."""
    rec = {}
    try:
        for line in (Path(gitdir) / ".wt-fork").read_text(errors="replace").splitlines():
            key, _, value = line.partition(" ")
            rec[key] = value.strip()
    except OSError:
        pass
    return rec


def plan_run_records(root, tid, plan_rel, ticket_of=None):
    """[(state, meta)] of the ticket's runs in this runs root, oldest first: each run whose state names the ticket
    (a 3.0.x run, which names none, counts when its repo and plan make this ticket's id). A missing meta.json reads
    {}, and a corrupt state or meta drops the run. `ticket_of(state, ids)` resolves a state's ticket id; by default it
    reads the state's own `ticket`."""
    ticket_of = (lambda state, _ids: state.get("ticket")) if ticket_of is None else ticket_of
    out, ids = [], {}
    for run, state in run_records(root, "state.json"):
        meta = read_json(run / "meta.json") if (run / "meta.json").exists() else {}
        if meta is not None and state.get("plan") == plan_rel and ticket_of(state, ids) == tid:
            out.append((state, meta))
    return sorted(out, key=lambda sm: sm[0].get("started") or 0)
