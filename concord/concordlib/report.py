"""The estimate of a plan and its test report."""
import contextlib
import json
import math
import os
import re
import time
from pathlib import Path

from .plan import (approval_text, est_after, governed, parse_executor, parse_files, parse_word, phase_spans,
                   plan_number, plan_section, verified_hash)
from .records import pr_key, read_jsonl, run_records
from .rules import (_flat, acceptance_expect, acceptance_tally, counted_run, phase_states, run_open, superseded,
                    verdict_word)
from .base import (INDEX, PR_TIMEOUT, TEST_PATH, _trim, die, extract_phase, read_plan, repo_root, run_git, runs_root,
                   ticket_id)
from .tree import TreeError, phase_base, tree_paths, tree_states, trees_stored
from .store import decision_lock, drift_update, files_overlap, ledger_key, load_drift, load_ledger
from .tiers import review_counts
from .gates import mark_reported, plan_run_records, ticket_approved, ticket_entry
from .decisions import GOVERN_REFUSED, derive, report_governance, ticket_governed
from .schema import GATE_SEVERITIES, REVIEW_SEVERITIES
from .prgate import pr_blob_state, pr_entries, pr_finding_resolution, pr_range_states, pr_with_origin, reached
from .review import phase_coverage, phase_review_gaps
from .prreview import head_sources, judge_pr
from .verdicts import unreadable_runs
from .suite import report_section as old_tests_section
from .routes import report_section as routes_section


# --estimate: phase minutes from the run ledger (the median, or the p75 for high risk, of PASS runs per executor name)
# scaled by the phase's Size: against that name's median changed lines, plus the session's check of an executor
# result. ETA = max(critical path, session lane) + one final revision per Tier.
EST_REF_LINES = 180            # changed lines per phase assumed while the ledger has no diff_lines for a name
EST_CHECK_MIN = 2.5            # the session's check of one executor result (measured median 2.3 min, 2026-11)
EST_DEFAULT_S = 600            # phase seconds assumed for a name with fewer than EST_MIN_RUNS PASS runs
EST_MIN_RUNS = 5
EST_FINAL_MIN = {"S": 10, "M": 20, "L": 30}            # every suite, one review of the whole diff, its fix round


def est_order(key):
    """Sort key for a phase number: 2 before 2.1 before 3."""
    whole, _, frac = str(key).partition(".")
    return int(whole), int(frac) if frac else 0


def est_median(values):
    """Median of the values (the mean of the two middle ones for an even count); 0.0 for none."""
    vals = sorted(values)
    if not vals:
        return 0.0
    mid = len(vals) // 2
    return float(vals[mid]) if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2.0


def est_p75(values):
    """Nearest-rank 75th percentile: the ceil(0.75 n)-th smallest value; 0.0 for none."""
    vals = sorted(values)
    return float(vals[max(1, math.ceil(0.75 * len(vals))) - 1]) if vals else 0.0


def est_index():
    """{name: {"seconds": [...], "lines": [...]}} from the run INDEX: one record per run_id (the last one), PASS runs
    only, the newest 200 per name."""
    last = {}
    try:
        rows = INDEX.read_text(errors="replace").splitlines()
    except OSError:
        rows = []
    for row in rows:
        with contextlib.suppress(ValueError, TypeError):
            rec = json.loads(row)
            if isinstance(rec, dict) and rec.get("run_id") and rec.get("name"):
                last[str(rec["run_id"])] = rec          # the last record of one run wins
    out = {}
    for rec in last.values():
        if rec.get("verdict") != "PASS":
            continue
        try:
            secs, lines = float(rec["seconds"]), rec.get("diff_lines")
            lines = None if lines is None else int(lines)
        except (KeyError, TypeError, ValueError):
            continue
        bucket = out.setdefault(str(rec["name"]), {"seconds": [], "lines": []})
        bucket["seconds"].append(secs)
        if lines is not None:
            bucket["lines"].append(lines)
    return {name: {"seconds": b["seconds"][-200:], "lines": b["lines"][-200:]} for name, b in out.items()}


def est_stats(name, index):
    """(median s, p75 s, median changed lines, run count, ledger?) for one ledger name: fewer than EST_MIN_RUNS PASS
    runs fall back to EST_DEFAULT_S and EST_REF_LINES, and the caller lints it."""
    rec = index.get(name) or {}
    secs, lines = rec.get("seconds") or [], rec.get("lines") or []
    if len(secs) < EST_MIN_RUNS:
        return float(EST_DEFAULT_S), float(EST_DEFAULT_S), EST_REF_LINES, len(secs), False
    med = est_median(secs)
    return med, est_p75(secs), (est_median(lines) if len(lines) >= EST_MIN_RUNS else EST_REF_LINES), len(secs), True


def est_shared(files_a, files_b):
    """Entries of either Files list that can name a file of the other (files_overlap: globs included)."""
    return sorted({f for f in files_a if any(files_overlap(f, g) for g in files_b)}
                  | {g for g in files_b if any(files_overlap(f, g) for f in files_a)})


def phase_estimate(n, phase_text, index):
    """(row, lints) of one phase, its line printed: its minutes are the ledger's figure for its executor, scaled by its
    Size: line."""
    name = parse_executor(phase_text) or "planner"
    key = "planner" if name in ("planner", "session", "implementer") else name   # the session's own phases
    median, p75, med_lines, runs, has_ledger = est_stats(key, index)
    med_lines = med_lines or EST_REF_LINES
    size = plan_number(phase_text, "Size")
    rate = p75 if parse_word(phase_text, "Risk", ("low", "medium", "high"), "medium") == "high" else median
    minutes = math.ceil(rate * max(1.0, (size or med_lines) / med_lines) / 60
                        + (0 if key == "planner" else EST_CHECK_MIN))
    note = (f"{key}: {runs} runs, median {median / 60:.1f} min, p75 {p75 / 60:.1f} min, {med_lines:.0f} lines"
            if has_ledger else f"{key}: no ledger, EST_DEFAULT_S {EST_DEFAULT_S} s, EST_REF_LINES "
                               f"{EST_REF_LINES} lines")
    print(f"Phase {n}  {name}  ~{size if size else '?'} lines  {minutes} min  ({note})")
    waits, unknown = est_after(phase_text)
    lints = [f"Phase {n} After: {item!r} names no phase; that wait is ignored" for item in unknown]
    if size is None:
        lints.append(f"Phase {n} has no Size: line; the estimate assumes {med_lines:.0f} lines")
    elif size > 3 * med_lines:
        lints.append(f"Phase {n} (~{size} lines) is over 3x the median {med_lines:.0f} lines; split it")
    elif key != "planner" and size <= 60:
        lints.append(f"Phase {n} (~{size} lines) is tier S: 60 lines or fewer in one executor phase; merge it")
    return {"n": n, "name": name, "key": key, "ledger": has_ledger, "minutes": minutes, "waits": waits,
            "files": parse_files(phase_text), "start": None, "finish": None}, lints


def wait_lints(phases, by_num):
    """What is wrong with the plan's After: lines: a wait with no reason, on no phase, on itself or in a cycle."""
    lints = [f"Phase {p['n']} waits for Phase {w} with no reason" for p in phases for w, why in p["waits"] if not why]
    lints += [f"Phase {p['n']} After: Phase {w} is not a phase of this plan; that wait is ignored"
              for p in phases for w, _ in p["waits"] if w not in by_num]
    lints += [f"Phase {p['n']} After: waits for itself; that wait is ignored"
              for p in phases if any(w == p["n"] for w, _ in p["waits"])]
    cycles, seen = [], {}

    def walk(n, path):                           # depth first over the known waits; a wait on an open phase: a cycle
        seen[n] = "open"
        for w, _ in by_num[n]["waits"]:
            if w in by_num and w != n and seen.get(w) == "open":
                cycles.append(path[path.index(w):] + [w])
            elif w in by_num and w not in seen:
                walk(w, path + [w])
        seen[n] = "done"

    for p in phases:
        if p["n"] not in seen:
            walk(p["n"], [p["n"]])
    return lints + [f"Phases {' → '.join(str(n) for n in c)} wait on each other in a cycle; the estimate ignores the "
                    "wait that closes it" for c in cycles]


def set_times(phases, by_num):
    """Give each phase its start, the latest finish of its waits (a cycle counts as 0), and its finish."""
    def finish(p, stack=()):
        if p["finish"] is None:
            waits = [by_num[w] for w, _ in p["waits"] if w in by_num and w != p["n"] and w not in stack]
            p["start"] = max([finish(q, stack + (p["n"],)) for q in waits], default=0)
            p["finish"] = p["start"] + p["minutes"]
        return p["finish"]

    for p in phases:
        finish(p)


def shared_file_lints(phases, by_num):
    """The pairs of phases that can run at once and both list a file."""
    def before(p, stack=()):                     # every phase this one waits for, directly or through others
        out = set()
        for w, _ in p["waits"]:
            if w in by_num and w != p["n"] and w not in stack:
                out |= {w} | before(by_num[w], stack + (p["n"],))
        return out

    order, lints = {p["n"]: before(p) for p in phases}, []
    for i, a in enumerate(phases):
        for b in phases[i + 1:]:
            shared = est_shared(a["files"], b["files"])
            if shared and a["n"] not in order[b["n"]] and b["n"] not in order[a["n"]]:   # no After: orders them
                lints.append(f"Phases {a['n']} and {b['n']} can run at once and both list {', '.join(shared)}")
    return lints


def critical_path(phases, by_num):
    """The chain of phases, each waiting for the one before it, that ends at the latest finish."""
    chain = [min(phases, key=lambda p: (-p["finish"], est_order(p["n"])))]       # ties: the lower phase number
    while True:
        waits = [by_num[w] for w, _ in chain[-1]["waits"] if w in by_num]
        nxt = min(waits, key=lambda q: (-q["finish"], est_order(q["n"]))) if waits else None
        if nxt is None or nxt in chain or nxt["finish"] != chain[-1]["start"]:
            return chain[::-1]
        chain.append(nxt)


def print_lanes(phases, by_num):
    lanes = []
    for p in sorted(phases, key=lambda p: (p["start"], est_order(p["n"]))):
        waits = [by_num[w] for w, _ in p["waits"] if w in by_num and w != p["n"]]
        latest = min(waits, key=lambda q: (-q["finish"], est_order(q["n"]))) if waits else None
        lane = next((ln for ln in lanes if latest is not None and ln[-1] is latest), None)
        if lane is None:
            lanes.append([p])                    # no wait, or its latest-finishing wait closes another lane
        else:
            lane.append(p)
    for lane in lanes:
        print(" ──> ".join(f"Phase {p['n']} {p['name']} {p['minutes']} min" for p in lane))


def cmd_estimate(args):
    """--estimate: minutes per phase from the run ledger, the lanes, the critical path, the session lane and the ETA
    (stored on the plan's ticket in drift.json for the drift gate), with ESTIMATE LINT lines."""
    repo = repo_root(args.repo or os.getcwd())
    _plan, plan_rel, text = read_plan(repo, args.plan)
    print(f"ESTIMATE {plan_rel}")
    index, lints, phases = est_index(), [], []
    approved = approval_text(text)                                     # the reading the approval and the run use
    for n in dict.fromkeys(key for key, _, _ in phase_spans(approved)):
        row, found = phase_estimate(n, extract_phase(approved, n), index)
        phases.append(row)
        lints += found
    if not phases:
        print("ESTIMATE LINT: the plan has no `## Phase` heading")
        return 2
    lints += [f"no ledger reference for {key}: EST_DEFAULT_S and EST_REF_LINES assumed"
              for key in dict.fromkeys(p["key"] for p in phases if not p["ledger"])]
    by_num = {p["n"]: p for p in phases}
    lints += wait_lints(phases, by_num)
    set_times(phases, by_num)
    lints += shared_file_lints(phases, by_num)
    session = math.ceil(sum(p["minutes"] for p in phases if p["key"] == "planner")
                        + EST_CHECK_MIN * sum(1 for p in phases if p["key"] != "planner"))
    chain = critical_path(phases, by_num)
    path = sum(p["minutes"] for p in chain)
    tier = re.search(r"^Tier:\s*([SML])\b", text, re.M | re.I)
    final = EST_FINAL_MIN[tier.group(1).upper()] if tier else EST_FINAL_MIN["M"]
    eta = max(path, session) + final
    plan_eta = plan_number(text, "ETA")
    if plan_eta and abs(plan_eta - eta) > 0.25 * eta:
        lints.append(f"the plan says ETA {plan_eta} min; computed {eta} min")
    for line in lints:
        print(f"ESTIMATE LINT: {line}")
    print("PASSES")
    print_lanes(phases, by_num)
    print(f"CRITICAL PATH: {' → '.join(str(p['n']) for p in chain)} = {path} min; session lane {session} min; "
          f"final revision {final} min")
    print(f"ETA: {eta} min, lands at {time.strftime('%H:%M', time.localtime(time.time() + 60 * eta))} local")
    with drift_update(runs_root(repo)) as data:
        ticket_entry(data, repo, plan_rel, create=True)[1]["estimate"] = eta
    return 0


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
    among this ticket's commits: on the first-parent line from HEAD back to the drift base, so the PRs that a merge of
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
    (phase_states); /concord:run `all` is every phase listed as CHANGED, SUPERSEDED, FAIL or NOT RUN. Exit 11 when the
    plan on disk is not that revision (edits nobody approved yet): the states can change once it is verified."""
    repo = repo_root(args.repo or os.getcwd())
    _plan, plan_rel, text = read_plan(repo, args.plan)
    root = runs_root(repo, make=False)
    tid = ticket_id(repo, plan_rel, make=root.is_dir())[0]
    approved, rev = ticket_approved(root, tid, text)
    for number, (word, detail) in phase_states(root, approved, rev and rev["n"], plan_run_records(root, tid, plan_rel),
                                               gov=derive(root, tid) if governed(approved) or ticket_governed(root, tid, text) else None).items():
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
            out.append(f"- {_flat(note)} (run {run}: it lifted a DRIFT BLOCK, if one stood)")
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


def waiting_runs(root, records, der):
    """The runs that keep the report waiting. The report is the final record of every run of the plan: a run still open,
    or ended with no verdict, blocks it until a verdict or --abort clears the run. On a governed ticket a superseded run
    that ended without a verdict is history (listed under Superseded attempts), not a wait."""
    out = []
    for state, meta in records:
        rid = _flat(meta.get("run_id") or state.get("run_id") or "?")
        if not counted_run(root, state, meta):
            continue
        if der is not None and meta and not meta.get("verdict") and superseded(state, der):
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


def phase_row(number, records, changed, der):
    """The table cells of a phase with runs: its latest run that is not superseded (a governed ticket's superseded
    attempts are listed below the table)."""
    current = [meta for state, meta in records if der is None or not superseded(state, der)]
    last = (current or [meta for _, meta in records])[-1]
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


def phases_section(root, approved, runs, changed, der):
    lines = ["## Phases", "",
             "| Phase | Executor | Runs | Last verdict | Acceptance re-run | Revision | Candidate | Phase review |",
             "|---|---|---|---|---|---|---|---|"]
    numbers = list(dict.fromkeys(key for key, _, _ in phase_spans(approved)))
    by_phase = {}
    for state, meta in runs:
        if counted_run(root, state, meta):
            by_phase.setdefault(state.get("phase"), []).append((state, meta))
    for number in numbers + [p for p in by_phase if p not in numbers]:
        row = (phase_row(number, by_phase[number], changed, der) if by_phase.get(number) else
               [str(number), parse_executor(extract_phase(approved, number)) or "-", "0", "-", "-", "-", "-", "-"])
        lines.append("| " + " | ".join(row) + " |")
    if not numbers and not by_phase:
        lines.append("| - | - | 0 | - | - | - | - | - |")
    if der is not None:
        lines += ["", "## Superseded attempts", ""]
        lines += [f"- phase {_flat(state.get('phase'))}: run {_flat(meta.get('run_id') or state.get('run_id'))} "
                  f"(assignment {_flat(state.get('assignment'))} at instruction revision "
                  f"{state.get('instruction_rev') or 0}, superseded by "
                  f"{', '.join(der[state['assignment']]['decisions'][state.get('instruction_rev') or 0:])}): "
                  f"{_flat(meta.get('verdict') or 'no verdict')}"
                  for state, meta in runs if counted_run(root, state, meta) and superseded(state, der)] or ["none"]
    return lines


def test_lines_section(repo, base, plan_rel, approved):
    stats = test_line_deltas(repo, base, plan_rel)
    added, deleted = sum(a for a, _ in stats.values()), sum(d for _, d in stats.values())
    tests_line = next((line.strip()[len("Tests:"):].strip() for line in approved.splitlines()
                       if re.match(r"^tests:", line.strip(), re.I)), "")
    lines = ["", "## Test lines", ""]
    if stats:
        lines += ["| Test file | + | - |", "|---|---|---|"] + \
                 [f"| {_flat(p)} | {a} | {d} |" for p, (a, d) in sorted(stats.items())]
        lines.append("")
    return lines + [f"Total: +{added} -{deleted} lines; plan Tests: {tests_line or 'none'}"]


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


def time_section(runs, entry, text):
    wall = 0.0
    timed = [(s.get("started") or 0, m.get("seconds") or 0) for s, m in runs]
    if timed:
        wall = max(t + secs for t, secs in timed) - min(t for t, _ in timed)
    total = sum(secs for _, secs in timed)      # a duration that rounds to 0.0 leaves no overlap to measure
    elapsed = entry.get("elapsed") if isinstance(entry.get("elapsed"), (int, float)) else wall
    estimate = entry.get("estimate")
    eta = estimate if isinstance(estimate, (int, float)) else plan_number(text, "ETA")
    source = "computed" if isinstance(estimate, (int, float)) else "plan"
    return ["", "## Time", "",
            f"Elapsed {int(round(elapsed / 60))} min against ETA {eta:g} min ({source})" if eta
            else f"Elapsed {int(round(elapsed / 60))} min; the plan has no ETA: line",
            f"Concurrency: {total / wall:.2f}" if wall > 0 else
            "Concurrency: 1.00" if timed else "Concurrency: none (no run of the plan)"]


def cmd_report(args):
    """--report: write <runs root>/reports/REPORT_<ticket>-<ticket id>.md from recorded data (phases, the plan's Test
    plan, test lines, the newest old-test result, the routes, reviews, open items, time against the ETA, concurrency)
    and close the ticket: the drift clock stops. The phases, the Test plan and the Tests: line come from the ticket's
    current approved revision (the one the plan on disk holds, else the newest); the open questions and the ETA
    (outside the approval) from the plan on disk."""
    repo = repo_root(args.repo or os.getcwd())
    _plan, plan_rel, text = read_plan(repo, args.plan)
    root = runs_root(repo)
    ticket = re.sub(r"^PLAN_", "", Path(plan_rel).stem, flags=re.I)     # PLAN_t.md -> t
    tid = ticket_id(repo, plan_rel)[0]
    runs = plan_run_records(root, tid, plan_rel)
    approved, rev = ticket_approved(root, tid, text)
    der = derive(root, tid) if governed(approved) or ticket_governed(root, tid, text) else None
    waiting = waiting_runs(root, runs, der)
    if waiting:
        die("REFUSED: --report needs every run of the plan closed: " + "; ".join(waiting)
            + ". Record --verdict PASS|FAIL for it, or --abort an open run; nothing was written.")
    if der is not None and (why := report_governance(root, approved, rev, runs, der)):
        print(why)
        return GOVERN_REFUSED
    entry = (load_drift(root).get("tickets") or {}).get(tid) or {}
    changed = {n: detail for n, (word, detail) in phase_states(root, approved, rev and rev["n"], runs, gov=der).items()
               if word == "CHANGED"}
    judged = judged_prs(repo, root, entry.get("base"))
    accounts = phase_accounts(repo, root, runs, judged) if judged else {}
    lines = [f"# Test report: {ticket}", ""]
    lines += ["## Overrides", ""] + report_overrides(repo, root, runs, changed, accounts) + [""]
    lines += phases_section(root, approved, runs, changed, der) + coverage_section(judged, accounts)
    lines += ["", "## Test plan", ""] + (plan_section(approved, "Test plan", fences=True) or ["none in the plan"])
    lines += test_lines_section(repo, entry.get("base") or "HEAD", plan_rel, approved)
    lines += old_tests_section(root, tid) + routes_section(root, tid, plan_rel)

    legacy = [ledger_key({"plan": plan_rel})] if any(not st.get("ticket") for st, _ in runs) else []   # 3.0.x runs' ledger
    by_key = {key: [f for f in load_ledger(root, key)["findings"] if isinstance(f, dict)]
              for key in [ledger_key({"plan": plan_rel, "ticket": tid})] + legacy + [pr_key(n, s) for n, s in judged]}
    lines += review_section(by_key)
    outcomes, fixed_ids = finding_outcomes(repo, root, judged, {pr: tip for pr, (_e, _l, tip, _c) in judged.items()}, by_key)
    if outcomes:
        lines += ["", "## Finding outcomes", ""] + outcomes
    lines += open_items_section([f for findings in by_key.values() for f in findings
                                 if f.get("status") in ("open", "note") and id(f) not in fixed_ids], text)
    lines += time_section(runs, entry, text)

    out = root / "reports" / f"REPORT_{ticket}-{tid[:8]}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    with decision_lock(root):     # run registration and decisions take this lock: the final check and the close are one step
        now = plan_run_records(root, tid, plan_rel)
        der_now = derive(root, tid) if der is not None else None
        late = waiting_runs(root, now, der_now) or (
            [f"{len(now) - len(runs)} run(s) started since the scan"] if len(now) != len(runs) else [])
        if late:
            die("REFUSED: --report needs every run of the plan closed: " + "; ".join(late)
                + ". Close it (--end and --verdict, or --abort) and run --report again; nothing was written.")
        if der_now is not None and (why := report_governance(root, approved, rev, now, der_now)):
            print(why)
            return GOVERN_REFUSED
        out.write_text("\n".join(lines) + "\n")
        print(f"report: {out}")
        stopped = mark_reported(repo, plan_rel, locked=True)
    if not stopped:
        print(f"note: no gated run registered {plan_rel}; the drift clock has nothing to stop")
    return 0
