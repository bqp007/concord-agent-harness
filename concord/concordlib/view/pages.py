"""The static pages: the inbox, a task, a session with its runs; record text is always plain text, and no static page
holds a script."""
import os
from typing import Dict, List, Optional

from .load import anchor_id, first_line, fmt_time, iso, num, placed_at, read_decisions
from .model import _count, Item, PhaseView, Projection, RunView, TaskView
from .html import (FLOW_CSS, GOVERN_CSS, PLAN_FIELDS, _folder_source, _run_href, cutoff_banner, fact_html, h, join,
                   live_badge, live_ctx, page, Raw, src_link)
from .flow import _hold_text, _usage, AssignmentView, flow_model, flow_page, rail_svg, task_crumbs, task_tabs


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
