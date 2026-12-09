"""The phases of a plan and its test report."""
import contextlib
import difflib
import os
import re
from pathlib import Path

from .plan import parse_executor, phase_spans, plan_section, verified_hash
from .records import pr_key, read_jsonl, run_records
from .rules import _flat, acceptance_expect, acceptance_tally, counted_run, phase_states, run_open, verdict_word
from .base import PR_TIMEOUT, TEST_PATH, _trim, die, extract_phase, read_plan, repo_root, run_git, runs_root, ticket_id
from .tree import TreeError, phase_base, tree_paths, tree_states, trees_stored
from .store import ledger_key, load_drift, load_ledger
from .tiers import review_counts
from .gates import keep_approval, plan_run_records, ticket_approved
from .schema import GATE_SEVERITIES, REVIEW_SEVERITIES
from .prgate import pr_blob_state, pr_entries, pr_finding_resolution, pr_range_states, pr_with_origin, reached
from .review import phase_coverage, phase_review_gaps
from .prreview import head_sources, judge_pr
from .verdicts import unreadable_runs
from .routes import report_section as routes_section


def test_line_deltas(repo, base, plan_rel):
    """{test path: (added, deleted)} against `base`: tracked changes by numstat, untracked files counted as added.
    A base git refuses (an older or foreign commit) falls back to HEAD."""
    args = ["-c", "core.quotePath=false", "diff", "--numstat", "-z", "--no-renames", base]
    res = run_git(args, repo, timeout=PR_TIMEOUT)
    if res.returncode != 0:
        res = run_git(args[:-1] + ["HEAD"], repo, timeout=PR_TIMEOUT)
    out = {}
    for rec in (res.stdout if res.returncode == 0 else "").split("\0"):
        cols = rec.split("\t")
        if len(cols) == 3:
            out[cols[2]] = (int(cols[0]) if cols[0].isdigit() else 0, int(cols[1]) if cols[1].isdigit() else 0)
    others = run_git(["ls-files", "-z", "--others", "--exclude-standard"], repo, timeout=PR_TIMEOUT)
    for name in filter(None, (others.stdout if others.returncode == 0 else "").split("\0")):
        path = Path(repo) / name
        with contextlib.suppress(OSError):
            out[name] = (path.read_bytes().count(b"\n") if path.stat().st_size < 1_000_000 else 0, 0)
    out.pop(plan_rel, None)
    return {p: v for p, v in out.items() if TEST_PATH.search(p)}


def report_prs(repo, root, base):
    """The PRs, as (number, repository slug in lower case), with a reviewed or evaluated head (--review-pr, --pr-status)
    among this ticket's commits: on the first-parent line from HEAD back to the ticket's base, so the PRs that a merge of
    main brings in stay out."""
    if not isinstance(base, str) or not re.fullmatch(r"[0-9a-f]{40}", base):
        return []
    own = set(run_git(["rev-list", "--first-parent", f"{base}..HEAD"], repo, timeout=PR_TIMEOUT).stdout.split())
    recs = [e for path in (Path(root) / "ledger").glob("pr*.status.jsonl") for e in read_jsonl(path)]
    recs += [meta for _run, meta in run_records(root, pattern="pr*-*")]
    return sorted({(r["pr"], str(r.get("slug") or "").lower()) for r in recs
                   if isinstance(r.get("pr"), int) and r.get("head") in own})


def cmd_phases(args):
    """--phases: each phase of the ticket's current approved revision and the state its runs leave it in
    (phase_states); /concord:run `all` is every phase listed as CHANGED, FAIL or NOT RUN. Exit 11 when the plan on
    disk is not that revision and keeps no approval (keep_approval): the states can change once it is verified."""
    repo = repo_root(args.repo or os.getcwd())
    _plan, plan_rel, text = read_plan(repo, args.plan)
    keep_approval(repo, plan_rel, text)
    root = runs_root(repo, make=False)
    tid = ticket_id(repo, plan_rel, make=root.is_dir())[0]
    approved, rev = ticket_approved(root, tid, text)
    for number, (word, detail) in phase_states(root, approved, rev and rev["n"],
                                               plan_run_records(root, tid, plan_rel)).items():
        print(f"phase {number}: {word}" + (f" ({detail})" if detail else ""))
    if rev is None or rev["hash"] != verified_hash(text):
        print("NOTE: the plan on disk has no recorded APPROVE, so these states follow "
              + (f"revision {rev['n']}, the newest approved one" if rev else "its unapproved text")
              + "; verify the plan, then read them again")
        return 11
    return 0


def _reason(note):
    return _flat(note) if (note or "").strip() else "not recorded"


def report_overrides(repo, root, runs, changed, accounts):
    """The places where the gate was passed on someone's word: each forced PASS with its failed commands beside its
    reason, each PASS with no acceptance command or (a session run) no change, each verdict that replaced an earlier
    verdict of the same run (verdict_history), each --user-approved text and what it was used for, each exclusion
    waiver, each red run skipped (--no-baseline, `Baseline: skip` unless every command is expected red, `baseline = no`)
    or forced over (--force), each unsandboxed executor run, each PASS over out-of-scope changes, each phase whose PASS a
    later revision changed (`changed`: {phase: detail}), and each phase run reviewed below its Risk: or not reviewed, less
    the files that a later run of the phase started without (phase_runs) or that a PR settles (`accounts`,
    phase_accounts)."""
    out = []

    plan_runs = {meta.get("run_id") or state.get("run_id") for state, meta in runs}
    for state, meta in runs:
        run = _flat(meta.get("run_id") or state.get("run_id"))
        phase = meta.get("phase", state.get("phase"))
        forced = meta.get("verdict_forced") if meta.get("verdict") == "PASS" else None
        if forced:
            out.append(f"- forced PASS, run {run} (phase {phase}): failed or missing: {_flat('; '.join(forced))}; "
                       f"reason: {_reason(meta.get('verdict_note'))}")
        for why in (meta.get("verdict_unchecked") or []) if meta.get("verdict") == "PASS" else []:
            out.append(f"- PASS with {_flat(why)}: run {run} (phase {phase})")
        history = meta.get("verdict_history") or []
        for i, old in enumerate(history):
            nxt = history[i + 1] if i + 1 < len(history) else {
                "verdict": meta.get("verdict"), "cause": meta.get("cause"),
                "forced": bool(meta.get("verdict_forced"))}
            text = f"{verdict_word(old)} replaced by {verdict_word(nxt)}"
            if old.get("failed"):              # an override keeps its explanation after the verdict that replaced it
                text += (f"; the replaced PASS failed or missed: {_flat('; '.join(old['failed']))}; "
                         f"reason: {_reason(old.get('note'))}")
            text += "".join(f"; the replaced PASS had {_flat(why)}" for why in old.get("unchecked") or [])
            out.append(f"- replaced verdict: run {run} (phase {phase}): {text}")
        for note in meta.get("user_approved") or []:
            out.append(f"- {_flat(note)} (run {run}: it lifted the attempt cap, if the phase had reached it)")
        skipped = meta.get("red_run_skipped")         # absent before it was recorded: only --no-baseline is known
        if skipped is None:
            skipped = "--no-baseline" if meta.get("no_baseline") else ""
        if skipped and not (skipped == "Baseline: skip" and set(acceptance_expect(meta)) == {"red"}):
            out.append(f"- {_flat(skipped)}: run {run} (phase {phase}) skipped the red run")
        if meta.get("baseline_forced"):
            out.append(f"- --force over a green red run: run {run} (phase {phase}) started although these acceptance "
                       f"commands passed before the change: {_flat('; '.join(meta['baseline_forced']))}")
        if str(meta.get("sandbox") or "").startswith("off"):
            out.append(f"- unsandboxed executor run {run} (phase {phase}): {_flat(meta.get('sandbox'))}")
        if meta.get("verdict") == "PASS" and meta.get("out_of_scope"):
            out.append(f"- PASS over changes outside Files: {_flat(', '.join(meta['out_of_scope']))}: run {run} "
                       f"(phase {phase})")
    out += [f"- phase {number}: {detail}, so that PASS does not cover it" for number, detail in changed.items()]
    for phase, run, meta, gone in phase_runs(repo, root, runs):
        settled = gone | {f for f, (word, _why) in accounts.get(run, (phase, {}))[1].items() if word != "unresolved"}
        out += [f"- phase {phase} (run {_flat(run)}) {_flat(gap)}" for gap in phase_review_gaps(repo, meta, settled)]
    for _run, m in run_records(root, pattern="pr*-*"):
        if m.get("kind") != "pr-review" or not plan_runs.intersection(m.get("runs") or []):
            continue
        if m.get("waived"):
            out.append(f"- exclusion waiver, PR {m.get('pr')} head {str(m.get('head'))[:8]}: "
                       f"{_flat(', '.join(m['waived']))} excluded; owner's words: {_flat(m.get('user_approved') or '')}")
        elif m.get("user_approved"):
            out.append(f"- user approved, PR {m.get('pr')} head {str(m.get('head'))[:8]}: {_flat(m['user_approved'])}")
    return out or ["none"]


def waiting_runs(root, records):
    """The runs that keep the report waiting. The report is the final record of every run of the plan: a run still open,
    or ended with no verdict, blocks it until a verdict or --abort clears the run."""
    out = []
    for state, meta in records:
        rid = _flat(meta.get("run_id") or state.get("run_id") or "?")
        if not counted_run(root, state, meta):
            continue
        if run_open(root / rid):
            out.append(f"{rid} is open (no --end yet)")
        elif not meta.get("verdict"):
            out.append(f"{rid} has no verdict")
    return out + [(f"{rid} has an unreadable state.json (still starting, or damaged: "
                   f"--abort {rid} once no executor runs it)") for rid in unreadable_runs(root)]


def judged_prs(repo, root, base):
    """{(number, slug): judge_pr's answer} for each PR that holds the plan's commits: what --pr-status says about it now.
    The report saves no evaluation."""
    return {(n, s): judge_pr(repo, root, n, s or None, s, pr_entries(root, n, s), fatal=False)
            for n, s in report_prs(repo, root, base)}


def phase_runs(repo, root, runs):
    """[(phase, run id, meta, gone)], phase by phase: each run of a phase (counted_run) that names an executor, whatever its
    verdict, because a later run builds on what a failed one left. An earlier run whose candidate changes no file is left
    out. `gone`: the files of an earlier run that a later run of the phase found as this run had found them, so its change
    of them was taken back (--restore, or an edit); none when git no longer stores the start trees. After a PASS only a
    run that started later counts: the PASS found the change in the checkout (a FAIL checks no checkout)."""
    phases, out = {}, []
    # an attempt that a later graded run of its phase started on: that run's change since the phase base holds what
    # the attempt left, so the later run's coverage accounts for it
    subsumed = {a for _state, meta in runs if meta.get("verdict_candidate") or meta.get("candidate")
                for a in meta.get("phase_attempts") or []}
    for state, meta in runs:
        if counted_run(root, state, meta) and (meta.get("run_id") or state.get("run_id")) not in subsumed:
            run = meta.get("run_id") or state.get("run_id")
            phases.setdefault(meta.get("phase", state.get("phase")), []).append((run, meta))
    for phase, done in phases.items():
        for i, (run, meta) in enumerate(done):
            if meta.get("executor") in (None, ""):
                continue
            files, start, later = set(phase_coverage(repo, meta).files), phase_base(meta) or "", done[i + 1:]
            if files or not later:
                since = meta.get("verdict_at") or 0 if meta.get("verdict") == "PASS" else 0
                gone = {f for _run, m in later if (m.get("started") or 0) > since
                        and trees_stored(repo, start, m.get("start_tree") or "")
                        for f in files.difference(tree_paths(repo, start, m["start_tree"]))}
                out.append((phase, run, meta, gone))
    return out


def run_change(repo, meta):
    """{path: (start state, end state)} of the candidate that the run's verdict judged, against its phase base (the start
    tree of the phase's first attempt since its last PASS, else the run's own): the content hash and the Git mode at both
    ends (tree_states). No other grade of the run counts. Raises TreeError when git no longer stores a tree, or the run
    recorded none."""
    graded = meta.get("verdict_candidate") or meta.get("candidate")
    return {f: (tuple(s[:2]), tuple(s[2:]))
            for f, s in tree_states(repo, phase_base(meta) or "", graded or "").items()}


def file_account(repo, f, run, changes, pr, moves):
    """(rank, word, reason): what the judgment `pr` of a pull request (an evaluation record) says about file `f` of `run`,
    by the exact change that the run's verdict judged (`changes`: {run id: run_change} of the ticket's runs). That change
    is in the pull request when links lead from the file's merge-base state to its state at the run's phase base, and
    from the run's end state to the file's head state. A link is a transition that a commit of the pull request (`moves`,
    pr_range_states; None when git no longer stores the commits) or another run of the ticket made. Of several pull
    requests the lowest rank applies."""
    name, held = f"PR {pr['pr']}", f in pr["files"]
    start, end = changes[run][f]

    def unresolved(why):
        return (3 if held else 5), "unresolved", why
    if moves is None:
        return unresolved(f"git no longer stores the commits of {name}")
    if "other" in start + end:
        return unresolved("a submodule's state names no commit")
    links = {}                                  # {state: {the state right after it: what made that transition}}
    for (was, now), commit in moves.get(f, {}).items():
        links.setdefault(was, {})[now] = f"commit {commit[:8]}"
    for other, change in changes.items():
        if other != run and f in change:
            was, now = change[f]
            links.setdefault(was, {})[now] = f"run {other}"
    head, base = pr_blob_state(repo, pr["head"], f), pr_blob_state(repo, pr["merge_base"], f)
    if start not in reached(links, base):
        return unresolved(f"the run started from another version than {name} does")
    if head not in reached(links, end):
        return unresolved(f"{name} holds another version than the judged one")
    if not held:
        return 4, "dropped", f"the diff of {name} no longer holds it"
    if pr["word"] != "REVIEWED":
        return unresolved(f"{name} is {pr['word']}")
    if "file_runs" not in pr:
        return unresolved(f"the saved judgment of {name} names no runs for its files")
    if run not in pr["file_runs"].get(f, ()):
        return unresolved(f"the judgment of {name} does not count the run for it")
    if f in pr["waived"]:
        return 2, "waived", f"{name}, by the owner"
    if head == end:
        if start == base:
            return 0, "reviewed", f"{name}: {pr['files'][f]}"
        return 0, "covered", f"{name} reviewed the change from its merge base, which holds this run's"
    by = next(link for now, link in links[end].items() if head in reached(links, now))
    return 1, "superseded", f"{by} replaced it in {name}"


def phase_accounts(repo, root, runs, judged):
    """{run id: (phase, {file: (word, reason)})} of each phase run (phase_runs) whose reviews fall short: what became of each
    file that they leave short, by the judgments that may stand for them (`judged`, judged_prs; file_account), and of each
    file that the run first changed and the candidate its verdict judged does not."""
    prs = [(pr, pr_range_states(repo, pr["merge_base"], pr["head"])[2]
            if trees_stored(repo, pr["merge_base"], pr["head"]) else None)
           for _evaluation, _lines, _tip, pr in judged.values() if pr]
    changes, out = {}, {}
    for state, meta in runs:
        if counted_run(root, state, meta):
            with contextlib.suppress(TreeError):
                changes[meta.get("run_id") or state.get("run_id")] = run_change(repo, meta)
    none = 5, "unresolved", "no judged pull request of the ticket holds it"
    for phase, run, meta, gone in phase_runs(repo, root, runs):
        if not phase_review_gaps(repo, meta):
            continue
        c = phase_coverage(repo, meta)
        if run in changes:
            files = {f: min([none, *(file_account(repo, f, run, changes, pr, moves) for pr, moves in prs)],
                            key=lambda account: account[0])[1:] for f in c.short}
            files.update({f: ("dropped", "the judged candidate does not change it")
                          for f in c.first if f not in changes[run]})
        else:
            files = {f: ("unresolved", "git no longer stores the run's trees") for f in c.short}
        files.update(dict.fromkeys(gone.intersection(c.short),
                                   ("dropped", "a later run of the phase started without this change")))
        out[run] = phase, files
    return out


def coverage_section(judged, accounts):
    """What the PR gate says about each PR of the ticket (`judged`, judged_prs), under the diff identity it speaks of, and
    the account of each file of a phase run whose reviews fell short (`accounts`, phase_accounts)."""
    lines = ["", "## Review coverage", ""]
    for (n, s), (evaluation, said, _tip, _covers) in judged.items():
        e = evaluation or {}
        lines.append(f"- PR {n}" + (f" ({_flat(s)})" if s else "") + f": head {(e.get('head') or 'not settled')[:12]}, base "
                     f"{_flat(e.get('base') or 'unknown')}, merge base {(e.get('merge_base') or 'not computed')[:12]}")
        lines += [f"  - {_flat(line.strip())}" for line in said]
    lines += [f"- phase {phase} (run {_flat(run)}): "
              + ", ".join(f"{_flat(f)} {word} ({_flat(why)})" for f, (word, why) in sorted(files.items()))
              for run, (phase, files) in accounts.items() if files]
    return lines if judged else []


def phase_row(number, records, changed):
    """The table cells of a phase with runs: its latest run."""
    last = records[-1][1]
    # a verdict's row shows the acceptance results it judged (a later --grade does not replace them)
    judged = bool(last.get("verdict") and "verdict_after_rc" in last)
    after = (last["verdict_after_rc"] if judged
             else last.get("acceptance_after_rc")) or []
    after_nothing = (last.get("verdict_after_nothing_ran") if judged
                     else last.get("acceptance_after_nothing_ran")) or []
    graded = last.get("verdict_candidate") or last.get("candidate")
    seen = [r for r in last.get("reviews") or []
            if review_counts(r) and graded and r.get("candidate", graded) == graded]
    return [str(number), _flat(last.get("name") or last.get("executor") or "-"), str(len(records)),
            "PASS (phase changed since)" if number in changed else _flat(last.get("verdict") or "-"),
            acceptance_tally(last, after, after_nothing)[1] if after else "-",
            _flat(last.get("revision") or "-"), (graded or "-")[:12],
            _flat(f"{seen[-1]['verdict']} ({seen[-1].get('reviewer') or '?'})") if seen else "none"]


def phases_section(root, approved, runs, changed):
    lines = ["## Phases", "",
             "| Phase | Executor | Runs | Last verdict | Acceptance re-run | Revision | Candidate | Phase review |",
             "|---|---|---|---|---|---|---|---|"]
    numbers = list(dict.fromkeys(key for key, _, _ in phase_spans(approved)))
    by_phase = {}
    for state, meta in runs:
        if counted_run(root, state, meta):
            by_phase.setdefault(state.get("phase"), []).append((state, meta))
    for number in numbers + [p for p in by_phase if p not in numbers]:
        row = (phase_row(number, by_phase[number], changed) if by_phase.get(number) else
               [str(number), parse_executor(extract_phase(approved, number)) or "-", "0", "-", "-", "-", "-", "-"])
        lines.append("| " + " | ".join(row) + " |")
    if not numbers and not by_phase:
        lines.append("| - | - | 0 | - | - | - | - | - |")
    return lines


def test_lines_section(repo, base, plan_rel, approved):
    stats = test_line_deltas(repo, base, plan_rel)
    added, deleted = sum(a for a, _ in stats.values()), sum(d for _, d in stats.values())
    lines = ["", "## Test lines", ""]
    if stats:
        lines += ["| Test file | + | - |", "|---|---|---|"] + \
                 [f"| {_flat(p)} | {a} | {d} |" for p, (a, d) in sorted(stats.items())]
        lines.append("")
    return lines + [f"Total: +{added} -{deleted} lines"]


def review_section(by_key):
    """The findings of the plan's ledgers (`by_key`: {ledger key: findings}), counted per run and reviewer."""
    counts = {}
    for f in (f for findings in by_key.values() for f in findings):
        group = counts.setdefault((_flat(f.get("run") or "-"), _flat(f.get("reviewer") or "-")),
                                  dict.fromkeys(REVIEW_SEVERITIES, 0))
        if str(f.get("severity") or "").upper() in group:
            group[str(f.get("severity")).upper()] += 1
    lines = ["", "## Review", "", f"Ledgers: {', '.join(by_key)}", ""]
    if not counts:
        return lines + ["none recorded"]
    return lines + ["| Run | Reviewer | BLOCKER | HIGH | MEDIUM | NOTE |", "|---|---|---|---|---|---|"] + \
        ["| " + " | ".join([run, reviewer] + [str(c[s]) for s in REVIEW_SEVERITIES]) + " |"
         for (run, reviewer), c in counts.items()]


def finding_outcomes(repo, root, prs, tips, by_key):
    """(a line per BLOCKER, HIGH and clause finding of the PRs, the id() of each finding that is fixed at its PR's
    head): the same rule as the status and the packets."""
    outcomes, fixed_ids = [], set()
    for n, s in prs:
        heads = list(dict.fromkeys(e["head"] for e in pr_entries(root, n, s)))
        tip, why, _info, gh_head, fetched = tips[n, s]
        rnd = lambda h: heads.index(h) + 1 if h in heads else "?"
        for f in by_key[pr_key(n, s)]:
            g = pr_with_origin(root, f)             # a copy: the ledger entry `f` stays the key of fixed_ids
            found = f"round {rnd(g.get('head'))}, head {str(g.get('head'))[:8]}, {_flat(f.get('reviewer'))}"
            c = pr_finding_resolution(repo, g, tip) if tip else None
            if c:
                fixed_ids.add(id(f))
            if str(f.get("severity") or "").upper() not in GATE_SEVERITIES:
                continue
            outcomes.append(f"- PR {n} {_flat(f.get('id'))} {_flat(f.get('severity'))}: {_trim(f.get('problem'))}. Found in "
                            + found + (f"; closed in round {rnd(c.get('head'))}, head {str(c.get('head'))[:8]}, by review "
                                       f"{_flat(c.get('run'))} ({_flat(c.get('reviewer'))}): {_trim(c.get('evidence'))}"
                                       if c else "; still open" if tip else
                                       f"; not judged: the PR's current head is {why} ({head_sources(n, gh_head, fetched)}); "
                                       "listed as open"))
    return outcomes, fixed_ids


def open_items_section(open_items, text):
    lines = ["", "## Open items for the DAT", ""]
    lines += [f"- {_flat(f.get('id'))} {str(f.get('severity') or '').upper()} "
              f"{_flat(f.get('path') or '')}:{f.get('line') if f.get('line') is not None else '-'}: "
              f"{_trim(f.get('problem'))} (status {f.get('status')})" for f in open_items]
    questions = [line for line in plan_section(text, "Open questions", fences=True) if line.strip()]
    if questions:
        lines += ["", "Plan open questions:", ""] + questions
    if not open_items and not questions:
        lines.append("none recorded")
    return lines


def time_section(runs):
    wall = 0.0
    timed = [(s.get("started") or 0, m.get("seconds") or 0) for s, m in runs]
    if timed:
        wall = max(t + secs for t, secs in timed) - min(t for t, _ in timed)
    total = sum(secs for _, secs in timed)      # a duration that rounds to 0.0 leaves no overlap to measure
    return ["", "## Time", "", f"Elapsed {int(round(wall / 60))} min, from the first run's start to the last run's end",
            f"Concurrency: {total / wall:.2f}" if wall > 0 else
            "Concurrency: 1.00" if timed else "Concurrency: none (no run of the plan)"]


def edits_section(root, entry):
    """Each revision of the ticket that kept an earlier APPROVE (keep_approval), with its edits: a diff of its plan read
    against the read of the verified revision it kept, as an indented code block."""
    revs = {r["n"]: r for r in entry.get("revisions") or []}
    out = []
    for rev in revs.values():
        if "kept" in rev:
            old, new = ((Path(root) / "plan-reads" / f"{revs[n]['hash']}.md").read_text().splitlines()
                        for n in (rev["kept"], rev["n"]))
            out += [f"Revision {rev['n']} keeps the APPROVE of revision {rev['kept']}:", ""]
            out += ["    " + line for line in difflib.unified_diff(old, new, f"revision {rev['kept']}",
                                                                   f"revision {rev['n']}", n=1, lineterm="")] + [""]
    return ["## Edits after approval", ""] + (out or ["none", ""])


def cmd_report(args):
    """--report: write <runs root>/reports/REPORT_<ticket>-<ticket id>.md from recorded data (phases, the plan's Test
    plan, test lines, the routes, reviews, open items, time, concurrency). The phases and the Test plan come from the
    ticket's current approved revision (the one the plan on disk holds, else the newest); the open questions (outside
    the approval) from the plan on disk."""
    repo = repo_root(args.repo or os.getcwd())
    _plan, plan_rel, text = read_plan(repo, args.plan)
    root = runs_root(repo)
    ticket = re.sub(r"^PLAN_", "", Path(plan_rel).stem, flags=re.I)     # PLAN_t.md -> t
    tid = ticket_id(repo, plan_rel)[0]
    runs = plan_run_records(root, tid, plan_rel)
    waiting = waiting_runs(root, runs)
    if waiting:
        die("REFUSED: --report needs every run of the plan closed: " + "; ".join(waiting)
            + ". Record --verdict PASS|FAIL for it, or --abort an open run; nothing was written.")
    keep_approval(repo, plan_rel, text)
    approved, rev = ticket_approved(root, tid, text)
    entry = (load_drift(root).get("tickets") or {}).get(tid) or {}
    changed = {n: detail for n, (word, detail) in phase_states(root, approved, rev and rev["n"], runs).items()
               if word == "CHANGED"}
    judged = judged_prs(repo, root, entry.get("base"))
    accounts = phase_accounts(repo, root, runs, judged) if judged else {}
    lines = [f"# Test report: {ticket}", ""]
    lines += ["## Overrides", ""] + report_overrides(repo, root, runs, changed, accounts) + [""]
    lines += edits_section(root, entry)
    lines += phases_section(root, approved, runs, changed) + coverage_section(judged, accounts)
    lines += ["", "## Test plan", ""] + (plan_section(approved, "Test plan", fences=True) or ["none in the plan"])
    lines += test_lines_section(repo, entry.get("base") or "HEAD", plan_rel, approved)
    lines += routes_section(root, tid, plan_rel)

    legacy = [ledger_key({"plan": plan_rel})] if any(not st.get("ticket") for st, _ in runs) else []   # 3.0.x runs' ledger
    by_key = {key: [f for f in load_ledger(root, key)["findings"] if isinstance(f, dict)]
              for key in [ledger_key({"plan": plan_rel, "ticket": tid})] + legacy + [pr_key(n, s) for n, s in judged]}
    lines += review_section(by_key)
    outcomes, fixed_ids = finding_outcomes(repo, root, judged, {pr: tip for pr, (_e, _l, tip, _c) in judged.items()}, by_key)
    if outcomes:
        lines += ["", "## Finding outcomes", ""] + outcomes
    lines += open_items_section([f for findings in by_key.values() for f in findings
                                 if f.get("status") in ("open", "note") and id(f) not in fixed_ids], text)
    lines += time_section(runs)

    out = root / "reports" / f"REPORT_{ticket}-{tid[:8]}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n")
    print(f"report: {out}")
    return 0
