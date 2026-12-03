"""Governance: assignments and the owner's decisions, the instruction revision a run starts with, and the fences that
refuse stale work."""
import contextlib
import json
import os
import re
import sys
import time
from pathlib import Path

from .plan import governed, parse_files, phase_key, phase_spans
from .records import read_jsonl
from .rules import committed, derive as _derive, phase_states, scope_line, stale_reason, superseded
from .base import _trim, die, extract_phase, git_dir, repo_root, runs_root, test_pause, ticket_id, write_text_atomic
from .executors import ANSI
from .tree import in_scope, leaves_checkout
from .store import append_record, decision_lock, governance_file, load_drift, record_child
from .gates import plan_run_records, revision_text, ticket_approved


# Task governance, opt-in per ticket. A ticket whose approved plan text has a line `Governance: on` outside every code
# fence records one assignment per phase when the phase is first delegated (--begin or a dispatch; --parent declares
# the parent), and takes the owner's decisions (amend, hold, release) through commit_decision, the call the owner
# page's write route makes. Decisions commit once, in one sequence per task, under the decision lock; each assignment's
# instruction revision, effective instruction and active holds are derived from the records, nothing else is stored.
# The start, credit, apply and close fences refuse a superseded run or a held assignment with exit 12 and name the
# decisions; --end, --abort and inspection stay allowed. Tickets without the line behave exactly as before.
GOVERN_REFUSED = 12
GOVERN_KINDS = ("amend", "hold", "release")
GOVERN_SOURCES = ("owner-page", "relayed")
GOVERN_SCOPE_KEYS = ("files", "minutes", "budget", "irreversible")
GOVERN_ACK_EXECUTORS = ("opencode", "pi")      # adapters whose report line is the worker's own claim (a worker claim)
GOVERN_OPT_IN = ("--parent applies to governed tickets only: the approved plan has no `Governance: on` line outside a "
                 "code fence, so its runs record no assignments")


def ticket_governed(root, task, text):
    """Whether a ticket stays governed although the approved text in force has no `Governance: on` line: once a
    revision of the ticket opted in (its plan read has the line), or the store holds an assignment or a committed
    decision for it, a later revision without the line, or the plan put back to an earlier approved text, turns no
    fence off and lifts no hold. `text` is the plan on disk; a plan text nobody approved opts nothing in."""
    entry = (load_drift(root).get("tickets") or {}).get(task) or {}
    for r in entry.get("revisions") or []:
        if governed(revision_text({"hash": r["hash"], "path": Path(root) / "plan-reads" / f"{r['hash']}.md"}, text)):
            return True
    return bool(task_assignments(root, task)) or any(r.get("seq") is not None for r in task_decisions(root, task))


def task_assignments(root, task):
    """{assignment id: record} of the task, in record order (a parent is always recorded before its children)."""
    return {r["id"]: r for r in read_jsonl(governance_file(root, "assignments.jsonl"))
            if r.get("task") == task and isinstance(r.get("id"), str)}


def task_decisions(root, task):
    """The task's decision records, refusals included, in record order."""
    return [r for r in read_jsonl(governance_file(root, "decisions.jsonl"))
            if r.get("task") == task and isinstance(r.get("id"), str)]


def next_id(prefix, ids):
    """`<prefix><N>`, N one above the highest number among `ids` with that prefix."""
    return f"{prefix}{max((int(i[1:]) for i in ids if i[:1] == prefix and i[1:].isdigit()), default=0) + 1}"


def latest_seq(decisions):
    return max((r["seq"] for r in committed(decisions)), default=0)


def descendants(assignments, aid):
    """`aid` and every assignment below it, in record order."""
    out = {aid}
    for a, rec in assignments.items():
        if rec.get("parent") in out:
            out.add(a)
    return [a for a in assignments if a in out]


def phase_assignment(assignments, phase):
    """The assignment recorded for a phase, or None."""
    return next((r for r in assignments.values() if phase in ((r.get("scope") or {}).get("phases") or [])), None)


def derive(root, task, assignments=None, decisions=None):
    """{assignment id: ...}, derived by rules.derive from the task's assignment and decision records (a caller may pass
    either in)."""
    assignments = task_assignments(root, task) if assignments is None else assignments
    return _derive(assignments, task_decisions(root, task) if decisions is None else decisions)


def channel():
    """The approval channel a decision came through. Always advisory: nothing proves that the owner, not an agent,
    clicked. The reason is `cmux` when a CMUX* variable is set (the workspace named when CMUX_WORKSPACE_ID is)."""
    ch = {"mode": "advisory",
          "reason": "cmux" if any(k.startswith("CMUX") for k in os.environ) else "no enforced approval exists"}
    if os.environ.get("CMUX_WORKSPACE_ID"):
        ch["cmux_workspace"] = os.environ["CMUX_WORKSPACE_ID"]
    return ch


def run_stale_reason(root, run_dir):
    """stale_reason of the run in `run_dir`, from its start state and the decisions recorded now."""
    try:
        st = json.loads((Path(run_dir) / "state.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(st, dict) or not st.get("assignment") or not st.get("ticket"):
        return None
    return stale_reason(st, derive(root, st["ticket"]))


def run_assignment(run_dir):
    """The assignment a run's start state names (a governed ticket's run), or None."""
    try:
        st = json.loads((Path(run_dir) / "state.json").read_text())
    except (OSError, ValueError):
        return None
    return st.get("assignment") if isinstance(st, dict) else None


def credit_refusal(why):
    return (f"REFUSED (governance): {why}. No credit: run the phase again under the current instruction; --verdict "
            "FAIL, --end and --abort stay allowed")


def govern_fields(gov):
    """The governance fields of a start state and of launch.json."""
    return {k: gov.get(k) for k in ("assignment", "instruction_rev", "decision_seq", "decisions")}


def govern_moved(root, gov):
    """What decisions committed since `gov` was derived changed for its assignment (a new instruction revision, or an
    active hold), naming them; None when nothing did."""
    info = derive(root, gov["ticket"]).get(gov.get("assignment"))
    if info is None:
        return None
    out = []
    if info["rev"] != gov["instruction_rev"]:
        out.append(f"{', '.join(info['decisions'][gov['instruction_rev']:]) or 'a decision'} moved the instruction of "
                   f"assignment {gov['assignment']} to revision {info['rev']} (the input carries revision "
                   f"{gov['instruction_rev']})")
    if info["holds"]:
        out.append(f"assignment {gov['assignment']} is held by {', '.join(info['holds'])}")
    return "; ".join(out) or None


def process_identity(pid):
    """A dict that tells process `pid` apart from a later process with the same pid. macOS: unique_id (p_uniqueid)
    and start_us, read through proc_pidinfo (PROC_PIDUNIQIDENTIFIERINFO = 17, PROC_PIDTBSDINFO = 3) from libproc.
    Linux: boot_id, pid_ns and start_ticks, read from /proc. Other platforms: the pid only. A field that cannot be read
    (the process is gone, or the call is refused) is None; it never raises."""
    import ctypes
    ident = {"pid": pid}
    if sys.platform == "darwin":
        class UniqIdentifierInfo(ctypes.Structure):
            _fields_ = [("p_uuid", ctypes.c_uint8 * 16), ("p_uniqueid", ctypes.c_uint64),
                        ("p_puniqueid", ctypes.c_uint64), ("p_idversion", ctypes.c_int32),
                        ("p_orig_ppidversion", ctypes.c_int32), ("p_reserve2", ctypes.c_uint64),
                        ("p_reserve3", ctypes.c_uint64)]

        class BsdInfo(ctypes.Structure):
            _fields_ = ([(name, ctypes.c_uint32) for name in (
                "pbi_flags", "pbi_status", "pbi_xstatus", "pbi_pid", "pbi_ppid", "pbi_uid", "pbi_gid", "pbi_ruid",
                "pbi_rgid", "pbi_svuid", "pbi_svgid", "rfu_1")]
                + [("pbi_comm", ctypes.c_char * 16), ("pbi_name", ctypes.c_char * 32)]
                + [(name, ctypes.c_uint32) for name in ("pbi_nfiles", "pbi_pgid", "pbi_pjobc", "e_tdev", "e_tpgid")]
                + [("pbi_nice", ctypes.c_int32), ("pbi_start_tvsec", ctypes.c_uint64),
                   ("pbi_start_tvusec", ctypes.c_uint64)])

        ident.update(unique_id=None, start_us=None)
        try:
            libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
            libproc.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p,
                                             ctypes.c_int]
            libproc.proc_pidinfo.restype = ctypes.c_int
            info = UniqIdentifierInfo()
            if libproc.proc_pidinfo(pid, 17, 0, ctypes.byref(info), ctypes.sizeof(info)) >= ctypes.sizeof(info):
                ident["unique_id"] = int(info.p_uniqueid)
            bsd = BsdInfo()
            if (libproc.proc_pidinfo(pid, 3, 0, ctypes.byref(bsd), ctypes.sizeof(bsd)) >= ctypes.sizeof(bsd)
                    and bsd.pbi_pid == pid):
                ident["start_us"] = int(bsd.pbi_start_tvsec) * 1000000 + int(bsd.pbi_start_tvusec)
        except Exception:
            pass
    elif sys.platform.startswith("linux"):
        ident.update(boot_id=None, pid_ns=None, start_ticks=None)
        with contextlib.suppress(Exception):
            ident["boot_id"] = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        with contextlib.suppress(Exception):
            ident["pid_ns"] = os.readlink(f"/proc/{pid}/ns/pid")
        with contextlib.suppress(Exception):
            text = Path(f"/proc/{pid}/stat").read_text()
            # comm (field 2) may hold spaces and parentheses: field 3 starts after the last ")"; start time is field 22
            ident["start_ticks"] = int(text[text.rindex(")") + 1:].split()[19])
    return ident


def launched(repo, run_dir, gov, pid):
    """The post-launch callback: the executor's process identity (read first, so that it most likely still lives;
    an executor that has already exited reads with its fields None on macOS), its harness group on the run's lock
    holder (record_child), then launch.json: the pid, the identity and the harness group (the process group
    run_process starts it in), bound to the run, its assignment, the instruction revision and the decision ids (null
    on an ungoverned ticket)."""
    ident = process_identity(pid)
    record_child(repo, run_dir.name, pid)
    try:
        group = os.getpgid(pid)
    except OSError:
        group = pid
    write_text_atomic(run_dir / "launch.json", json.dumps(
        {"run_id": run_dir.name, **govern_fields(gov or {}), "executor_pid": pid, "executor_identity": ident,
         "harness_group": group, "at": time.time()}))


def identity_fields():
    """The identity fields every new run's start state records: the dispatcher's process identity and, when
    CMUX_WORKSPACE_ID is set, the cmux workspace."""
    out = {"dispatcher_identity": process_identity(os.getpid())}
    if os.environ.get("CMUX_WORKSPACE_ID"):
        out["cmux_workspace"] = os.environ["CMUX_WORKSPACE_ID"]
    return out


def run_extra(gov):
    """The start-state fields every new run records: identity_fields and, on a governed ticket, the run's assignment,
    instruction revision, decision sequence and decision ids."""
    return {**identity_fields(), **(govern_fields(gov) if gov else {})}


def governance_block(gov):
    """The prompt's governance block: one committed revision of the assignment's instruction, and the request to echo
    the decision ids in the report. A line of the instruction that starts like the GOVERNANCE line or the DECISIONS
    echo is quoted, so the owner's words never pass for either."""
    instruction = "\n".join(f"> {line}" if re.match(r"\s*(GOVERNANCE|DECISIONS):", line) else line
                             for line in gov["instruction"].splitlines())
    return (f"\nGOVERNANCE: assignment={gov.get('assignment') or '-'} revision={gov['instruction_rev']} "
            f"seq={gov['decision_seq']} decisions={','.join(gov['decisions']) or '-'}\n"
            "Effective instruction (the owner's decisions for this assignment; binding, and above the phase text where "
            f"the two differ):\n{instruction}\n"
            "End your report block with the line `DECISIONS: <the decision ids of the GOVERNANCE line>` (`-` for none).\n")


def record_relayed(root, task, phase, relayed):
    """Relayed words (--user-approved) on a governed ticket lift nothing: no DRIFT BLOCK lift and no hold release. They
    are recorded before any gate, so also at a DRIFT BLOCK, as a refusal with source relayed, naming the phase's
    assignment (none before the phase's first run)."""
    with decision_lock(root):
        decisions = task_decisions(root, task)
        mine = phase_assignment(task_assignments(root, task), phase)
        append_record(governance_file(root, "decisions.jsonl"), {
            "id": next_id("d", [r["id"] for r in decisions]), "task": task, "seq": None, "kind": "refusal",
            "request_kind": "user-approved", "assignment": mine["id"] if mine else None, "phase": phase,
            "text": relayed, "key": None, "source": "relayed", "channel": channel(), "at": time.time(),
            "refused": "relayed words lift nothing on a governed ticket: no DRIFT BLOCK lift and no hold release"})


def govern_start(repo, root, plan_rel, phase, files, label, parent, dry):
    """The start fence's first check on a governed ticket, under the decision lock. Returns the run's governance:
    its assignment (recorded here at the phase's first real run, with the declared --parent or none, `root-default`;
    a dry run records nothing), the instruction revision, sequence and decision ids of the instruction derived now,
    and, when the assignment is held (or a new one's parent is), the refusal text. --parent must name an assignment of
    the ticket, and the one an existing assignment declared (exit 2 otherwise)."""
    task = ticket_id(repo, plan_rel)[0]
    with decision_lock(root):
        assignments, decisions = task_assignments(root, task), task_decisions(root, task)
        mine = phase_assignment(assignments, phase)
        if parent and parent not in assignments:
            die(f"--parent {parent}: this ticket has no assignment {parent} (it has: {', '.join(assignments) or 'none'})")
        if mine is not None and parent and mine.get("parent") != parent:
            die(f"phase {phase} is assignment {mine['id']}, delegated under {mine.get('parent') or 'no parent'}; "
                f"--parent {parent} cannot move it")
        der = derive(root, task, assignments, decisions)
        if mine is None and not dry:
            if parent and der[parent]["holds"]:
                return {"refusal": f"REFUSED (governance): assignment {parent} is held by "
                                   f"{', '.join(der[parent]['holds'])}; no new work starts under it"}
            mine = {"id": next_id("a", assignments), "task": task, "parent": parent or None,
                    "parent_source": "declared" if parent else "root-default",
                    "scope": {"phases": [phase], "files": list(files)}, "label": label, "created_at": time.time()}
            append_record(governance_file(root, "assignments.jsonl"), mine)
            assignments[mine["id"]] = mine
            der = derive(root, task, assignments, decisions)
        info = der.get(mine["id"]) if mine else None
        gov = {"ticket": task, "assignment": mine["id"] if mine else None,
               "instruction_rev": info["rev"] if info else 0, "decision_seq": latest_seq(decisions),
               "decisions": info["decisions"] if info else [],
               "instruction": info["instruction"] if info else scope_line({"scope": {"phases": [phase],
                                                                                     "files": list(files)}})}
        if info and info["holds"] and not dry:
            gov["refusal"] = (f"REFUSED (governance): assignment {mine['id']} (phase {phase}) is held by "
                              f"{', '.join(info['holds'])}; no run starts while it is held")
        return gov


def assess_decision(root, task, plan_rel, approved, rev, assignments, decisions, req):
    """What commit_decision finds about request `req` against these records, writing nothing: {"errors": [text],
    "refused": [(code, text)], "hold": the committed hold a release names, or None, "affected": [assignment ids]}.
    Errors make the request malformed (nothing is recorded). Refusals are what the advisory channel cannot take
    (recorded with no seq), coded `relayed` (relayed words), `widens` (files beyond the plan's Files and
    Follow-through, or leaving the checkout), `limits` (minutes, budget or an irreversible action), `owner-hold` (the
    release of an owner hold) and `condition` (a release whose phase condition does not hold). Affected is what the
    decision would govern: for an amend or a hold the selected assignment and every assignment below it now, for a
    release what its hold affected; empty when there are errors. `approved` and `rev` are ticket_approved's result.
    commit_decision calls it under the decision lock; the owner page's impact preview calls it without the lock, so a
    decision that commits in between can change what the commit finds."""
    kind, aid, scope, key = req.get("kind"), req.get("assignment"), req.get("scope"), req.get("key")
    done = committed(decisions)
    numbers = list(dict.fromkeys(k for k, _, _ in phase_spans(approved)))
    errors, hold = [], None
    if kind not in GOVERN_KINDS:
        errors.append(f"kind must be one of {', '.join(GOVERN_KINDS)}")
    if not isinstance(aid, str) or aid not in assignments:
        errors.append(f"this ticket has no assignment {aid!r}")
    if not (isinstance(req.get("text"), str) and req["text"].strip()):
        errors.append("text must hold the owner's words")
    if not (isinstance(key, str) and key):
        errors.append("key must be a non-empty string")
    if req.get("source") not in GOVERN_SOURCES:
        errors.append(f"source must be one of {', '.join(GOVERN_SOURCES)}")
    if kind == "hold":
        cond = req.get("release_condition")
        # At most 32 characters: int() refuses a number of more than 4300 digits, and the page sends any text here.
        m = re.fullmatch(r"phase:(\S{1,32})", cond) if isinstance(cond, str) else None
        if cond != "owner" and not (m and phase_key(m.group(1)) in numbers):
            errors.append("release_condition must be `owner` or `phase:<N>` naming a phase of the plan")
    if kind == "release":
        hold = next((r for r in done if r.get("kind") == "hold" and r["id"] == req.get("hold")), None)
        if hold is None:
            errors.append(f"this ticket has no committed hold {req.get('hold')!r}")
        elif any(r.get("kind") == "release" and r.get("hold") == hold["id"] for r in done):
            errors.append(f"hold {hold['id']} is already released")
    if scope is not None and (kind != "amend" or not isinstance(scope, dict) or set(scope) - set(GOVERN_SCOPE_KEYS)
                              or not (isinstance(scope.get("files", []), list)
                                      and all(isinstance(f, str) for f in scope.get("files", [])))):
        errors.append(f"scope applies to an amend and holds only {', '.join(GOVERN_SCOPE_KEYS)} (files: paths)")
    if errors:
        return {"errors": errors, "refused": [], "hold": hold, "affected": []}
    refused = []
    if req["source"] == "relayed":
        refused.append(("relayed", "relayed words lift nothing: a decision commits only from the owner's own page"))
    if scope:
        allowed = [f for n in numbers for f in parse_files(extract_phase(approved, n))]
        if wide := [f for f in scope.get("files") or [] if leaves_checkout(f) or not in_scope(f, allowed)]:
            refused.append(("widens", "the amend widens the delegated files beyond the plan's Files and Follow-through ("
                            + ", ".join(wide) + "): that takes a new plan revision and its approval"))
        if named := [k for k in ("minutes", "budget", "irreversible") if k in scope]:
            refused.append(("limits", f"the amend names {', '.join(named)}: time, budget and irreversible actions "
                                      "need an enforced approval channel, and this one is advisory"))
    if hold is not None:
        cond = str(hold.get("release_condition") or "")
        if cond == "owner":
            refused.append(("owner-hold", f"{hold['id']} is an owner hold: only an enforced approval channel releases "
                                          f"it, and this one is advisory ({channel()['reason']})"))
        elif cond.startswith("phase:"):
            n = phase_key(cond[len("phase:"):])
            word = phase_states(root, approved, rev["n"], plan_run_records(root, task, plan_rel),
                                gov=derive(root, task, assignments, decisions)).get(n, ("NOT RUN", ""))[0]
            if word != "PASS":
                refused.append(("condition", f"the release condition of {hold['id']} does not hold: phase {n} is "
                                             f"{word}, not PASS"))
    affected = list(hold.get("affected") or []) if hold is not None else descendants(assignments, aid)
    return {"errors": [], "refused": refused, "hold": hold, "affected": affected}


def commit_decision(repo, plan_rel, request):
    """Commit one owner decision on a governed ticket: the call the owner page's write route makes (no command-line
    flag reaches it, so no agent gets a one-line owner command). Request: kind (amend, hold, release), assignment,
    text, expected_seq, key, source (owner-page or relayed), release_condition (a hold: `owner`, or `phase:<N>`, met
    when phase N is PASS), hold (a release), scope (an amend, optional: files, minutes, budget, irreversible). Under
    the decision lock, in this order: a key seen before returns that first result (status duplicate); an expected_seq
    that is not the latest commits nothing and returns the committed decisions (stale); a malformed request records
    nothing (error); a request the advisory channel cannot take is recorded as a refusal with no seq (refused):
    relayed words, an amend that widens the files beyond the plan's Files and Follow-through or names minutes, budget
    or an irreversible action, the release of an owner hold, a release whose condition does not hold; otherwise one
    record with seq = latest + 1 (committed). An amend or a hold affects the selected assignment and every assignment
    below it now; a release affects what its hold affected."""
    repo = Path(repo)
    root = runs_root(repo)
    task = ticket_id(repo, plan_rel)[0]
    try:
        text = (repo / plan_rel).read_text()
    except OSError:
        text = ""
    approved, rev = ticket_approved(root, task, text)
    if rev is None or not (governed(approved) or ticket_governed(root, task, text)):
        return {"status": "error", "error": f"{plan_rel} has no approved revision with a `Governance: on` line"}
    req = request if isinstance(request, dict) else {}
    with decision_lock(root):
        decisions = task_decisions(root, task)
        key = req.get("key")
        first = next((r for r in decisions if r.get("key") == key), None) if isinstance(key, str) and key else None
        if first is not None:
            return {"status": "duplicate", "decision": first}
        latest, expected = latest_seq(decisions), req.get("expected_seq")
        if type(expected) is not int:
            return {"status": "error", "error": "expected_seq must be an integer"}
        if expected != latest:
            return {"status": "stale", "latest_seq": latest, "decisions": committed(decisions)}
        assignments = task_assignments(root, task)
        found = assess_decision(root, task, plan_rel, approved, rev, assignments, decisions, req)
        if found["errors"]:
            return {"status": "error", "error": "; ".join(found["errors"])}
        test_pause("commit")
        kind, aid = req["kind"], req["assignment"]
        base = {"task": task, "assignment": aid, "text": req["text"], "key": key, "source": req["source"],
                "channel": channel(), "expected_seq": expected, "at": time.time(),
                **{k: req[k] for k in ("hold", "release_condition", "scope") if k in req}}
        rec_id = next_id("d", [r["id"] for r in decisions])
        if found["refused"]:
            rec = {"id": rec_id, "seq": None, "kind": "refusal", "request_kind": kind, **base,
                   "refused": "; ".join(text for _, text in found["refused"])}
            append_record(governance_file(root, "decisions.jsonl"), rec)
            return {"status": "refused", "decision": rec}
        rec = {"id": rec_id, "seq": latest + 1, "kind": kind, **base, "affected": found["affected"]}
        append_record(governance_file(root, "decisions.jsonl"), rec)
        return {"status": "committed", "decision": rec}


def phase_run_folder(name):
    """Whether a run folder holds a phase run: not a dry run, a lint or a review."""
    return not name.split("-", 2)[-1].startswith(("dry-", "lint-", "review-"))


def governed_runs(root, task):
    """[(run folder, start state)] of the task's phase runs that name an assignment, oldest first."""
    out = []
    for path in Path(root).glob("*/state.json"):
        if not phase_run_folder(path.parent.name):
            continue
        with contextlib.suppress(OSError, ValueError):
            st = json.loads(path.read_text())
            if isinstance(st, dict) and st.get("ticket") == task and st.get("assignment"):
                out.append((path.parent, st))
    return sorted(out, key=lambda r: r[1].get("started") or 0)


def decisions_claim(log_path):
    """The decision ids of the last `DECISIONS:` line of a run's output, or None when it has none."""
    claim = None
    with contextlib.suppress(OSError):
        for line in ANSI.sub("", Path(log_path).read_bytes().decode("utf-8", "replace")).splitlines():
            m = re.match(r"\s*DECISIONS:\s*(.*)$", line)
            if m:
                claim = [d for d in re.split(r"[,\s]+", m.group(1)) if d]
    return claim


def prompt_carries(prompt, aid, decision_id):
    """Whether a prompt's GOVERNANCE line names assignment `aid` and decision `decision_id`."""
    with contextlib.suppress(OSError):
        for line in Path(prompt).read_text(errors="replace").splitlines():
            m = re.fullmatch(r"GOVERNANCE: assignment=(\S+) revision=\d+ seq=\d+ decisions=(\S+)", line.strip())
            if m and m.group(1) == aid and decision_id in m.group(2).split(","):
                return True
    return False


def not_launched_reason(run_dir):
    """Why a finished executor run never started its worker: its NOT RUN report line or its RESOURCE LIMIT line."""
    for path, mark in ((run_dir / "report.md", "NOT RUN"), (run_dir / "output.log", "RESOURCE LIMIT")):
        with contextlib.suppress(OSError):
            for line in path.read_text(errors="replace").splitlines():
                if line.startswith(mark):
                    return _trim(line)
    return "no launch record: the executor never started"


def run_instruction_states(run_dir, st, decision_id):
    """The instruction states one run of an affected assignment shows for a decision, each from its own evidence."""
    rid, aid, rows = run_dir.name, st.get("assignment"), []
    row = lambda state, evidence: rows.append({"state": state, "run": rid, "evidence": evidence})
    carried = decision_id in (st.get("decisions") or [])     # the instruction the run's input was built from
    if carried and prompt_carries(run_dir / "prompt.txt", aid, decision_id):
        row("prepared", "prompt.txt of the phase run carries the decision in its GOVERNANCE line (no proof that a "
                        "worker started)")
    if not carried:
        return rows
    reported, aborted = (run_dir / "report.md").exists(), (run_dir / "aborted").exists()
    if st.get("registering"):           # refused at its registration: the start state was never written
        if reported or aborted:
            row("not launched", not_launched_reason(run_dir))
        return rows
    revision = f"assignment {aid} at instruction revision {st.get('instruction_rev')}"
    if st.get("mode") == "session":
        row("opened, worker unverified", f"start state of a --begin run ({revision}); nothing but its label "
                                         f"({st.get('name') or '-'}) binds a worker to it")
        row("not observable", "worker-acknowledged: a session acknowledges with --ack, which this version lacks")
        return rows
    try:
        launch = json.loads((run_dir / "launch.json").read_text())
    except (OSError, ValueError):
        launch = None
    if not isinstance(launch, dict):
        if reported or aborted:
            row("not launched", not_launched_reason(run_dir))
        else:
            row("opened", f"start state written after the run lock ({revision}); no launch record yet")
        return rows
    row("opened", f"start state written after the run lock ({revision})")
    if launch.get("assignment") != aid or decision_id not in (launch.get("decisions") or []):
        return rows
    row("started", f"launch.json: executor pid {launch.get('executor_pid')}, harness group "
                   f"{launch.get('harness_group')}, {revision}")
    if reported:
        row("resumed", "closing record (report.md) of the started run")
    elif not aborted:
        row("resumed", "the started run is past its baseline (its launch record follows the baseline)")
    if st.get("executor") in GOVERN_ACK_EXECUTORS:
        claim = decisions_claim(run_dir / "output.log") if reported else None
        if claim is not None and decision_id in claim:
            row("worker-acknowledged", "worker claim: the DECISIONS line of the run's report names the decision")
        elif not reported and not aborted:
            row("not observable", "worker-acknowledged: the report line arrives at the end of the run")
    else:
        row("not observable", f"worker-acknowledged: the {st.get('executor') or 'unknown'} adapter supplies no "
                              "acknowledgement")
    return rows


def instruction_states(root, task, decision_id):
    """{assignment id: [{"state", "run", "evidence"}]} for each assignment a committed decision affects, each state
    shown only from its own evidence: recorded (the decision record), then, for an amend, per phase run of the
    assignment under an instruction that carries the decision: prepared, opened (`opened, worker unverified` for a
    --begin run), not launched, started, resumed, and worker-acknowledged (an OpenCode or pi report line, a worker
    claim) or not observable (an adapter that supplies no acknowledgement). A dry run shows nothing."""
    rec = next((r for r in task_decisions(root, task) if r["id"] == decision_id), None)
    if rec is None or type(rec.get("seq")) is not int:
        return {}
    runs = governed_runs(root, task) if rec.get("kind") == "amend" else []
    out = {}
    for aid in rec.get("affected") or []:
        out[aid] = [{"state": "recorded", "run": None, "evidence": f"decision record {decision_id} (seq {rec['seq']}, "
                                                                   f"{rec['kind']}, source {rec.get('source')})"}]
        for run_dir, st in runs:
            if st.get("assignment") == aid:
                out[aid] += run_instruction_states(run_dir, st, decision_id)
    return out


def fork_governed_runs(repo, since):
    """[(run folder, start state)] of the checkout's governed phase runs started since `since`, oldest first."""
    out = []
    for path in runs_root(repo).glob("*/state.json"):
        if not phase_run_folder(path.parent.name):
            continue
        with contextlib.suppress(OSError, ValueError):
            st = json.loads(path.read_text())
            if (isinstance(st, dict) and st.get("repo") == str(repo) and st.get("assignment") and st.get("ticket")
                    and (st.get("started") or 0) >= since):
                out.append((path.parent, st))
    return sorted(out, key=lambda r: r[1].get("started") or 0)


def run_executed(run_dir, st):
    """Whether a run may have changed its checkout: a session run past its registration, or an executor run whose
    launch record exists. A run refused or stopped before its executor started changed nothing."""
    return not st.get("registering") and (st.get("mode") == "session" or (Path(run_dir) / "launch.json").exists())


def run_passed(run_dir):
    """Whether a run's meta.json records the verdict PASS."""
    with contextlib.suppress(OSError, ValueError):
        meta = json.loads((Path(run_dir) / "meta.json").read_text())
        return isinstance(meta, dict) and meta.get("verdict") == "PASS"
    return False


def fork_stale_reason(repo, since, joined=None):
    """The apply fence: why the fork's work may not be applied, naming the decisions, or None. Every assignment its
    governed runs since `since` name must be free of holds. The run whose graded candidate is joined (`joined`, a run
    id) must be current. And when a superseded run may have changed the fork (run_executed: aborted runs count, their
    output stays; a run refused before launch does not), its output may still be in the fork, so a run of the same
    assignment at the current revision must have changed the fork and passed since: a current run is always newer
    than a superseded one, and its PASS judged the tree the superseded output left. A later run that changed nothing
    and has no verdict unlocks nothing, graded or --ungraded."""
    root, ders, why, groups = runs_root(repo), {}, [], {}
    for run_dir, st in fork_governed_runs(repo, since):
        groups.setdefault((st["ticket"], st["assignment"]), []).append((run_dir, st))
    for (task, aid), runs in groups.items():
        der = ders.setdefault(task, derive(root, task))
        info = der.get(aid) or {}
        reasons = [f"assignment {aid} is held by {', '.join(info['holds'])}"] if info.get("holds") else []
        stale = [(run_dir.name, st) for run_dir, st in runs
                 if (run_executed(run_dir, st) or run_dir.name == joined) and superseded(st, der)]
        accepted = any(not superseded(st, der) and run_executed(run_dir, st) and run_passed(run_dir) for run_dir, st in runs)
        for name, st in stale:
            if name == joined or not accepted:
                rev = st.get("instruction_rev") or 0
                reasons.append(f"run {name} is superseded: {', '.join(info['decisions'][rev:])} amended assignment "
                               f"{aid} after the run started at instruction revision {rev} (now {info['rev']})"
                               + ("" if name == joined else
                                  ", and no run of the assignment at the current revision has passed since"))
        why += [r for r in reasons if r not in why]
    return ("REFUSED (governance): the fork's work is stale: " + "; ".join(why) + ". Nothing is applied; run the phase "
            "again in the fork under the current instruction and record its verdict") if why else None


def cmd_govern_check(args):
    """--govern-check (wt.py join, holding the decision lock while it applies a patch itself): exit 12 with the refusal
    when the fork's work is stale (fork_stale_reason), else 0. It takes no lock."""
    repo = repo_root(args.repo or os.getcwd())
    try:
        since = (git_dir(repo) / ".wt-fork").stat().st_mtime
    except OSError:
        since = 0
    if why := fork_stale_reason(repo, since):
        print(why)
        return GOVERN_REFUSED
    print("governance: no stale run and no held assignment in this checkout")
    return 0


def report_governance(root, approved, rev, runs, der):
    """The close fence: the refusal text while a phase of a governed ticket is SUPERSEDED or an assignment is held."""
    why = [f"phase {n} is SUPERSEDED ({detail})" for n, (word, detail) in
           phase_states(root, approved, rev and rev["n"], runs, gov=der).items() if word == "SUPERSEDED"]
    why += [f"assignment {aid} is held by {', '.join(info['holds'])}" for aid, info in der.items() if info["holds"]]
    return ("REFUSED (governance): --report closes only when each phase's latest run is current and no assignment is "
            "held: " + "; ".join(why) + ". Nothing was written.") if why else None
