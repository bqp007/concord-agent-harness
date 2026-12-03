"""The decision control, the live view's one writable part. A task takes decisions when it resolves to a governed ticket
with at least one assignment (resolve_ticket). Its task page shows the assignment tree; /tasks/T/decide[/aN] is the
control page; POST /tasks/T/decisions/preview renders the impact preview and records nothing; POST /tasks/T/decisions
hands the proposal to the dispatcher's commit_decision, which decides and records."""
import json
import os
import re
import secrets
from pathlib import Path
from typing import List, Optional

from .. import rules
from .load import _git_out, fmt_time, num, read_checkout_id, sha16
from .model import _at_rev, Fact, pass_estimates, Projection, TaskView
from .html import cutoff_banner, fact_html, h, join, live_ctx, page, Raw
from .flow import AssignmentView, Impact, RunLine, TicketRef
from .server import json_response, Response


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


def backend():
    """The dispatcher's decision functions, the view's one way to them; nothing here reimplements a check of theirs."""
    from .. import decisions
    return decisions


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
