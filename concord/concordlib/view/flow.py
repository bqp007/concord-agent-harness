"""A task's Flow tab: the stages and their edges from the projection, the map drawn as SVG, the drawer and the
legend."""
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .. import rules
from .load import REPORT_HEAD, _epoch, anchor_id, first_line, num, placed_at
from .model import RUNNING, _at_rev, _count, _derived, Fact, PhaseView, Projection, RunView, TaskView
from .html import (PLAN_FIELDS, _folder_source, _run_href, cutoff_banner, fact_html, h, join, live_badge, live_ctx,
                   page, Raw)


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
    edges: List[List[str]]                  # [src, dst, kind, label]; kind: flow, future, retry, ask, answer, decision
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


class TaskEvidence:
    """What the records placed at the cutoff say about a task's phases: the runs of each phase, the assignment and the
    amends each run is under, and the state its records give an attempt. Only decisions whose task is t's count
    (assignment ids repeat across tasks)."""

    def __init__(self, proj: Projection, t: TaskView, decisions: Optional[List[dict]],
                 views: Optional[List["AssignmentView"]]):
        self.proj, self.t, self.views = proj, t, views
        self.decs = [d for d in (decisions or []) if d.get("task") == t.task_id]
        self.amends = sorted((d for d in self.decs if d.get("kind") == "amend" and type(d.get("seq")) is int),
                             key=lambda d: d["seq"])
        self.folders = {f.run_id: f for f in proj.records.runs}
        self.by_key: Dict[str, PhaseView] = {}
        for ph in t.phases:
            self.by_key.setdefault(ph.key, ph)
        self.derived = _derived(self.decs, {self.aid_of(rv) for rv in t.runs})
        self.runs = {k: [rv for rv in t.runs if rv.kind == "phase" and rv.phase == k] for k in self.by_key}
        self.aid_phase: Dict[str, str] = {}
        for v in views or []:
            if v.phases and v.phases[0] in self.by_key:
                self.aid_phase.setdefault(v.aid, v.phases[0])
        for rv in t.runs:
            if self.aid_of(rv) and rv.phase in self.by_key:
                self.aid_phase.setdefault(self.aid_of(rv), rv.phase)
        self.phase_aid = {k: next((a for a, p in self.aid_phase.items() if p == k), "") for k in self.by_key}
        self.held = {v.aid: v.holds for v in views or []}

    def start(self, rv: RunView) -> dict:
        """The run's start state ({} when it has none)."""
        f = self.folders.get(rv.run_id)
        return f.state if f is not None and isinstance(f.state, dict) else {}

    def aid_of(self, rv: RunView) -> str:
        a = self.start(rv).get("assignment")
        return a if isinstance(a, str) else ""

    def amends_of(self, aid: str) -> List[dict]:
        return [d for d in self.amends if aid and isinstance(d.get("affected"), list) and aid in d["affected"]]

    def superseder(self, rv: RunView) -> Optional[dict]:
        """The committed amend that superseded the run: the first one after its instruction revision."""
        state = _at_rev(self.start(rv))
        k = state["instruction_rev"]
        if not rules.superseded(state, self.derived):
            return None
        info = self.derived.get(self.aid_of(rv)) or {}
        later = info.get("decisions") or []
        nxt = later[max(k, 0)] if len(later) > max(k, 0) else None
        return next((d for d in self.decs if d.get("id") == nxt), None)

    def try_no(self, rv: RunView) -> int:
        """The run's try number within its phase: its position among the phase's counted runs; 0 when it is not a
        counted run (a refusal before launch, an aborted run, a dry run, a lint or a review)."""
        if rv.phase_run is not True:
            return 0
        counted = [o for o in self.runs.get(rv.phase or "", []) if o.phase_run is True]
        return counted.index(rv) + 1 if rv in counted else 0

    def holds_note(self, k: str) -> str:
        hs = self.held.get(self.phase_aid[k]) or []
        return " Assignment %s is %s." % (self.phase_aid[k], ", ".join(_hold_text(x) for x in hs)) if hs else ""

    def done(self, k: str) -> bool:
        return self.by_key[k].state == "PASS"

    def next_amend(self, k: str) -> Optional[dict]:
        """The newest amend of the phase's assignment that no attempt has started under yet."""
        runs = self.runs[k]
        pend = [d for d in self.amends_of(self.phase_aid[k]) if runs and not any(
            rv.started is not None and num(d.get("at")) is not None and rv.started >= num(d.get("at")) for rv in runs)]
        return pend[-1] if pend else None

    def attempt(self, rv: RunView) -> Tuple[str, str]:
        """(state, why) of an attempt: superseded when more committed amends list its assignment than its start state's
        instruction_rev, else blocked when its report holds an EXECUTOR BLOCKED line, else its verdict, else its run
        state."""
        sup = self.superseder(rv)
        if sup is not None:
            return "superseded", ("Decision %s amended assignment %s after this run started at instruction revision %d "
                                  "(now %d); its result earns no credit." % (sup["id"], self.aid_of(rv),
                                  self.start(rv)["instruction_rev"], len(self.amends_of(self.aid_of(rv)))))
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


def _no_pass_yet(waits: List[str]) -> str:
    return "Waits for phase%s %s: no PASS yet." % ("s" if len(waits) > 1 else "", ", ".join(waits))


def _executor(rv: RunView) -> str:
    return _fact_value(rv.facts, "executor").split(" (", 1)[0] or "executor unknown"


class FlowMap:
    """The columns, nodes and edges of a task's flow while they are drawn left to right. `exit` is the node that the
    next stage follows."""

    def __init__(self, ev: TaskEvidence):
        self.ev = ev
        self.stages = flow_stages(ev.t.phases)
        self.cols: List[Tuple[str, str, str]] = []
        self.nodes: List[FlowNode] = []
        self.edges: List[List[str]] = []
        self.asks: List[Tuple[FlowNode, Optional[dict]]] = []     # each ask and the amend that answered it
        self.prs: List[FlowNode] = []
        self.exit = "verify"

    def add(self, n: FlowNode) -> FlowNode:
        self.nodes.append(n)
        return n

    def edge(self, a: str, b: str, kind: str = "flow", label: str = "") -> None:
        self.edges.append([a, b, kind, label])

    def plan(self) -> None:
        """The plan's column: the plan text, its approved revision, and a note when it holds no phase."""
        t, on_record = self.ev.t, self.ev.t.mandate_source
        self.cols.append(("plan", "Plan", ""))
        self.add(FlowNode("plan", "plan", "concord", 0, 0, "Plan", "done" if on_record else "unknown",
                          "The plan text is on record." if on_record else "No plan text is on record at the cutoff.",
                          facts=list(t.facts), sub=os.path.basename(t.plan or on_record) or "no plan text on record",
                          chip="GOVERNED" if self.ev.views is not None else "ON RECORD" if on_record else "",
                          meta=_count(len(self.ev.by_key), "phase")))
        rev = next((f for f in t.facts if f.name == "revision"), None)
        self.add(FlowNode("verify", "verify", "reviewers", 0, 0, "Plan approved", "pass" if rev else "unknown",
                          rev.value if rev else "No approved plan revision with its plan read is placed at or before "
                          "the cutoff; Concord 3.3.0 records no verifier rejection.", facts=[rev] if rev else [],
                          sub="plan verifier", chip="APPROVED" if rev else ""))
        self.edge("plan", "verify")
        if not t.phases:
            self.add(FlowNode("note", "note", "executors", 0, 0, "No phases", "unknown",
                              "No phase is on record: the plan text is missing or holds no phase heading.",
                              sub="no phase heading on record"))

    def stage(self, number: int, stage: List[str]) -> None:
        """One stage: a row of attempts per phase, between a fork and a join when its phases run side by side."""
        ev, parallel, entry = self.ev, len(stage) > 1, self.exit
        if parallel:
            self.cols.append(("fork", "Fork", ""))
            entry = self.add(FlowNode("fork-%d" % number, "fork", "concord", len(self.cols) - 1, 0,
                                      "Fork · %d" % len(stage), "done" if any(ev.runs[k] for k in stage) else "future",
                                      "Phases %s run side by side." % ", ".join(stage))).nid
            self.edge(self.exit, entry)
        first = len(self.cols)
        self.cols += self.attempt_columns(stage)
        lasts = []
        for row, k in enumerate(stage):
            cards = self.phase_cards(k, first, row)
            self.edge(entry, cards[0])
            lasts.append(cards[-1])
        self.exit = self.join(number, stage, lasts) if parallel else lasts[0]

    def attempt_columns(self, stage: List[str]) -> List[Tuple[str, str, str]]:
        """As many attempt columns as the stage's longest row of drawn attempts plus a pending card."""
        ev = self.ev
        width = max([len(ev.runs[k][-ATTEMPT_CAP:]) + (1 if not ev.runs[k] or ev.next_amend(k) else 0) for k in stage]
                    + [1])
        if len(stage) > 1:
            label, subs = "Phases " + ", ".join(stage), ["in parallel"] + ["retries"] * (width - 1)
        else:
            afters = [a for a in dict.fromkeys(ev.by_key[stage[0]].after) if a in ev.by_key and a not in stage]
            after = ("after the plan" if not afters else "after phase " + afters[0] if len(afters) == 1
                     else "after phases %s and %s" % (", ".join(afters[:-1]), afters[-1]))
            tries = [ev.try_no(rv) for rv in ev.runs[stage[0]][-ATTEMPT_CAP:][1:]]
            label, subs = "Phase " + stage[0], [after] + ["try %d" % no if no else "no try" for no in tries]
            subs += ["next try"] * (width - len(subs))
        return [("attempt", label if j == 0 else "", subs[j]) for j in range(width)]

    def phase_cards(self, k: str, first: int, row: int) -> List[str]:
        """The phase's row: its newest attempts with their asks and reviews, then a card for the attempt to come.
        Returns the ids of the row's cards."""
        drawn, cards = self.ev.runs[k][-ATTEMPT_CAP:], []
        for j, rv in enumerate(drawn):
            n = self.attempt_card(k, rv, first + j, row, len(self.ev.runs[k]) - len(drawn) if j == 0 else 0)
            if cards:
                self.edge(cards[-1], n.nid, "retry")
            cards.append(n.nid)
            self.ask_card(n)
            self.review_card(n)
        pending = self.pending_card(k, first + len(drawn), row)
        if pending is not None:
            if cards:
                self.edge(cards[-1], pending.nid, "future")
            cards.append(pending.nid)
        return cards

    def attempt_card(self, k: str, rv: RunView, col: int, row: int, earlier: int) -> FlowNode:
        ev = self.ev
        state, why = ev.attempt(rv)
        no, sup, aid = ev.try_no(rv), ev.superseder(rv), ev.aid_of(rv)
        return self.add(FlowNode("run-" + anchor_id("", rv.run_id), "attempt", "executors", col, row,
                                 _phase_name(ev.by_key[k]), state, why, phase=k, run=rv, loop=loop_of(rv),
                                 assignment=aid, earlier=earlier, facts=list(rv.facts), no=no,
                                 sub=" · ".join(x for x in (("try %d" % no, _executor(rv)) if no > 1
                                                            else (_executor(rv), aid)) if x),
                                 meta=_fact_value(rv.facts, "executor_cost"),
                                 badge="by " + str(sup["id"]) if state == "superseded" and sup is not None else ""))

    def ask_card(self, n: FlowNode) -> None:
        """The question the attempt stopped with, open until a later counted run of its phase or an answering amend."""
        ev, rv, k = self.ev, n.run, n.phase
        q = blocked_question(rv.report_excerpt)
        if q is None:
            return
        later = next((r for r in ev.runs[k][ev.runs[k].index(rv) + 1:] if r.phase_run is True), None)
        sup = ev.superseder(rv) if later is None else None
        state, why = (("done", "Retried by %s." % later.run_id) if later is not None else
                      ("done", "Answered by %s: %s" % (sup["id"], first_line(str(sup.get("text") or ""))))
                      if sup is not None else ("needs", "The executor asks: " + q))
        report = ev.folders[rv.run_id].files.get("report.md", "") if rv.run_id in ev.folders else ""
        ask = self.add(FlowNode("ask-" + anchor_id("", rv.run_id), "ask", "you", n.col, 2 * n.row, "Phase %s asks" % k,
                                state, why, phase=k, run=rv, ask=q, assignment=n.assignment,
                                answerable=ev.views is not None and state == "needs"
                                and n.assignment in [v.aid for v in ev.views],
                                facts=[Fact("question", "Question", q, report, "EXECUTOR BLOCKED")] if report else [],
                                sub="“%s”" % q, chip="ANSWERED" if state == "done" else ""))
        self.edge(n.nid, ask.nid, "ask")
        self.asks.append((ask, sup))

    def review_card(self, n: FlowNode) -> None:
        """The attempt's review coverage as recorded at the cutoff, else its last placed review."""
        proj, rv, f = self.ev.proj, n.run, self.ev.folders.get(n.run.run_id)
        own = f is not None and isinstance(f.meta, dict) and f.meta.get("run_id") in (None, rv.run_id)
        meta = f.meta if own else {}
        record = meta.get("review_gaps") if isinstance(meta.get("review_gaps"), dict) else None
        recorded = record is not None and placed_at(_epoch(record.get("at")), proj.cutoff, proj.horizon) is True
        reviews = meta.get("reviews") if isinstance(meta.get("reviews"), list) else []
        placed = [e for e in reviews if isinstance(e, dict) and isinstance(e.get("verdict"), str)
                  and placed_at(_epoch(e.get("at")), proj.cutoff, proj.horizon) is True]
        source = f.files.get("meta.json") if f is not None else None
        if recorded and (placed or rv.verdict == "PASS"):
            gaps = record.get("gaps") if isinstance(record.get("gaps"), list) else []
            current = review_gaps_current(meta, record, proj.cutoff, proj.horizon)
            state = ("fail" if gaps else "pass") if current else "unknown"
            why = ("Review coverage: every file is reviewed at the needed tier." if state == "pass"
                   else "; ".join(str(g) for g in gaps) if state == "fail"
                   else "unknown at the cutoff: the stored review coverage is behind the run's reviews")
            sub, chip = "review coverage", {"pass": "COVERED", "fail": "GAPS"}.get(state, "")
        elif placed and source is not None:
            last = placed[-1]["verdict"]
            state = {"CLEAN": "pass", "FIX": "fail", "BLOCK": "fail"}.get(last, "unknown")
            why = "Review verdict %s." % last
            sub, chip = str(placed[-1].get("reviewer") or placed[-1].get("model") or "reviewer unknown"), last.upper()
        else:
            return
        facts = [Fact("review", "Review", "%s by %s" % (e["verdict"], e.get("reviewer") or e.get("model")
                                                        or "unknown reviewer"), source, "reviews")
                 for e in placed] if source is not None else []
        r = self.add(FlowNode("review-" + anchor_id("", rv.run_id), "review", "reviewers", n.col, n.row, "Review",
                              state, why, phase=n.phase, run=rv, facts=facts, sub=sub, chip=chip))
        self.edge(n.nid, r.nid)

    def pending_card(self, k: str, col: int, row: int) -> Optional[FlowNode]:
        """The attempt to come: the first one of a phase with no run, or the one an amend asks for."""
        ev, ph, aid = self.ev, self.ev.by_key[k], self.ev.phase_aid[k]
        pend = ev.next_amend(k)
        if not ev.runs[k]:
            waits = [a for a in ph.after if a in ev.by_key and a != k and not ev.done(a)]
            why = (_no_pass_yet(waits) if waits
                   else "Ready: every phase it waits for passed (or it waits for none); no run is on record yet.")
            return self.add(FlowNode("future-" + anchor_id("", k), "future", "executors", col, row, _phase_name(ph),
                                     "future", why + ev.holds_note(k), phase=k, assignment=aid,
                                     sub=" · ".join(x for x in (ph.planned.get("Executor", ""), aid) if x)
                                     or "not started"))
        if pend is None:
            return None
        revision = len(ev.amends_of(aid))
        return self.add(FlowNode("next-" + anchor_id("", k), "next", "executors", col, row, _phase_name(ph), "future",
                                 "Decision %s amended assignment %s (now revision %d); no attempt has started since."
                                 % (pend["id"], aid, revision) + ev.holds_note(k), phase=k, assignment=aid,
                                 sub="next try · " + aid, chip="REV %d" % revision))

    def join(self, number: int, stage: List[str], lasts: List[str]) -> str:
        self.cols.append(("join", "Join", ""))
        waiting = [k for k in stage if not self.ev.done(k)]
        n = self.add(FlowNode("join-%d" % number, "join", "concord", len(self.cols) - 1, 0,
                              "Join · %d/%d" % (len(stage) - len(waiting), len(stage)), "future" if waiting else "pass",
                              _no_pass_yet(waiting) if waiting else "Every phase of the stage passed."))
        for card in lasts:
            self.edge(card, n.nid)
        return n.nid

    def other_runs(self) -> None:
        """The newest runs of a phase the plan does not hold."""
        ev = self.ev
        other = [rv for rv in ev.t.runs if rv.kind == "phase" and rv.phase not in ev.by_key][-ATTEMPT_CAP:]
        if other:
            self.cols.append(("other", "Other runs", "phase not in the plan"))
        for i, rv in enumerate(other):
            state, why = ev.attempt(rv)
            self.add(FlowNode("run-" + anchor_id("", rv.run_id), "attempt", "executors", len(self.cols) - 1, i,
                              rv.run_id, state, why, run=rv, loop=loop_of(rv), facts=list(rv.facts),
                              sub=_executor(rv), meta=_fact_value(rv.facts, "executor_cost")))

    def pr_column(self) -> None:
        """The PR gate records that name a run of this task."""
        proj, mine = self.ev.proj, {rv.run_id for rv in self.ev.t.runs}
        self.cols.append(("pr", "PR", ""))
        col = len(self.cols) - 1
        for rv in proj.pr_reviews:
            f = next((x for x in proj.records.pr_folders if x.run_id == rv.run_id), None)
            named = f.meta.get("runs") if f is not None and isinstance(f.meta, dict) else None
            if rv.slug != "unknown" and isinstance(named, list) and any(
                    isinstance(r, str) and r in mine for r in named):
                state = ("pass" if rv.slug == "current" and rv.verdict == "REVIEWED"
                         else "fail" if rv.slug == "current" and rv.verdict == "FINDINGS OPEN"
                         else {"PASS": "pass", "FAIL": "fail"}.get(rv.verdict, "awaiting"))
                self.prs.append(self.add(FlowNode(
                    "pr-" + anchor_id("", rv.run_id), "pr", "reviewers", col, len(self.prs), "PR gate", state,
                    rv.label + ".", facts=[Fact("pr_gate", "PR gate", "%s: %s" % (rv.run_id, rv.label),
                                                _folder_source(proj, rv.run_id), "runs")], sub=rv.label)))
        if not self.prs:
            self.prs.append(self.add(FlowNode("pr-none", "pr", "reviewers", col, 0, "PR gate", "future",
                                              "No PR gate record placed at the cutoff names a run of this task.",
                                              sub="must print REVIEWED")))

    def close_column(self) -> None:
        """The test report and the merge, and the edges that lead to them."""
        t, col = self.ev.t, len(self.cols)
        self.cols.append(("close", "Close", ""))
        rep = next((f for f in t.facts if f.name == "test_report"), None)
        state = ("done" if rep is not None and not rep.value.startswith("unknown") else
                 "unknown" if t.state == "closed" else "future")
        self.add(FlowNode("report", "report", "concord", col, 0, "Test report", state,
                          {"done": "The test report is on record.",
                           "unknown": "The ticket is closed, but no test report is placed at the cutoff.",
                           "future": "Written when the ticket closes."}[state], facts=[rep] if rep else [],
                          sub=rep.value if state == "done" else "when the ticket closes",
                          chip="ON FILE" if state == "done" else ""))
        self.add(FlowNode("merge", "merge", "you", col, 0, "Merge", "outside",
                          "Concord keeps no record of a merge: you merge the PR once --pr-status prints REVIEWED.",
                          sub="yours alone", chip="YOURS"))
        for n in self.prs:
            self.edge(self.exit, n.nid)
            self.edge(n.nid, "merge", "future", "REVIEWED")
        self.edge(self.exit, "report")

    def decision_groups(self) -> Dict[Tuple[str, int], List[dict]]:
        """{(phase, column): its decisions}: a decision stands above the first attempt that started after it, else above
        the pending card, else above the phase's last card."""
        groups: Dict[Tuple[str, int], List[dict]] = {}
        for d in self.ev.decs:
            k = self.ev.aid_phase.get(d.get("assignment")) if isinstance(d.get("assignment"), str) else None
            cards = [n for n in self.nodes if n.phase == k and n.lane == "executors"]
            if not cards:
                continue
            at = num(d.get("at"))
            later = [n for n in cards if n.kind == "attempt" and at is not None and n.run.started is not None
                     and n.run.started >= at]
            pending = [n for n in cards if n.kind in ("next", "future")]
            groups.setdefault((k, (later or pending or cards[-1:])[0].col), []).append(d)
        return groups

    def decision_label(self, d: dict) -> str:
        """rev N for a committed amend (its place among the assignment's amends), hold, release or refused."""
        placed = type(d.get("seq")) is int
        if d.get("kind") == "amend" and placed and d in self.ev.amends_of(d["assignment"]):
            return "rev %d" % (1 + [x["id"] for x in self.ev.amends_of(d["assignment"])].index(d["id"]))
        return d["kind"] if d.get("kind") in ("hold", "release") and placed else "refused"

    def decision_cards(self) -> None:
        row_of = {k: i for stage in self.stages for i, k in enumerate(stage)}
        src = os.path.join(self.ev.proj.records.root, "governance", "decisions.jsonl")
        for (k, col), ds in self.decision_groups().items():
            labels, texts = [self.decision_label(d) for d in ds], [first_line(str(d.get("text") or "")) for d in ds]
            refused = all(x == "refused" for x in labels)
            dn = self.add(FlowNode(
                "decision-" + ds[0]["id"], "decision", "you", col, 2 * row_of[k] + 1,
                "Decision " + ", ".join(str(d["id"]) for d in ds), "refused" if refused else "decision",
                " ".join("%s (%s): %s" % (d["id"], x, text) for d, x, text in zip(ds, labels, texts)),
                phase=k, decisions=ds, sub=texts[-1],
                chip=labels[0].upper() if len(labels) == 1 else "%d %s" % (len(labels),
                                                                           "REFUSED" if refused else "DECISIONS"),
                facts=[Fact("decision", "Decision", "%s (%s): %s" % (d["id"], x, d.get("text") or ""), src,
                            "id " + d["id"]) for d, x in zip(ds, labels)]))
            card = next((n for n in self.nodes if n.lane == "executors" and n.col == col and n.row == row_of[k]), None)
            if card is not None:
                self.edge(dn.nid, card.nid, "decision", ", ".join(labels))

    def finish_edges(self) -> None:
        """Each answered ask leads to its decision; an edge to or from a node that has not started is a future one."""
        for a, sup in self.asks:
            if a.state == "done" and sup is not None:
                dn = next((n for n in self.nodes if n.kind == "decision" and sup in n.decisions), None)
                if dn is not None:
                    self.edge(a.nid, dn.nid, "answer")
        state = {n.nid: n.state for n in self.nodes}
        for e in self.edges:
            if e[2] not in ("retry", "ask", "answer", "decision") and "future" in (state[e[0]], state[e[1]]):
                e[2] = "future"

    def stage_state(self, keys: List[str]) -> str:
        mine = [n for n in self.nodes if n.phase in keys]
        return ("needs" if any(n.kind == "ask" and n.state == "needs" for n in mine) else
                "pass" if all(self.ev.done(k) for k in keys) else
                "running" if any(n.kind == "attempt" and n.state in ("running", "open") for n in mine) else
                "fail" if any(self.ev.by_key[k].state == "FAIL" for k in keys) else "future")

    def rail(self) -> List[Tuple[str, str, str, List[str]]]:
        state = {n.nid: n.state for n in self.nodes}
        steps = [("plan", state["plan"], "Plan", []), ("verified", state["verify"], "Verified", [])]
        for number, stage in enumerate(self.stages, 1):
            label = "Phases " + ", ".join(stage) if len(stage) > 1 else "Phase " + stage[0]
            steps.append(("stage-%d" % number, self.stage_state(stage), label,
                          [self.stage_state([k]) for k in stage] if len(stage) > 1 else []))
        return steps + [("pr", self.prs[-1].state, "PR", []), ("report", state["report"], "Report", [])]

    def lenses(self) -> List[Tuple[str, str]]:
        """At most one question each about a running retry, a waiting join and a waiting phase."""
        retried = {e[1] for e in self.edges if e[2] == "retry"}
        ordered = sorted(self.nodes, key=lambda n: (n.col, LANES.index(n.lane), n.row))
        return ([(n.nid, "Why is phase %s running again?" % n.phase) for n in ordered
                 if n.kind == "attempt" and n.state in ("running", "open") and n.nid in retried][:1]
                + [(n.nid, "What is the join of stage %s waiting for?" % n.nid.split("-", 1)[1]) for n in ordered
                   if n.kind == "join" and n.state == "future"][:1]
                + [(n.nid, "What is phase %s waiting for?" % n.phase) for n in ordered if n.kind == "future"][:1])


def flow_model(proj: Projection, t: TaskView, decisions: Optional[List[dict]] = None,
               views: Optional[List["AssignmentView"]] = None) -> Flow:
    """The task's flow: columns left to right (plan; per stage a fork column when it holds more than one phase, its
    attempt columns, a join column; other runs; PR; close), the nodes in four lanes and the edges between them. Pure:
    the static export passes the decision records placed at its cutoff and no views, a live page the task's records and
    its assignment views. A phase is done when rules.phase_states gives it PASS (PhaseView.state)."""
    ev = TaskEvidence(proj, t, decisions, views)
    m = FlowMap(ev)
    m.plan()
    for number, stage in enumerate(m.stages, 1):
        m.stage(number, stage)
    m.other_runs()
    m.pr_column()
    m.close_column()
    m.decision_cards()
    m.finish_edges()
    needs = sum(1 for n in m.nodes if n.kind == "ask" and n.state == "needs")
    running = sum(1 for n in m.nodes if n.kind == "attempt" and n.state == "running")
    passed = sum(1 for k in ev.by_key if ev.done(k))
    chips = [("progress", "%d of %d phases passed" % (passed, len(ev.by_key)))]
    chips += [("running", "%d running" % running)] if running else []
    chips += [("needs", _count(needs, "question") + " for you")] if needs else []
    chips += [("decisions", _count(len(ev.decs), "decision"))] if ev.decs else []
    return Flow(m.cols, m.nodes, m.edges, chips, needs, passed, len(ev.by_key), m.rail(), m.lenses())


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
    "doc": (("path", {"d": "M4 1.5h5.5L13 5v9.5H4z"}), ("path", {"d": "M9.5 1.5V5H13"}),
            ("path", {"d": "M6 8.5h5M6 11h5"})),
    "shield": (("path", {"d": "M8 1.5l5.5 2v4.3c0 3.2-2.3 5.6-5.5 6.7-3.2-1.1-5.5-3.5-5.5-6.7V3.5z"}),
               ("path", {"d": "M5.5 8l1.8 1.8 3.5-3.5"})),
    "cpu": (("rect", {"x": 4, "y": 4, "width": 8, "height": 8, "rx": 1.5}),
            ("path", {"d": "M6.5 1.5V4M9.5 1.5V4M6.5 12v2.5M9.5 12v2.5M1.5 6.5H4M1.5 9.5H4M12 6.5h2.5M12 9.5h2.5"})),
    "fork": (("circle", {"cx": 4.5, "cy": 3, "r": 1.6}), ("circle", {"cx": 4.5, "cy": 13, "r": 1.6}),
             ("circle", {"cx": 11.5, "cy": 5, "r": 1.6}), ("path", {"d": "M4.5 4.6v6.8M11.5 6.6c0 3-3 3.6-7 4.6"})),
    "join": (("path", {"d": "M2 3c5 0 6 5 11 5M2 13c5 0 6-5 11-5"}), ("path", {"d": "M10.5 5.6L13.5 8l-3 2.4"})),
    "ask": (("path", {"d": "M2.5 3h11v8H8l-3 2.5V11H2.5z"}),
            ("path", {"d": "M6.4 5.6a1.6 1.6 0 1 1 2.1 1.5c-.5.2-.6.5-.6 1"}), ("path", {"d": "M7.9 9.4v.1"})),
    "eye": (("path", {"d": "M1.5 8S4 3.5 8 3.5 14.5 8 14.5 8 12 12.5 8 12.5 1.5 8 1.5 8z"}),
            ("circle", {"cx": 8, "cy": 8, "r": 2})),
    "flag": (("path", {"d": "M3.5 14.5V2"}), ("path", {"d": "M3.5 2.5h8l-1.8 3 1.8 3h-8"})),
    "merge": (("circle", {"cx": 4.5, "cy": 3.5, "r": 1.7}), ("circle", {"cx": 4.5, "cy": 12.5, "r": 1.7}),
              ("circle", {"cx": 11.5, "cy": 8.5, "r": 1.7}), ("path", {"d": "M4.5 5.2v5.6M4.5 5.5c0 2.5 2.5 3 5.3 3"})),
    "pen": (("path", {"d": "M10.8 2.2l3 3L6 13H3v-3z"}), ("path", {"d": "M9.3 3.7l3 3"})),
}
KIND_ICON = {"plan": "doc", "report": "doc", "note": "doc", "verify": "shield", "attempt": "cpu", "future": "cpu",
             "next": "cpu", "fork": "fork", "join": "join", "ask": "ask", "review": "eye", "pr": "flag",
             "merge": "merge", "decision": "pen"}


def _elbow(sx: float, sy: float, gx: float, ex: float, ey: float, r: float = 8) -> str:
    """An orthogonal path with rounded corners: from (sx, sy) along y to x=gx, along x to y=ey, then to x=ex."""
    if abs(ey - sy) < 1:
        return "M%s %s H%s" % (_px(sx), _px(sy), _px(ex))
    h1, h2, v = (1 if gx >= sx else -1), (1 if ex >= gx else -1), (1 if ey > sy else -1)
    r = min(r, abs(gx - sx), abs(ex - gx), abs(ey - sy) / 2)
    return "M%s %s H%s Q%s %s %s %s V%s Q%s %s %s %s H%s" % tuple(_px(p) for p in (
        sx, sy, gx - h1 * r, gx, sy, gx, sy + v * r, ey - v * r, gx, ey, gx + h2 * r, ey, ex))


class MapGrid:
    """Where the map's columns, lanes and nodes lie, and which columns hold a running, open or needed node."""

    def __init__(self, flow: Flow):
        self.colx: List[Tuple[int, int]] = []               # each column's left edge and width
        x = COL_X0
        for kind, _, _ in flow.columns:
            self.colx.append((x, COL_PILL if kind in PILLS else COL_CARD))
            x += self.colx[-1][1]
        # rows top to bottom; in the You lane the first phase's question sits lowest, next to the run that asks it
        used = {lane: sorted({n.row for n in flow.nodes if n.lane == lane}, reverse=lane == "you") or [0]
                for lane in LANES}
        slot = {lane: TALL_H if any(n.kind in TALLS for n in flow.nodes if n.lane == lane) else CARD_H
                for lane in LANES}
        pitch = {lane: slot[lane] + (12 if slot[lane] == TALL_H else 10) for lane in LANES}
        self.lanes: Dict[str, Tuple[int, int]] = {}         # each lane's top and height
        y = HEAD_H
        for lane in LANES:
            self.lanes[lane] = y, 24 + len(used[lane]) * pitch[lane] - (pitch[lane] - slot[lane])
            y += self.lanes[lane][1]
        self.width, self.height = x + 10, y + 4
        self.box: Dict[str, Tuple[int, int, int, int]] = {}     # each node's left edge, top, width and height
        for n in flow.nodes:
            left, w = self.colx[n.col]
            bw, bh = (PILL_W, PILL_H) if n.kind in PILLS else (CARD_W, TALL_H if n.kind in TALLS else CARD_H)
            row_top = self.lanes[n.lane][0] + 12 + used[n.lane].index(n.row) * pitch[n.lane]
            self.box[n.nid] = (left + (w - bw) // 2, row_top + (slot[n.lane] - bh) // 2, bw, bh)
        self.col_of = {n.nid: n.col for n in flow.nodes}
        self.now = {n.col for n in flow.nodes if n.state in ("running", "open", "needs")}


def _map_ground(g: MapGrid) -> List[Raw]:
    """What lies under the edges and the nodes: arrowheads, dots, the four numbered lanes, the columns marked now."""
    markers = [h("marker", {"id": "ah-" + k, "viewBox": "0 0 10 10", "refX": 8, "refY": 5, "markerWidth": 6.5,
                            "markerHeight": 6.5, "orient": "auto-start-reverse"},
                 h("path", {"class": "ah ah-" + k, "d": "M0 1L9 5 0 9z"}))
               for k in ("flow", "retry", "decision", "ask", "future")]
    parts = [h("defs", None, h("pattern", {"id": "dots", "width": 16, "height": 16, "patternUnits": "userSpaceOnUse"},
                               h("circle", {"class": "gd", "cx": 1.5, "cy": 1.5, "r": 1})), *markers),
             h("rect", {"class": "bg", "x": 0, "y": 0, "width": g.width, "height": g.height, "fill": "url(#dots)"})]
    for i, lane in enumerate(LANES):
        top, height = g.lanes[lane]
        mid = top + height / 2
        parts += [h("rect", {"class": "lane alt" if i % 2 else "lane", "data-lane": lane, "x": 0, "y": top,
                             "width": g.width, "height": height}),
                  h("text", {"class": "ln", "x": 14, "y": _px(mid - 10)}, "%02d" % (i + 1)),
                  h("text", {"class": "lt", "x": 14, "y": _px(mid + 4)}, LANE_TITLE[lane].upper()),
                  h("text", {"class": "lc", "x": 14, "y": _px(mid + 17)}, LANE_CAPTION[lane])]
    parts += [h("rect", {"class": "nowcol", "x": g.colx[c][0] + 4, "y": 5, "width": g.colx[c][1] - 8,
                         "height": g.height - 9, "rx": 10}) for c in sorted(g.now)]
    return parts + [h("line", {"class": "lsep", "x1": 100, "y1": HEAD_H, "x2": 100, "y2": g.height - 4})]


def _map_heads(flow: Flow, g: MapGrid) -> List[Raw]:
    """The column heads: a stage's label spans its attempt columns, and each column adds its own words and "now"."""
    parts: List[Raw] = []
    i = 0
    while i < len(flow.columns):
        j = i + 1
        while j < len(flow.columns) and flow.columns[j][0] == "attempt" and not flow.columns[j][1]:
            j += 1
        left, right = g.colx[i][0], g.colx[j - 1][0] + g.colx[j - 1][1]
        parts.append(h("text", {"class": "ch", "data-col": i, "data-col-kind": flow.columns[i][0],
                                "x": _px((left + right) / 2), "y": 19, "text-anchor": "middle"},
                       _short(flow.columns[i][1].upper(), max(4, int((right - left - 8) / 7.2)))))
        for c in range(i, j):
            x, width = g.colx[c]
            sub = " · ".join(s for s in (flow.columns[c][2], "now" if c in g.now else "") if s)
            if sub:
                parts.append(h("text", {"class": "cs now" if c in g.now else "cs", "x": _px(x + width / 2), "y": 33,
                                        "text-anchor": "middle"}, _short(sub, int((width - 6) / 5.6))))
        i = j
    return parts


def _edge_path(g: MapGrid, a: str, b: str) -> Tuple[str, float, float, str]:
    """The path of the edge from a to b, and the x, the y and the anchor of its label."""
    (ax, ay, aw, ah), (bx, by, bw, bh) = g.box[a], g.box[b]
    if g.col_of[a] != g.col_of[b]:
        fwd = g.col_of[a] < g.col_of[b]
        sx, sy, ex, ey = (ax + aw if fwd else ax), ay + ah / 2, (bx - 3 if fwd else bx + bw + 3), by + bh / 2
        gx = sx + min(9, (bx - sx) / 2) if fwd else sx - min(9, (sx - bx - bw) / 2)
        lx, ly, anchor = ((sx + ex) / 2, sy - 6, "middle") if abs(sy - ey) < 1 else (gx - 4, (sy + ey) / 2, "end")
        return _elbow(sx, sy, gx, ex, ey), lx, ly, anchor
    down = by > ay
    lo, hi = (ay + ah, by) if down else (by + bh, ay)
    if any(g.col_of[o] == g.col_of[a] and o not in (a, b) and top < hi and top + height > lo
           for o, (_, top, _, height) in g.box.items()):
        # nodes between them: out of the right side, along the gutter, into the target's right side
        gx = ax + aw + 9
        return (_elbow(ax + aw, ay + ah / 2, gx, bx + bw + 3, by + bh / 2, 6), gx - 4,
                (ay + ah / 2 + by + bh / 2) / 2, "end")
    cx = ax + aw / 2
    sy, ey = (ay + ah, by - 3) if down else (ay, by + bh + 3)
    return "M%s %s V%s" % (_px(cx), _px(sy), _px(ey)), cx + 7, (sy + ey) / 2, "start"


def _map_edge(g: MapGrid, edge: List[str], into_running: bool, dim: bool) -> Raw:
    a, b, kind, label = edge
    d, lx, ly, anchor = _edge_path(g, a, b)
    return h("g", {"class": "edge %s%s%s" % (kind, " into-running" if into_running else "", " dim" if dim else ""),
                   "data-from": a, "data-to": b, "data-kind": kind},
             h("path", {"class": "line", "d": d,
                        "marker-end": "url(#ah-%s)" % ("decision" if kind == "answer" else kind)}),
             h("text", {"class": "el", "x": _px(lx), "y": _px(ly), "text-anchor": anchor}, label) if label else None)


def _loop_line(n: FlowNode, x0: int, y0: int, chip_x: float) -> List[Optional[Raw]]:
    """A card's second line, its loop dots and the small print that fits between them and the chip."""
    body = [h("text", {"class": "s", "x": x0 + 9, "y": y0 + 34}, _short(n.sub, 24)) if n.sub else None]
    dots = list(n.loop) if n.loop else ["none"] * 3 if n.kind in ("future", "next") else []
    for k, v in enumerate(dots):
        cx = x0 + 13 + 11 * k
        if k:
            body.append(h("line", {"class": "dl", "x1": _px(cx - 7.4), "y1": y0 + 47, "x2": _px(cx - 3.6),
                                   "y2": y0 + 47}))
        body.append(h("circle", {"class": "dot d-" + v, "cx": cx, "cy": y0 + 47, "r": 3.3}))
    mx = x0 + (42 if dots else 9)
    room = int((chip_x - mx - 4) / 5.5)
    if n.meta and room > 2:
        body.append(h("text", {"class": "m", "x": mx, "y": y0 + 50}, _short(n.meta, room)))
    return body


def _progress_bar(n: FlowNode, x0: int, y0: int) -> List[Raw]:
    """Live, a running attempt's elapsed time against its estimate."""
    ctx = live_ctx()
    el = (next((f.elapsed for f in n.run.facts if f.elapsed is not None), None)
          if ctx is not None and n.run is not None and n.state == "running" else None)
    if el is None or not el[1]:
        return []
    full = CARD_W - 16
    return [h("rect", {"class": "pbg", "x": x0 + 8, "y": _px(y0 + 56.5), "width": full, "height": 2, "rx": 1}),
            h("rect", {"class": "pfg", "x": x0 + 8, "y": _px(y0 + 56.5), "height": 2, "rx": 1,
                       "width": int(full * min(1.0, max(0.0, ctx.now - el[0]) / (el[1] * 60))),
                       "data-elapsed-since": format(el[0], ".3f"), "data-estimate-min": format(el[1], "g"),
                       "data-full": full})]


def _badge(text: str, left: Optional[int], right: int, y0: int) -> List[Raw]:
    """A small label on a card's upper edge: from `left`, else ending at `right`."""
    width = 10 + 4.95 * len(text)
    x = right - width if left is None else left
    return [h("rect", {"class": "badge", "x": _px(x), "y": y0 - 8, "width": _px(width), "height": 15, "rx": 7.5}),
            h("text", {"class": "bt", "x": _px(x + width / 2), "y": _px(y0 + 2.6), "text-anchor": "middle"}, text)]


def _card_face(n: FlowNode, box: Tuple[int, int, int, int], icon: List[Raw]) -> List[Optional[Raw]]:
    """A card: icon and title, then the question or the decision (a tall card) or the loop line, then the status chip,
    the progress bar and the badges."""
    x0, y0, bw, bh = box
    chip = _short(n.chip or CHIP[n.state], 18)      # 18 characters end clear of the loop dots
    cw = 12 + 4.95 * len(chip)
    cx0, cy0 = x0 + bw - 8 - cw, y0 + bh - 20
    return [h("rect", {"class": "ibox", "x": x0 + 7, "y": y0 + 6, "width": 18, "height": 18, "rx": 5}),
            h("g", {"class": "ico", "transform": "translate(%s %s) scale(.875)" % (x0 + 9, y0 + 8)}, *icon),
            h("text", {"class": "t", "x": x0 + 31, "y": y0 + 19}, _short(n.title, 18)),
            *([h("text", {"class": "s q", "x": x0 + 9, "y": _px(y0 + 34 + 12.5 * k)}, line)
               for k, line in enumerate(_lines(n.sub, 24, 2))] if n.kind in TALLS else _loop_line(n, x0, y0, cx0)),
            h("rect", {"class": "chip", "x": _px(cx0), "y": cy0, "width": _px(cw), "height": 14, "rx": 7}),
            h("text", {"class": "ct", "x": _px(cx0 + cw / 2), "y": _px(cy0 + 10.2), "text-anchor": "middle"}, chip),
            *_progress_bar(n, x0, y0),
            *(_badge(n.badge, None, x0 + bw - 6, y0) if n.badge else []),
            *(_badge("+%d earlier" % n.earlier, x0 + 8, x0 + bw - 6, y0) if n.earlier else [])]


def _map_node(n: FlowNode, box: Tuple[int, int, int, int], mark: str) -> Raw:
    """The node as a link to its drawer, with its data in attributes."""
    x0, y0, bw, bh = box
    shape = "pill" if n.kind in PILLS else "tall" if n.kind in TALLS else "card"
    name = "%s: %s" % (_label(n), STATE_LABEL[n.state])
    icon = [h(tag, attrs) for tag, attrs in ICONS[KIND_ICON.get(n.kind, "doc")]]
    halo = (h("rect", {"class": "halo", "x": x0 - 4, "y": y0 - 4, "width": bw + 8, "height": bh + 8,
                       "rx": 18 if shape == "pill" else 13}) if n.state in ("needs", "running") else None)
    face = ([h("g", {"class": "ico", "transform": "translate(%s %s) scale(.85)" % (x0 + 10, _px(y0 + 7.2))}, *icon),
             h("text", {"class": "t", "x": x0 + 29, "y": y0 + 18}, _short(n.title, 10))]
            if shape == "pill" else _card_face(n, box, icon))
    return h("a", {"class": "node %s %s %s%s" % (shape, n.kind, n.state, mark), "id": "n-" + n.nid,
                   "href": "#d-" + n.nid, "data-node": n.nid, "data-kind": n.kind, "data-lane": n.lane,
                   "data-col": n.col, "data-row": n.row, "data-state": n.state,
                   "data-run": n.run.run_id if n.run is not None else None, "data-phase": n.phase or None,
                   "data-loop": " ".join(n.loop) if n.loop else None, "data-ask": n.ask or None,
                   "data-earlier": n.earlier or None,
                   "data-decision": " ".join(d["id"] for d in n.decisions) or None, "aria-label": name},
             h("title", None, name), halo,
             h("rect", {"class": "box", "x": x0, "y": y0, "width": bw, "height": bh,
                        "rx": 14 if shape == "pill" else 10}), *face)


def flow_svg(flow: Flow, lens: Optional[str] = None, causes: Tuple[str, ...] = ()) -> Raw:
    """The map: four numbered lanes under a row of column heads, orthogonal edges with rounded corners and an arrowhead
    per kind, and the nodes: cards, tall cards for questions and decisions, pills for forks and joins. A lens page adds
    sel, cause or dim to each node and dim to each edge not between them."""
    g = MapGrid(flow)
    state = {n.nid: n.state for n in flow.nodes}
    keep = {lens, *causes} if lens else None
    parts = _map_ground(g) + _map_heads(flow, g)
    for edge in flow.edges:
        parts.append(_map_edge(g, edge, state[edge[1]] == "running", keep is not None and not set(edge[:2]) <= keep))
    for n in flow.nodes:
        mark = "" if keep is None else " sel" if n.nid == lens else " cause" if n.nid in causes else " dim"
        parts.append(_map_node(n, g.box[n.nid], mark))
    return h("svg", {"class": "flow", "data-columns": len(flow.columns), "viewBox": "0 0 %d %d" % (g.width, g.height),
                     "width": g.width, "height": g.height, "role": "group", "aria-label": "The task's flow"}, *parts)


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
                  h("dl", {"class": "scope"},
                    *[h("div", None, h("dt", None, k), h("dd", None, val)) for k, val in rows]) if rows else None)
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


def task_tabs(current: str) -> Raw:
    """The task's tabs: Flow (flow.html), Records (index.html) and, live for a task that takes decisions, Decide; the
    current tab carries class on and aria-current="page"."""
    ctx = live_ctx()
    tabs = [("flow.html", "Flow", "flow"), ("index.html", "Records", "records")]
    if ctx is not None and ctx.ticket is not None:
        tabs.append(("decide", "Decide", "decide"))
    return h("nav", {"class": "tabs", "aria-label": "Views"},
             *[h("a", {"href": href, "class": "on" if key == current else None,
                       "aria-current": "page" if key == current else None}, label) for href, label, key in tabs])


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
                    h("ol", None, *[h("li", {"class": "cause", "data-cause": c},
                                      h("a", {"href": "#d-" + c}, _label(by[c])),
                                      " (%s): %s" % (STATE_LABEL[by[c].state], by[c].why)) for c in causes])
                    if causes else h("p", None, "Nothing before it is waiting or failed."))
    head = h("header", {"class": "taskhead"}, task_crumbs(t),
             h("div", {"class": "titlerow"}, h("h1", None, t.title or t.task_id), live_badge(),
               h("ul", {"class": "chips"}, *[h("li", {"class": "chip", "data-chip": k}, v) for k, v in chips])),
             needs, h("div", {"class": "bar"}, task_tabs("flow"), lenses))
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
    drawers = h("section", {"class": "drawers"}, *[drawer_html(t, n) for n in flow.nodes])
    return page((t.title or t.task_id) + ": flow", 2, cutoff_banner(proj), join(head, callout, stage, legend, drawers),
                wide=True)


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


@dataclass
class TicketRef:
    """A task that takes decisions: the checkout and plan commit_decision needs, and the records root they resolve
    to (the root the server reads)."""
    task_id: str
    checkout: str
    plan: str
    root: Path                     # realpath of the records root; the backend's functions take it as a Path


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
