"""The decision control, the live view's one writable part. A task takes decisions when it resolves to a governed ticket
with at least one assignment (resolve_ticket). Its task page shows the assignment tree; /tasks/T/decide[/aN] is the
control page; POST /tasks/T/decisions/preview renders the impact preview and records nothing; POST /tasks/T/decisions
hands the proposal to the dispatcher's commit_decision, which decides and records."""
import json
import os
import re
import secrets
from pathlib import Path
from typing import List, Optional, Tuple

from .. import rules
from .load import _git_out, fmt_time, num, read_checkout_id, sha16
from .model import _at_rev, Fact, pass_estimates, Projection, Published, TaskView
from .html import cutoff_banner, fact_html, h, join, live_ctx, page, Raw
from .flow import AssignmentView, Impact, RunLine, TicketRef
from .server import json_response, Response


def decision_page(proj: Projection, d: dict) -> str:
    """The read-only page of one committed or refused decision, at /tasks/<task>/decisions/<id> (depth 3): one fact per
    field the record holds, and live, for a task that takes decisions, its instruction states."""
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
    states = states_section(ctx.ticket, d) if ctx is not None and ctx.ticket is not None else None
    body = join(nav, h("h1", None, "Decision %s: %s" % (d["id"], kind_text)), *[fact_html(f) for f in facts],
                states)
    return page("Decision %s" % d["id"], 3, cutoff_banner(proj), body)


DECIDE_ROUTE = re.compile(r"/decide(?:/(a[0-9]{1,9}))?")      # the rest of a task path that shows the control page
DECISION_FIELDS = ("kind", "assignment", "text", "scope", "release_condition", "hold")   # what the page proposes
COMMIT_FIELDS = DECISION_FIELDS + ("expected_seq", "key")
COMMIT_STATUS = {"committed": 201, "duplicate": 200, "stale": 409, "refused": 422, "error": 400}


def backend():
    """The dispatcher's decision functions, the view's one way to them; nothing here reimplements a check of theirs."""
    from .. import decisions
    return decisions


def resolve_ticket(pub: Published, task_id: str) -> Optional[TicketRef]:
    """The ticket of task `task_id` when it takes decisions, else None: a live ticket whose checkout still has the id
    that its key names, whose git common dir holds the records root the server reads (compared by realpath), and whose
    store holds at least one assignment of the task. It only reads, so it creates no checkout id and no folder; a
    SystemExit from the backend counts as None."""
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


def assignment_views(ref: TicketRef, proj: Projection) -> List[AssignmentView]:
    """The task's assignments in record order, from one read of the store. The runs of an assignment are the task's
    phase runs whose start state names it, oldest first."""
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


def impact(ref: TicketRef, proj: Projection, proposal: dict) -> Impact:
    """The impact preview of `proposal` (the request body: some of DECISION_FIELDS). It writes nothing and never runs
    --estimate. The first check is the one that commit_decision makes first; assess_decision makes the others. Only an
    amend without errors and refusals commits a new revision, so only it moves rev_after and fills recheck and redo."""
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


def _named(v: AssignmentView) -> str:
    return "%s: phase %s%s" % (v.aid, ", ".join(v.phases) if v.phases else "none", " (%s)" % v.label if v.label else "")


def _held_by(v: AssignmentView) -> str:
    return ", held by %s" % ", ".join(str(x.get("id")) for x in v.holds) if v.holds else ""


def _release_words(condition, owner: str, phase: str, other: str) -> str:
    """`owner` for an owner hold, `phase` with its key for a hold that a phase's PASS releases, else `other`."""
    if condition == "owner":
        return owner
    if isinstance(condition, str) and condition.startswith("phase:"):
        return phase % condition[len("phase:"):]
    return other


def decide_page(proj: Projection, t: TaskView, views: List[AssignmentView], selected: Optional[str], ch: dict,
                depth: int) -> str:
    """The control page: the form that proposes a decision, and the two sections where decide.js shows its preview and
    its result. Depth 2 at /tasks/T/decide and 3 at /tasks/T/decide/aN."""
    rel = "../" * (depth - 2)
    ids = [v.aid for v in views]
    chosen = selected if selected in ids else (ids[0] if ids else None)

    options = [h("option", {"value": v.aid, "selected": "selected" if v.aid == chosen else None},
                 "%s, revision %s%s" % (_named(v), v.rev, _held_by(v))) for v in views]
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
            holds.append(h("option", {"value": x.get("id"), "data-assignment": x.get("assignment")},
                           "%s: hold on %s%s" % (x.get("id"), x.get("assignment"), _release_words(
                               x.get("release_condition"), ", an owner hold", ", released when phase %s passes",
                               ", release condition unknown"))))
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


GATE_TEXT = {
    "unchanged": "No approved phase text changes, so no new verifier run or go is needed; the amended instruction "
                 "binds the affected assignments' next runs.",
    "new-revision": "This widens the delegated files: that needs a new plan revision, a verifier APPROVE and the "
                    "owner's go. Here the backend refuses it and records the refusal.",
    "none": "No gate: a hold stops new runs of the affected assignments until it is released, and a release lets them "
            "start again.",
}


def _part(name: str, title: str, *inner) -> Raw:
    return h("div", {"class": name}, h("h3", None, title), *inner)


def _list(items: List[Raw], none: str) -> Raw:
    return h("ul", None, *items) if items else h("p", None, none)


def _runs(v: AssignmentView) -> Optional[Raw]:
    if not v.runs:
        return None
    return h("ul", None, *[h("li", {"class": "run", "data-run": r.run_id},
                             "%s: %s%s%s" % (r.run_id, r.label, ", verdict %s" % r.verdict if r.verdict else "",
                                             ", superseded" if r.superseded else "")) for r in v.runs])


def _problems(imp: Impact) -> List[Raw]:
    """What the backend will not take: an error commits nothing, a refusal is recorded."""
    parts = []
    if imp.errors:
        parts.append(h("div", {"class": "errors"}, h("p", None, "This request cannot be committed:"),
                       h("ul", None, *[h("li", {"class": "error"}, e) for e in imp.errors])))
    if imp.refused:
        parts.append(h("div", {"class": "refusals"},
                       h("p", None, "The backend will refuse this and record the refusal:"),
                       h("ul", None, *[h("li", {"class": "will-refuse", "data-code": code}, text)
                                       for code, text in imp.refused])))
    return parts


def _change(imp: Impact) -> Raw:
    prop, kind = imp.proposal, imp.proposal.get("kind")
    if kind == "amend":
        change = "New instruction for %s and the assignments below it" % prop.get("assignment")
        scope = prop.get("scope")
        if isinstance(scope, dict) and isinstance(scope.get("files"), list) and scope["files"]:
            change += ": files restricted to %s" % ", ".join(str(f) for f in scope["files"])
    elif kind == "hold":
        change = "Hold on %s and the assignments below it, released %s" % (
            prop.get("assignment"), _release_words(prop.get("release_condition"), "by the owner only",
                                                   "when phase %s passes", "under an unknown condition"))
    elif kind == "release":
        change = "Release hold %s" % prop.get("hold")
        if isinstance(imp.hold, dict):
            change += " (on %s)" % ", ".join(str(a) for a in (imp.hold.get("affected") or []))
    else:
        change = "Unknown kind %s" % kind
    words = prop.get("text")
    return _part("change", "The change", h("p", None, change),
                 h("blockquote", {"class": "words"}, str(words) if words else ""))


def _affected(imp: Impact) -> Raw:
    items = []
    for v in imp.affected:
        after = imp.rev_after[v.aid]
        items.append(h("li", {"class": "affected", "data-assignment": v.aid, "data-revision-now": str(v.rev),
                              "data-revision-after": str(after)},
                       "%s, instruction revision %s → %s%s" % (_named(v), v.rev, after, _held_by(v)), _runs(v)))
    return _part("affected", "Who is affected", _list(items, "No assignment."))


def _undo(imp: Impact) -> Raw:
    written = [h("li", {"class": "written", "data-run": run, "data-file": f}, "%s (run %s)" % (f, run))
               for run, f in imp.written]
    credited = [h("li", {"class": "credited", "data-run": r.run_id},
                  "%s (phase %s): PASS" % (r.run_id, r.phase if r.phase is not None else "unknown"))
                for r in imp.credited]
    return _part("undo", "Effects past undoing",
                 h("p", None, "Files already written:"), _list(written, "None recorded."),
                 h("p", {"class": "external", "data-recorded": "no"},
                   "External actions: not recorded; Concord keeps no record of actions outside the checkout."),
                 h("p", None, "Runs already credited:"), _list(credited, "None."))


def _eta(imp: Impact) -> Raw:
    minutes = "" if imp.estimate is None else format(imp.estimate, "g")
    redo = [h("li", {"class": "redo", "data-phase": phase, "data-minutes": format(m, "g") if m is not None else ""},
              "Phase %s passes again: %s" % (phase, "%s min by the plan's Passes block" % format(m, "g")
                                             if m is not None else "no minutes in the plan's Passes block"))
            for phase, m in imp.redo]
    return _part("eta", "ETA change",
                 h("p", {"class": "eta", "data-estimate": minutes},
                   ("Recorded estimate: %s min." % minutes if minutes else "No estimate is recorded.")
                   + " The preview never runs --estimate."), _list(redo, "ETA change: unknown."))


def preview_section(imp: Impact) -> Raw:
    """The impact preview of one proposed decision. Its data-key and data-expected-seq are what the commit sends."""
    independent = [h("li", {"class": "independent", "data-assignment": v.aid}, _named(v), _runs(v))
                   for v in imp.independent]
    recheck = [h("li", {"class": "recheck", "data-run": r.run_id},
                 "Phase %s, run %s: its PASS stops counting once this commits; the phase must pass again"
                 % (r.phase if r.phase is not None else "unknown", r.run_id)) for r in imp.recheck]
    return h("section", {"id": "preview", "data-ready": "no" if imp.errors else "yes",
                         "data-expected-seq": str(imp.latest_seq), "data-key": imp.key},
             h("h2", None, "Impact preview"), *_problems(imp), _change(imp), _affected(imp),
             _part("independent", "Independent work that continues", _list(independent, "None.")),
             _part("recheck", "Evidence to check again",
                   _list(recheck, "None: no PASS of the affected work stops counting.")),
             _part("gate", "Gate cost", h("p", {"class": "gate", "data-gate": imp.gate}, GATE_TEXT[imp.gate])),
             _undo(imp), _eta(imp),
             h("p", {"class": "channel"}, "Approval channel: " + channel_label(imp.channel) +
               ". The backend checks the decision again when you commit."))


def states_section(ref: TicketRef, d: dict) -> Raw:
    """The decision's instruction states per assignment; each is shown only from its own evidence."""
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


WRITE_ROUTE = re.compile(r"/tasks/([0-9a-f]{16}|unmatched)/decisions(/preview)?")
