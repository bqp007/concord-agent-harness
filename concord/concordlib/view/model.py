"""The projection of the records into tasks, phases, sessions, runs and the owner's open items."""
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from .. import plan, rules
from .load import (DRIFT_KEYS, HEADING, STATE_TONE, TICKET_ID, _read_text, anchor_id, counted_at, cutoff_of, exists_at,
                   fmt_time, horizon_of, kind_of, num, place_run, placed_at, pr_evaluation_state, read_checkout_id,
                   read_decisions, Records, run_state, RunAtCutoff, RunFolder, sha16)
from .process import LiveState, SilentItem


SPLIT_HEAD = re.compile(r"^#{1,6}\s*Split\b.*$", re.I | re.M)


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


def _start_facts(add: Callable[..., None], f: RunAtCutoff, state: dict, phase: Optional[str]) -> None:
    start = ("state.json",)
    add("started", "Started", fmt_time(f.started) if f.started is not None else
        "unknown: the start state records no start time", start, "started")
    add("session", "Session", "unknown: Concord 3.3.0 records no session for a run", start, "session")
    add("parent", "Parent", "unknown: no parent run or session is recorded", start, "parent")
    add("phase", "Phase", phase or "unknown: the start state records no phase", start, "phase")
    name, model = state.get("name"), state.get("model")
    executor = "unknown: the start state names no executor"
    if isinstance(name, str) and name:
        executor = name + (" (%s)" % model if isinstance(model, str) and model and model != name else "")
    add("executor", "Executor", executor, start, "name")
    repo = state.get("repo")
    add("location", "Location", repo if isinstance(repo, str) and repo else
        "unknown: the start state names no checkout", start, "repo")
    rev, rev_hash = state.get("revision"), state.get("revision_hash")
    revision = "unknown: the start state records no plan revision (Concord 3.0.x)"
    if isinstance(rev_hash, str) and rev_hash:
        revision = ("revision %s (%s)" % (int(num(rev)), rev_hash)) if num(rev) is not None else rev_hash
    add("revision", "Plan revision", revision, start, "revision_hash")


def _verdict_facts(add: Callable[..., None], f: RunAtCutoff, meta: dict) -> None:
    when = ""
    if f.verdict is True:
        verdict = rules.verdict_word({"verdict": f.verdict_value, "forced": bool(meta.get("verdict_forced")),
                                      "cause": f.cause})
        given = num(meta.get("verdict_at"))
        when = "given at %s" % fmt_time(given) if given is not None else ""
    elif f.verdict is False:
        verdict = "none recorded at the cutoff"
    elif not f.meta_ok:
        verdict = "unknown: meta.json cannot be read or names another run"
    else:
        verdict = "unknown at the cutoff: the verdict on record is not placed before it"
    add("verdict", "Verdict", verdict, ("meta.json", "state.json"), "verdict", when)
    note = meta.get("verdict_note") if f.verdict is True else None
    if isinstance(note, str) and note.strip():
        add("verdict_note", "Verdict note", note.strip(), ("meta.json",), "verdict_note")


def _usage_facts(add: Callable[..., None], f: RunAtCutoff, meta: dict) -> None:
    def value(key: str, shown: Callable[[float], str]) -> str:
        if f.usage is True:
            if key not in meta:
                return "unknown: this closing record has no %s field (Concord 3.0.x)" % key
            number = num(meta.get(key))
            return shown(number) if number is not None else "unknown: not recorded"
        if f.usage is None:
            return "unknown at the cutoff: the close is not placed before it"
        if f.meta_file is True:
            return "unknown: meta.json cannot be read or names another run"
        return "unknown: the run had not closed by the cutoff"

    closing = ("meta.json", "state.json")
    add("executor_cost", "Executor cost", value("executor_cost", lambda v: "$" + format(v, ".6g")), closing,
        "executor_cost")
    add("executor_tokens", "Executor tokens", value("executor_tokens", lambda v: str(int(v))), closing,
        "executor_tokens")
    frontier = ("unknown at the cutoff: frontier tokens are written with a verdict not placed before it"
                if f.frontier is None else "none recorded at the cutoff")
    if f.frontier is True:
        frontier = str(int(num(meta.get("frontier_tokens"))))
    add("frontier_tokens", "Frontier tokens", frontier, closing, "frontier_tokens")


def _acceptance(run: RunFolder, f: RunAtCutoff) -> Optional[Tuple[dict, list, list]]:
    """RunView.acceptance: the results that the verdict judged when it recorded its own, else the closing record's."""
    if not f.meta_ok or not isinstance(run.meta, dict):
        return None
    if f.verdict is True and "verdict_after_rc" in run.meta:
        codes, flags = run.meta["verdict_after_rc"], run.meta.get("verdict_after_nothing_ran")
    elif f.meta_file is True:
        codes, flags = run.meta.get("acceptance_after_rc"), run.meta.get("acceptance_after_nothing_ran")
    else:
        return None
    return (run.meta, list(codes), list(flags or [])) if codes else None


def run_view(run: RunFolder, f: RunAtCutoff) -> RunView:
    """The run as its session page shows it at the cutoff: its state and every fact the cutoff lets it show, each
    with its source record; a value that cannot be placed at or before the cutoff, or is not recorded, starts with
    "unknown". Excerpts show only once the record they quote is placed before the cutoff."""
    slug, label, detail = run_state(f, open_by_rule=True)
    state = run.state if isinstance(run.state, dict) else {}
    meta = run.meta if f.meta_ok and isinstance(run.meta, dict) else {}
    kind = kind_of(run.run_id)
    phase = state.get("phase")
    phase = str(phase) if isinstance(phase, (int, str)) and not isinstance(phase, bool) and str(phase) else None
    fallback = run.files[sorted(run.files)[0]] if run.files else run.path
    facts = []

    def add(name: str, label_: str, value: str, names: Tuple[str, ...], key: str = "", when: str = "") -> None:
        """A fact from the first of the run's files `names` that exists, else from the run's first file."""
        source = next((run.files[n] for n in names if n in run.files), fallback)
        facts.append(Fact(name, label_, value, source, key, when))

    if slug == "not-launched":
        state_src = ("report.md",) if detail and detail == f.refusal else ("output.log",)
    else:
        state_src = {"abort-recorded": ("aborted",), "open": ("state.json",),
                     "close-incomplete": ("meta.json", "report.md")}.get(slug, ("meta.json", "report.md", "state.json"))
    add("state", "State", label + (": " + detail if detail else ""), state_src, "", "; ".join(f.notes))
    _start_facts(add, f, state, phase)
    _verdict_facts(add, f, meta)
    _usage_facts(add, f, meta)
    exists = f.exists is True or slug not in ("unknown", "absent")
    closed = f.report is True or f.meta_file is True
    return RunView(run_id=run.run_id, anchor=anchor_id("run-", run.run_id), kind=kind, phase_run=counted_at(kind, f),
                   phase=phase, slug=slug, label=label, detail=detail, tone=STATE_TONE.get(slug, "neutral"),
                   started=f.started, verdict=f.verdict_value if f.verdict is True else "", facts=facts,
                   report_excerpt=run.report_text if f.report is True else "",
                   prompt_excerpt=run.prompt_head if exists else "",
                   output_excerpt=run.output_tail if closed or f.at_horizon else "", acceptance=_acceptance(run, f))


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


class RecordsAtCutoff:
    """The records of one projection, the cutoff that counts for it, and what a checkout may still be asked."""

    def __init__(self, records: Records, asked: float, now: float, cids: Optional[Dict[str, Optional[str]]]):
        self.records = records
        self.live = not records.snapshot            # only live records may read a checkout
        self.horizon = horizon_of(records, now)
        self.cutoff, self.moved = cutoff_of(asked, self.horizon)
        self.drift = records.drift if isinstance(records.drift, dict) else {}
        self.cids = {} if cids is None else cids

    def placed(self, at: Optional[float]) -> Optional[bool]:
        return placed_at(at, self.cutoff, self.horizon)

    def section(self, name: str) -> dict:
        """drift.json's object `name`; {} when it has none."""
        return self.drift[name] if isinstance(self.drift.get(name), dict) else {}

    def checkout_id(self, path: str) -> Optional[str]:
        if not self.live:
            return None
        if path not in self.cids:
            self.cids[path] = read_checkout_id(path)
        return self.cids[path]


NO_ENTRY = "drift.json holds no entry for this ticket (Concord removes a ticket whose checkout folder is gone)"


@dataclass
class Draft:
    """A task that drift.json or a start state names, before the cutoff decides what a page shows of it."""
    task_id: str
    key: str
    kind: str                                       # TaskView.key_kind
    plan: str
    checkout: str
    entry: dict = field(default_factory=dict)       # its drift.json entry
    from_drift: bool = False
    legacy: bool = False                            # a 3.0.x entry of drift.json names it
    gaps: List[str] = field(default_factory=list)
    runs: List[Tuple[RunFolder, RunAtCutoff]] = field(default_factory=list)


def _plan_draft(at: RecordsAtCutoff, checkout: str, plan_rel: str) -> Draft:
    """The task of a plan in a checkout: its ticket when the checkout's id can be read, else the task of its 3.0.x
    key."""
    cid = at.checkout_id(checkout)
    key = (cid or checkout) + "::" + plan_rel
    d = Draft(sha16(key), key, "ticket" if cid else "3.0.x", plan_rel, checkout)
    if not cid:
        d.gaps.append("Grouped under the Concord 3.0.x key %s: its records name no ticket, and no checkout id can be "
                      "read for %s (the checkout is gone, its concord-id is missing, or this is a records copy)."
                      % (key, checkout or "its checkout"))
    return d


def _drift_drafts(at: RecordsAtCutoff) -> Dict[str, Draft]:
    """The tasks of drift.json: its tickets, then the 3.0.x entries (the key is the checkout path) of no ticket."""
    drafts: Dict[str, Draft] = {}
    tickets = at.section("tickets")
    for task_id in sorted(tickets):
        entry = tickets[task_id]
        if TICKET_ID.fullmatch(task_id) and isinstance(entry, dict):
            key, plan_rel, checkout = (entry[k] if isinstance(entry.get(k), str) else ""
                                       for k in ("key", "plan", "checkout"))
            drafts[task_id] = Draft(task_id, key, "ticket", plan_rel, checkout, entry, from_drift=True)
    for path in sorted(k for k in at.drift if k not in DRIFT_KEYS):
        entry = at.drift[path]
        if isinstance(entry, dict) and isinstance(entry.get("plan"), str):
            d = _plan_draft(at, path, entry["plan"])
            d.entry, d.from_drift, d.legacy = entry, True, True
            drafts.setdefault(d.task_id, d)
    return drafts


def _run_draft(at: RecordsAtCutoff, state: dict) -> Draft:
    """The task that a run's start state names: its ticket, else its plan in its checkout, else none."""
    ticket, repo, plan_rel = state.get("ticket"), state.get("repo"), state.get("plan")
    if isinstance(ticket, str) and TICKET_ID.fullmatch(ticket):
        return Draft(ticket, "", "ticket", plan_rel if isinstance(plan_rel, str) else "",
                     repo if isinstance(repo, str) else "", gaps=[NO_ENTRY])
    if not isinstance(repo, str) or not isinstance(plan_rel, str):
        return Draft("unmatched", "", "unmatched", "", "")
    d = _plan_draft(at, repo, plan_rel)
    if d.kind == "ticket":
        d.gaps.append(NO_ENTRY)
    return d


def _closure_times(at: RecordsAtCutoff, d: Draft) -> List[Optional[float]]:
    """The times of the task's closures on record: its entry's own, and the ones under its plan's names in
    drift["reports"] (3.0.3 closed a plan in every checkout)."""
    closures = [d.entry["closed"]] if d.entry.get("closed") is not None else []
    if d.kind != "unmatched":
        names = [d.checkout + "::" + d.plan]
        if d.kind == "ticket" and d.checkout and at.live:       # a snapshot never resolves a live path
            names.append(os.path.realpath(d.checkout) + "::" + d.plan)
        reports = at.section("reports")
        closures += [reports[name] for name in dict.fromkeys(names + [d.plan]) if reports.get(name) is not None]
    return [num(value) for value in closures]


def _latest(at: RecordsAtCutoff, d: Draft, times: List[Optional[float]]) -> Optional[float]:
    """The task's last observation at or before the cutoff: the newest of `times`, its verdicts and its aborts."""
    observed = list(times)
    for run, f in d.runs:
        if f.verdict is True and isinstance(run.meta, dict):
            observed.append(num(run.meta.get("verdict_at")))
        if f.aborted is True:
            observed.append(run.aborted_at)
    return max((t for t in observed if t is not None and at.placed(t) is True), default=None)


def _shown_runs(at: RecordsAtCutoff, d: Draft) -> Tuple[List[RunView], str]:
    """The runs shown at the cutoff, oldest first, and the record that stands for the task's own fields: drift.json
    when it holds the task, else the newest run's start state."""
    shown = [(run_view(run, f), run) for run, f in d.runs if run_state(f)[0] != "absent"]
    shown.sort(key=lambda p: _run_order(p[0].started, p[0].run_id))
    newest = next((run for rv, run in reversed(shown) if rv.started is not None), None)
    if newest is None and shown:
        newest = shown[-1][1]
    if newest is None and d.runs:
        newest = sorted(d.runs, key=lambda p: _run_order(p[1].started, p[0].run_id))[-1][0]
    state_src = _file(newest.files.get("state.json", "")) if newest is not None else ""
    return [rv for rv, _ in shown], _file(at.records.drift_path if d.from_drift else "", state_src)


def _mandate(at: RecordsAtCutoff, d: Draft, revisions: List[dict],
             entry_src: str) -> Tuple[Optional[str], Optional[int], Fact]:
    """(plan text or None, revision number or None, the fact that names the text). The newest revision in force at
    the cutoff gives the text, and no older one stands in for it; at the horizon the plan file itself may."""
    in_force = sorted(((i, r) for i, r in enumerate(revisions) if at.placed(num(r.get("at"))) is True), reverse=True,
                      key=lambda p: (num(p[1].get("n")) if num(p[1].get("n")) is not None else float("-inf"), p[0]))
    rev_n = None
    if in_force:
        rev = in_force[0][1]
        digest, n = rev.get("hash"), num(rev.get("n"))
        rev_n = int(n) if n is not None else None
        named = "revision %s (%s), approved at %s" % (_whole(n) if n is not None else "unknown",
                                                      digest if isinstance(digest, str) else "no hash",
                                                      fmt_time(num(rev.get("at"))))
        path = at.records.plan_reads.get(digest, "") if isinstance(digest, str) else ""
        text = _read_text(path) if path else None
        if text is not None:
            return text, rev_n, Fact("revision", "Plan revision", named, path, "revisions")
        d.gaps.append("The newest plan revision in force at the cutoff, %s, has no plan read, so its text is not on "
                      "record." % named)
    if at.placed(None) is True:
        path = at.records.snapshot_plans.get(d.task_id, "")
        if not path and at.live and d.checkout and d.plan:
            path = _file(os.path.join(d.checkout, d.plan))
        text = _read_text(path) if path else None
        if text is not None:
            return text, rev_n, Fact("mandate", "Mandate", "the plan file, read at the horizon", path)
    return None, rev_n, Fact("mandate", "Mandate", "unknown: no plan text is on record at the cutoff", entry_src)


def _phases_at(at: RecordsAtCutoff, d: Draft, text: str, rev_n: Optional[int], views: List[RunView],
               decisions: List[dict]) -> List[PhaseView]:
    """The plan text's phases with their counted runs and their state at the cutoff."""
    gov = _derived([x for x in decisions if x.get("task") == d.task_id],
                   {run.state.get("assignment") for run, _ in d.runs if isinstance(run.state, dict)})
    phases = parse_phases(text)
    for ph in phases:
        mine = [rv for rv in views if rv.phase_run is True and rv.phase == ph.key]
        ph.runs = [rv.anchor for rv in mine]
        if mine:
            ph.status = mine[-1].label
        ph.state = phase_state(at.records.root, ph.key, text, rev_n, d.runs, gov)
    return phases


def later_pass(rv: RunView, views: List[RunView]) -> str:
    """The id of the first run in `views` of rv's phase that started later and passed; "" when none did."""
    return next((o.run_id for o in views if o.phase == rv.phase and o.phase_run is True and o.verdict == "PASS"
                 and o.started is not None and rv.started is not None and o.started > rv.started), "")


def _fail_item(rv: RunView, views: List[RunView]) -> Item:
    """A FAIL, which a later PASS of the same phase resolves."""
    by_name = {f.name: f for f in rv.facts}
    verdict, resolved_by = by_name.get("verdict"), later_pass(rv, views)
    return Item(item_id="fail-" + rv.run_id, kind="fail",
                title="Phase %s: %s" % (rv.phase or "unknown", verdict.value if verdict else rv.verdict),
                open=not resolved_by, resolved_by=resolved_by, run_id=rv.run_id,
                facts=[by_name[n] for n in ("verdict", "verdict_note", "state")
                       if n in by_name and os.path.isfile(by_name[n].source)])


def _items(at: RecordsAtCutoff, d: Draft, views: List[RunView]) -> List[Item]:
    """The FAILs, oldest first, then the DRIFT BLOCK (no record lifts it, so it stays open on a closed task)."""
    items = [_fail_item(rv, views) for rv in views if rv.phase_run is True and rv.verdict == "FAIL"]
    checked = num(d.entry.get("last"))
    if d.entry.get("level") == "BLOCK" and at.placed(checked) is True:
        block = Fact("drift", "Drift", "level BLOCK, checked at %s" % fmt_time(checked), _file(at.records.drift_path),
                     "level")
        items.append(Item(item_id="drift-block", kind="drift-block", title="DRIFT BLOCK", open=True,
                          facts=[block] if block.source else []))
    return items


def _state_fact(at: RecordsAtCutoff, existence: Optional[bool], closures: List[Optional[float]],
                entry_src: str) -> Fact:
    """Open, closed with the closure time, or unknown."""
    placed = [t for t in closures if at.placed(t) is True]
    if placed:
        known = [t for t in placed if t is not None]
        return Fact("state", "State", "closed at %s" % fmt_time(min(known)) if known
                    else "closed (the closure time is not recorded)", _file(at.records.drift_path) or entry_src,
                    "closed")
    if existence is None:
        return Fact("state", "State", "unknown at the cutoff: no record places the task at or before it", entry_src,
                    "closed")
    unplaced = any(at.placed(t) is None for t in closures)
    return Fact("state", "State", "open", entry_src, "closed",
                "a closure on record is not placed at or before the cutoff" if unplaced else "")


def _estimate_fact(at: RecordsAtCutoff, d: Draft, entry_src: str) -> Fact:
    old = d.kind == "3.0.x" or d.legacy             # 3.0.x keeps the estimates by plan
    estimate = num(at.section("estimates").get(d.plan) if old else d.entry.get("estimate"))
    value = ("unknown at the cutoff: the estimate is not placed before it" if at.placed(None) is not True
             else "unknown: no estimate is recorded" if estimate is None else format(estimate, ".6g") + " minutes")
    return Fact("estimate", "Estimate", value, _file(at.records.drift_path) if old else entry_src,
                "estimates" if old else "estimate")


def _drift_fact(at: RecordsAtCutoff, d: Draft, entry_src: str) -> Fact:
    level, last = d.entry.get("level"), num(d.entry.get("last"))
    value = ("unknown: drift.json holds no entry for this task" if not d.from_drift
             else "unknown at the cutoff: the last drift check is not placed before it" if at.placed(last) is not True
             else "level %s, checked at %s" % (level, fmt_time(last)) if isinstance(level, str) and level
             else "unknown: no drift level is recorded")
    return Fact("drift", "Drift", value, entry_src, "last")


def _report_fact(at: RecordsAtCutoff, d: Draft, entry_src: str) -> Fact:
    """The test report, which --report writes with the closure."""
    report = next((n for n in at.records.reports if n.endswith("-" + d.task_id[:8] + ".md")), None)
    if report is None:
        return Fact("test_report", "Test report", "unknown: no test report is on record", entry_src)
    return Fact("test_report", "Test report", report if at.placed(num(d.entry.get("closed"))) is True else
                "unknown at the cutoff: the test report on record is not placed before it", at.records.reports[report])


def _task_view(at: RecordsAtCutoff, d: Draft, decisions: List[dict]) -> Optional[TaskView]:
    """The task as the cutoff shows it; None when it did not exist yet."""
    revisions = d.entry.get("revisions") if isinstance(d.entry.get("revisions"), list) else []
    revisions = [r for r in revisions if isinstance(r, dict)]
    closures = _closure_times(at, d)
    times = ([num(r.get("at")) for r in revisions] + [num(d.entry.get("last")), num(d.entry.get("closed"))] + closures
             + [f.started for _, f in d.runs])
    existence = exists_at(times, at.cutoff, at.horizon)
    if existence is False:
        return None
    if existence is None:
        d.gaps.append("No record places this task at or before the cutoff, and Concord records no time when it makes "
                      "a ticket entry (an --estimate entry carries none), so whether the task existed then is unknown.")
    latest = _latest(at, d, times)
    views, entry_src = _shown_runs(at, d)
    text, rev_n, mandate = _mandate(at, d, revisions, entry_src)
    phases = [] if text is None else _phases_at(at, d, text, rev_n, views, decisions)
    table = None if text is None else parse_split(text)
    items = _items(at, d, views)
    facts = [Fact("key", "Ticket key", d.key or "unknown: no ticket key is recorded", entry_src, "key"),
             Fact("plan", "Plan", d.plan or "unknown: no plan path is recorded", entry_src, "plan"),
             Fact("checkout", "Checkout", d.checkout or "unknown: no checkout is recorded", entry_src, "checkout"),
             _state_fact(at, existence, closures, entry_src), _estimate_fact(at, d, entry_src),
             _drift_fact(at, d, entry_src), _report_fact(at, d, entry_src), mandate]
    closed = any(at.placed(t) is True for t in closures)
    return TaskView(task_id=d.task_id, key=d.key, key_kind=d.kind, plan=d.plan, checkout=d.checkout,
                    title=(plan_title(text) if text is not None else "")
                    or ("Runs whose start state names no ticket" if d.kind == "unmatched" else d.plan),
                    facts=[f for f in facts if f.source],
                    state="closed" if closed else "unknown" if existence is None else "open",
                    mandate_source=mandate.source if text is not None else "", phases=phases,
                    split="missing" if text is None else "none" if table is None else "table",
                    split_children=table or [], runs=views, items=items, gaps=d.gaps, latest=latest)


def _pr_reviews(at: RecordsAtCutoff) -> List[RunView]:
    """Every PR-gate folder as the cutoff shows it: a PR review is no run and earns no phase credit."""
    reviews = []
    for folder in at.records.pr_folders:
        slug, label, value = pr_evaluation_state(at.records, folder, at.cutoff, at.horizon)
        reviews.append(RunView(run_id=folder.run_id, anchor=anchor_id("run-", folder.run_id), kind="pr-review",
                               phase_run=False, phase=None, slug=slug, label=label, detail="", tone="neutral",
                               started=None, verdict=value))
    return sorted(reviews, key=lambda rv: _run_order(rv.started, rv.run_id))


def project(records: Records, asked: float, now: float, cids: Optional[Dict[str, Optional[str]]] = None) -> Projection:
    """The projection of `records` at the cutoff `asked` (epoch seconds); `now` is the time of the view, taken once.
    `cids` keeps read_checkout_id's results across calls (the live view passes one per server, so a checkout id that
    appears while it runs is read after a restart). Tasks: open first, then by their last observation, newest first.
    The same records and cutoff give the same projection."""
    at = RecordsAtCutoff(records, asked, now, cids)
    drafts = _drift_drafts(at)
    for run in records.runs:
        d = _run_draft(at, run.state if isinstance(run.state, dict) else {})
        drafts.setdefault(d.task_id, d).runs.append((run, place_run(run, at.cutoff, at.horizon)))
    decisions = [x for x in read_decisions(records.root) if at.placed(num(x.get("at"))) is True]
    tasks = [t for t in (_task_view(at, drafts[task_id], decisions) for task_id in sorted(drafts)) if t is not None]
    tasks.sort(key=lambda t: (t.state == "closed", t.latest is None, -(t.latest or 0.0), t.task_id))
    gaps = [("verifier-rejections", "Concord 3.3.0 records no verifier rejection: --plan-verdict REVISE records "
                                    "nothing, so a rejected plan shows no item here."),
            ("sessions", "Concord 3.3.0 records no session and no parent for a run, so each task's runs sit on one "
                         "session page, unknown.")]
    if records.problems:
        gaps.append(("record-problems", "; ".join(records.problems)))
    return Projection(asked=asked, cutoff=at.cutoff, horizon=at.horizon, moved=at.moved, records=records, tasks=tasks,
                      pr_reviews=_pr_reviews(at), gaps=gaps)


def _count(n: int, word: str) -> str:
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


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
