"""What happens to a reported run: the verdict, grading the checkout again and joining a fork."""
import contextlib
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from .records import read_json, run_records
from .rules import _flat, acceptance_problems, acceptance_tally, nothing_flags, phase_run_folder, run_open
from .base import (die, file_hash, fork_record, git, git_dir, load_conf, repo_root, run_git, runs_root, test_pause,
                   write_atomic)
from .plan import parse_acceptance_marked
from .tree import (beside, graded_copy, graded_state, graded_tree, in_write_scope, phase_base, phase_leftovers,
                   pins_moved, snapshot, state_problems, temporary_index, tree_paths, tree_states, TreeError,
                   trees_stored)
from .checks import (CHECK_TIMEOUT_S, acceptance_text, characterization_line, checker_hint, index_append,
                     run_acceptance, static_check, static_runner)
from .interfaces import interface_problems
from .store import checkout_reserved, decision_lock, find_run, lock_alive, lock_holders, meta_lock, write_meta
from .decisions import (GOVERN_REFUSED, credit_refusal, fork_governed_runs, fork_stale_reason, run_assignment,
                        run_stale_reason)
from .review import review_files, review_gaps_record
from .runs import phase_runs


CAUSES = ("EXECUTOR", "PLAN_GAP", "TEST_DEFECT", "FLAKY", "PROVIDER", "BLOCKED")


def second_blocked(repo, meta):
    """None, or the refusal text when this plan and phase already has a FAIL BLOCKED run."""
    if meta.get("plan") is None or meta.get("phase") is None:
        return None
    phase = meta["phase"]
    earlier = sorted((started, run_id) for started, run_id, rec in
                     phase_runs(runs_root(repo), repo, meta["plan"], phase)
                     if run_id != meta.get("run_id") and rec.get("verdict") == "FAIL"
                     and rec.get("cause") == "BLOCKED")
    if not earlier:
        return None
    return (f"second BLOCKED on phase {phase} (first: {earlier[0][1]}): the plan lacks a decision; fix the plan and record --cause PLAN_GAP")


def tree_entry_mode(ls_tree_z, f):
    """The mode in `git ls-tree -z` output for the entry whose path is exactly `f` ("" when there is none)."""
    for rec in ls_tree_z.split(b"\0"):
        meta, _, path = rec.decode("utf-8", "surrogateescape").partition("\t")
        if path == f:
            return meta.split(" ", 1)[0]
    return ""


def candidate_problems(repo, meta, run_dir):
    """What keeps a run with a start tree from PASS: it was rejected or has no candidate, a post-run command changed the
    tree, the checkout's tree is no longer the candidate (a file of a run that held the lock beside this one aside),
    a grading file no longer holds the content or the executable bit the run pinned when it started, or the checkout
    the run was made in differs from the state the run was graded in besides its tree (state_problems, against its
    state in `run_dir`; the checkout that holds the change of a fork that wt.py join removed is measured by its tree
    and the pinned grading files alone), or an executor run's phase made no change since its first attempt although
    its acceptance must fail on the untouched code (needs_change; a session PASS with no change is recorded and listed
    under the report's Overrides instead)."""
    out = []
    if meta.get("rejected"):
        out.append("the run was rejected and not graded (" + "; ".join(meta["rejected"]) + ")")
    if not meta.get("candidate"):
        return out + ["no candidate was graded"]
    if not trees_stored(repo, meta["start_tree"], phase_base(meta), meta["candidate"]):
        return out + ["the run's trees are no longer stored (git gc prunes unreferenced objects after gc.pruneExpire)"
                      + ("" if trees_stored(repo, meta["start_tree"]) else ": run the phase again")]
    if meta.get("mode") != "session" and needs_change(run_dir, meta) \
            and not review_files(repo, meta, cand=meta["candidate"]):
        lost = meta.get("phase_base_lost") or []
        out.append(f"no change: this run changed nothing, and the phase base, the start of {lost[0]}, is no longer "
                   "stored, so what the phase's earlier attempts changed cannot be graded; --force records the PASS "
                   "over that, and the report lists it under Overrides" if lost else
                   "no change: the phase changed nothing since its first attempt started, but its acceptance must fail "
                   "on the untouched code, so a pass shows only that the checks do not test the phase (TEST_DEFECT); "
                   "mark a check that guards existing behaviour (characterization)")
    for path in sorted({t["path"] for t in meta.get("grading_changed") or []}):
        hits = [t["command"] for t in meta["grading_changed"] if t["path"] == path]
        out.append(f"post-run command changed {path} ({'; '.join(f'`{c}`' for c in hits)}): the results do not "
                   "describe the candidate; a command must leave the tree and the grading files as it found them, "
                   "and a file it generates belongs in the phase's own changes or in output that .gitignore or the "
                   "`generated` setting declares")
    for problem in meta.get("interfaces_changed") or []:
        out.append(f"INTERFACE CHANGED: {problem} (the phase's `Interfaces:` signature must hold in its own `Files:`)")
    ran, skip = {t["path"] for t in meta.get("grading_changed") or []}, beside(meta)
    try:
        now = graded_tree(repo, meta)
    except TreeError as exc:
        return out + [f"the checkout's tree could not be captured ({exc})"]
    differ = [p for p in tree_paths(repo, meta["candidate"], now) if p not in ran and not skip(p)]
    if differ:
        out.append("files differ from the candidate that was graded (" + ", ".join(differ[:15])
                   + (f" and {len(differ) - 15} more" if len(differ) > 15 else "") + "): the results are stale")
    if moved := pins_moved(repo, meta):
        out.append("grading files no longer hold the content or the executable bit the run was graded with ("
                   + ", ".join(moved) + "): a run is graded by the tests it started with; after changing them, run "
                   "the phase again")
    made_here = str(meta.get("repo") or "") == str(repo)      # a fork wt.py join removed: its start state is not here
    if made_here and (moved := state_problems(repo, json.loads((run_dir / "state.json").read_text()), meta, True)):
        out.append("the checkout differs from the state the run was graded in besides its tree (" + "; ".join(moved)
                   + "): restore that state, or grade the current checkout")
    return out


def needs_change(run_dir, meta):
    """Whether the run's phase must change something: its acceptance must fail on the untouched code (`Baseline:` is
    not `pass` and a command is not marked `(characterization)`, read from the phase text the run started with)."""
    if meta.get("baseline_mode") == "pass":
        return False
    try:
        phase_text = (Path(run_dir) / "phase.md").read_text(errors="replace")
    except OSError:
        return False
    return any(not marked for _cmd, marked in parse_acceptance_marked(phase_text))


def pass_problems(repo, run_dir, meta, note):
    """What a PASS lacks, as (problems, whether it needs --note): for every acceptance command a result from after the
    run and the expected one (exit 0, or a failing test for a command marked `(fails until`: failing_test), and a graded
    candidate that the checkout still holds (candidate_problems). An expected-red command also needs --note naming the
    failing tests and why. A run recorded before 3.1.0 has no candidate: run the phase again."""
    expect = meta.get("acceptance_expect") or []
    problems = acceptance_problems(meta, meta.get("acceptance_after_rc") or [])
    problems += (candidate_problems(repo, meta, run_dir) if meta.get("start_tree") else
                 ["the run was recorded before 3.1.0 candidate grading: run the phase again (concord.py PHASE "
                  "--plan PLAN, or --begin and --end for a session run)"])
    return problems, "red" in expect[:len(meta.get("acceptance") or [])] and not (note or "").strip()


def replace_verdict(meta, verdict, cause, note, failed):
    """Write the verdict into `meta`. It replaces every field of the one before it: what a forced PASS failed
    (`failed`), the candidate a PASS names and what a PASS stood without. It keeps the acceptance results of the grade
    it judged (a later --grade replaces acceptance_after_rc, not these), and the replaced verdict itself in
    verdict_history, so the report can list it under Overrides."""
    if meta.get("verdict"):
        meta.setdefault("verdict_history", []).append({
            "verdict": meta.get("verdict"), "cause": meta.get("cause"),
            "forced": bool(meta.get("verdict_forced")), "note": meta.get("verdict_note") or "",
            "at": meta.get("verdict_at"), "candidate": meta.get("verdict_candidate"),
            "failed": meta.get("verdict_forced") or [], "unchecked": meta.get("verdict_unchecked") or []})
    meta["verdict"] = verdict
    meta["cause"] = cause
    for key in ("verdict_forced", "verdict_candidate", "verdict_unchecked"):
        meta.pop(key, None)
    if failed:
        # What failed and the owner's reason are kept apart: the note stays the owner's words (empty when none).
        meta["verdict_forced"] = failed
    meta["verdict_note"] = note
    meta["verdict_at"] = time.time()
    meta["verdict_after_rc"] = list(meta.get("acceptance_after_rc") or [])
    meta["verdict_after_nothing_ran"] = list(meta.get("acceptance_after_nothing_ran") or [])
    if verdict == "PASS" and meta.get("start_tree"):
        meta["verdict_candidate"] = meta.get("candidate")
    # A PASS no acceptance command checked, or a session PASS whose candidate is its phase base (nothing changed since
    # the phase's first attempt), is recorded and listed under the report's Overrides.
    unchecked = []
    if verdict == "PASS" and not meta.get("acceptance"):
        unchecked.append("no acceptance command")
    if verdict == "PASS" and meta.get("mode") == "session" and meta.get("start_tree") \
            and meta.get("candidate") == phase_base(meta):
        unchecked.append("no change (the graded candidate is the phase base)")
    if unchecked:
        meta["verdict_unchecked"] = unchecked


def record_tokens(repo, meta, tokens):
    """--tokens: the planner's own tokens, a number or `auto` (the session transcript since the previous verdict)."""
    if tokens.strip().lower() == "auto":
        since = last_verdict_time(runs_root(repo), meta) or meta.get("started") or 0
        sums = frontier_tokens_since(repo, since)
        if sums is None:
            print("note: --tokens auto found no session transcript for this repository; frontier tokens not recorded")
            return
        meta["frontier_tokens"] = sums["fresh"]    # Claude-session fresh tokens since the previous verdict
        meta["frontier_cache_read"] = sums["cache_read"]
        meta["frontier_subagent_tokens"] = sums["subagent_fresh"]   # fresh tokens of this session's subagents
        meta["frontier_tokens_mode"] = "auto" if sums["own"] else "estimated"
        if not sums["own"]:
            print("note: --tokens auto found no transcript of this session; it read the newest one of this checkout's "
                  "project folder, which may be another session's: the frontier tokens are estimated")
    elif tokens.strip().isdigit():
        meta["frontier_tokens"] = int(tokens)
        meta["frontier_tokens_mode"] = "manual"
    else:
        die("--tokens takes a number or 'auto'")


def record_verdict(repo, run_dir, meta_path, meta, verdict, cause=None, note=None, tokens=None, force=False):
    """Store a run's verdict: validate, apply, append to the cross-repo index and print. Returns 0, or 7 when a PASS is
    refused."""
    verdict = (verdict or "").upper()
    if verdict not in ("PASS", "FAIL"):
        die("verdict must be PASS or FAIL")
    if verdict == "PASS" and cause:
        die("--cause applies to FAIL verdicts only")
    blocked = second_blocked(repo, meta) if verdict == "FAIL" and cause == "BLOCKED" else None
    if blocked:
        die(blocked)
    # --force records a refused PASS anyway: the verdict reads PASS (forced) and the report lists what failed beside the
    # reason. The check and the write happen under the run's meta lock on meta.json as it is then (a review entry
    # recorded since the read is kept): a --grade that lands meanwhile is the grade that is judged, never one older than
    # the candidate the verdict names.
    # On a governed ticket a PASS is checked against the decisions first, then again under the decision lock held until
    # meta.json is written (with --force too): a superseded run or a held assignment earns no credit (exit 12).
    governed_pass = verdict == "PASS" and bool(run_assignment(run_dir))
    if governed_pass:
        if why := run_stale_reason(run_dir.parent, run_dir):
            print(credit_refusal(why))
            return GOVERN_REFUSED
    test_pause("verdict")
    with decision_lock(run_dir.parent) if governed_pass else contextlib.nullcontext(), meta_lock(meta_path, meta):
        if governed_pass and (why := run_stale_reason(run_dir.parent, run_dir)):
            print(credit_refusal(why))
            return GOVERN_REFUSED
        problems, needs_note = pass_problems(repo, run_dir, meta, note) if verdict == "PASS" else ([], False)
        forced = bool(problems or needs_note)
        if forced and not force:
            why = problems + (["an expected-red command needs --note naming the tests that failed and why"] if needs_note else [])
            print("REFUSED: PASS needs every acceptance result to be the expected one: " + "; ".join(why)
                  + (f". concord.py --grade {run_dir.name} grades the current files"
                     if meta.get("start_tree") and trees_stored(repo, meta["start_tree"]) else "")
                  + ". --force records the verdict anyway as PASS (forced).")
            return 7
        replace_verdict(meta, verdict, cause, note or "",
                        problems + (["expected-red command without a --note"] if needs_note else []))
        if tokens is not None:
            record_tokens(repo, meta, tokens)
        if meta.get("kind") != "pr-review":
            meta["review_gaps"] = review_gaps_record(repo, meta)
        write_meta(meta_path, meta)
    index_append({k: meta.get(k) for k in ("run_id", "repo", "executor", "model", "name", "mode", "rc",
                                           "seconds", "plan", "phase", "plan_modified", "started", "verdict",
                                           "cause", "risk", "executor_tokens", "executor_cost",
                                           "frontier_tokens", "frontier_tokens_mode", "diff_lines")}
                 | {"out_of_scope_n": len(meta.get("out_of_scope", [])), "generated_n": len(meta.get("generated", [])),
                    "deleted_n": len(meta.get("deleted", [])), "staged_n": len(meta.get("staged", [])),
                    "git_internals_n": len(meta.get("git_internals_changed", [])),
                    "verdict_note": meta["verdict_note"], "forced": forced})
    print(f"{run_dir.name}: verdict {verdict}{' (forced)' if forced else ''}" + (f" [{cause}]" if cause else "")
          + (f" ({note})" if note else "")
          + (f"  frontier tokens: {meta['frontier_tokens']} ({meta['frontier_tokens_mode']})"
             if meta.get("frontier_tokens") is not None else ""))
    if meta.get("verdict_unchecked"):
        print(f"note: PASS with {'; '.join(meta['verdict_unchecked'])}: the test report lists it under Overrides")
    if verdict == "FAIL" and not cause:
        print("note: add --cause EXECUTOR|PLAN_GAP|TEST_DEFECT|FLAKY|PROVIDER|BLOCKED: only EXECUTOR counts as an "
              "attempt")
        after = meta.get("acceptance_after_rc") or []
        if after and not acceptance_problems(meta, after):
            print("note: all acceptance commands passed after the run (one marked `(fails until` as a failing test) but "
                  "you failed it: the tests did not enforce the requirement, so the cause is usually TEST_DEFECT (or "
                  "PLAN_GAP), not EXECUTOR")
    return 0


def cmd_verdict(args):
    run_id, verdict = args.verdict
    repo = repo_root(args.repo or os.getcwd())
    run_dir = find_run(repo, run_id, want="reported")
    meta_path = run_dir / "meta.json"
    meta = json.loads(meta_path.read_text())
    if verdict.upper() == "PASS":
        # A run id resolves from the runs root shared by every checkout; PASS measures a checkout, so it must be the
        # one the run was made in. FAIL measures nothing and works from any checkout.
        # A fork joined and removed (wt.py join) no longer exists: its changes live in the ticket checkout, which
        # is then the one to measure.
        made_in = Path(str(meta.get("repo") or ""))
        if made_in.is_dir() and made_in.resolve() != repo.resolve():
            die(f"{run_dir.name} was made in {made_in.resolve()}, not in {repo.resolve()}; "
                f"pass --repo {made_in.resolve()} so PASS measures the run's checkout")
    return record_verdict(repo, run_dir, meta_path, meta, verdict, cause=args.cause, note=args.note,
                          tokens=args.tokens, force=args.force)


def fork_open_runs(repo, since):
    """The runs of the checkout `repo` started since `since` that run_open calls open, and the run of each live holder
    of the checkout's lock. The caller holds the lock's mutex (wt.py join does), so no run starts or ends while this
    reads."""
    out = [run.name for run, st in run_records(runs_root(repo), "state.json")
           if st.get("repo") == str(repo) and (st.get("started") or 0) >= since and run_open(run)]
    return out + [h["run"] for h in lock_holders(git_dir(repo) / "concord.lock")
                  if lock_alive(h) and h.get("run") and h["run"] not in out]


def joined_result(fork, dest, meta, matched):
    """Join a fork that matches the candidate of its PASS run (`meta`) into `dest`, the checkout it joins, when the
    joined result is graded (wt.py join holds the Concord lock mutex of both). The joined result is the patch from the
    fork's snapshot to the candidate (the plans left out, as the tree leaves them out) applied to the tree of `dest` as
    it is now. It is graded when it is not the candidate itself: the run's acceptance commands run on a grading copy of
    it and must give the expected results. Either way, `dest` must hold the grading files the tree does not hold as the
    run pinned them, it must still be the tree the joined result was built on when the patch is applied to it, and its
    tree must be the joined result after that. Prints the outcome and, once the patch is applied, an `applied: <files>`
    line. Exit 0, or 1: nothing is applied unless that line is printed."""
    snapshot, cand, run_id = fork_record(fork).get("snapshot"), meta["verdict_candidate"], meta["run_id"]
    if not snapshot:
        die(f"the fork {fork.name} has no .wt-fork snapshot: it was made by wt.py before 3.0")
    res = run_git(["diff", "--binary", "--no-renames", snapshot, cand, "--", ".", ":(exclude,glob)PLAN_*.md"], fork,
                  text=False)
    if res.returncode != 0:
        die(f"cannot diff the fork's snapshot against the candidate: {res.stderr.decode(errors='replace').strip()}")
    patch = git_dir(fork) / "wt-join.patch"
    patch.write_bytes(res.stdout)
    if moved := pins_moved(dest, meta):
        print(f"grading files in {dest} do not hold the content or the executable bit that run {run_id} was graded "
              f"with ({', '.join(moved)}): its grade does not carry over; a run is graded by the tests it started with")
        return 1
    try:
        base = graded_tree(dest, meta)
    except TreeError as exc:
        die(f"cannot capture the tree of {dest}: {exc}")
    try:
        with temporary_index(dest) as run:
            run("read-tree", base)
            run("apply", "--cached", "--binary", "-", stdin=res.stdout)
            joined = run("write-tree").strip()
    except TreeError as exc:
        print(f"the fork's change does not apply to {dest} as it is now: {exc}")
        return 1
    if joined != cand:
        run_dir = runs_root(fork) / run_id
        st = json.loads((run_dir / "state.json").read_text())
        try:
            with graded_copy(dest, run_dir, meta, joined) as (work, watch):
                results = run_acceptance(work, meta.get("acceptance") or [], st.get("check_timeout", CHECK_TIMEOUT_S),
                                         watch)
                changed = watch.changed
        except TreeError as exc:
            die(f"cannot grade a copy of the joined result: {exc}")
        problems = (acceptance_problems(meta, [r for _, r, _ in results], nothing_flags(results))
                    + [f"post-run command changed {t['path']} (`{t['command']}`)" for t in changed])
        where = f"the joined result (the fork's change on {dest} as it is now)"
        if problems:
            print(f"{where} fails the acceptance of run {run_id}: " + "; ".join(problems))
            return 1
        matched = f"graded: {where} passes the acceptance of run {run_id} ({len(results)} command(s))"
    # The checked result holds only while `dest` is the tree it was built on: a file changed meanwhile, by hand or by a
    # command outside Concord, would join an unchecked result.
    try:
        now = graded_tree(dest, meta)
    except TreeError as exc:
        die(f"cannot capture the tree of {dest}: {exc}")
    drift = (tree_paths(dest, base, now) if now != base else []) + pins_moved(dest, meta)
    if drift:
        print(f"{dest} changed during the join ({', '.join(drift[:15])}"
              + (f" and {len(drift) - 15} more" if len(drift) > 15 else "")
              + "): the result that was checked is not the one that would be joined; run join again")
        return 1
    names = []
    if res.stdout.strip():
        names = [rec.split("\t", 2)[2] for rec in git(fork, "apply", "--numstat", "-z", str(patch)).split("\0") if rec]
        step = run_git(["apply", "--binary", "-"], dest, text=False, stdin=res.stdout)
        if step.returncode != 0:
            print(f"the fork's change does not apply to {dest}: {step.stderr.decode(errors='replace').strip()}")
            return 1
    applied = f"applied: {', '.join(names) or 'nothing'}"
    try:
        after = graded_tree(dest, meta)
        differ = tree_paths(dest, joined, after) if after != joined else []
    except TreeError as exc:
        differ = [f"(the tree could not be captured: {exc})"]
    if differ:
        print(f"{dest} with the fork's change applied is not the joined result that was checked ("
              + ", ".join(differ[:15]) + f"): the change is applied but not graded; review {dest}\n{applied}")
        return 1
    print(f"{matched}\n{applied}")
    return 0


def cmd_fork_graded(args):
    """--fork-graded (wt.py join, holding the lock mutex of the fork and of --dest): exit 4 while the fork has an open
    run (fork_open_runs) or --dest has a live holder of its lock (an executor run, or a session run neither ended nor
    aborted). Otherwise whether the fork is the candidate of its newest PASS run, under that run's rule: exit 0 for a
    match, 1 for no run or runs without a matching PASS candidate (an ungraded fork: wt.py join refuses it unless
    --ungraded). With --dest and without --ungraded, a match is joined
    as joined_result decides. The fork's runs are those recorded in it since wt.py made it (a fork path is used again
    after a join)."""
    repo = repo_root(args.repo or os.getcwd())
    try:
        since = (git_dir(repo) / ".wt-fork").stat().st_mtime
    except OSError:
        since = 0
    if unfinished := fork_open_runs(repo, since):
        print(f"the fork {repo.name} has a run that is not finished ({', '.join(unfinished)}): end it with "
              "`concord.py --end RUN` or abort it with `concord.py --abort RUN` in the fork first")
        return 4
    dest = Path(args.dest).resolve() if args.dest else None
    busy = [h["run"] for h in (lock_holders(git_dir(dest) / "concord.lock") if dest else [])
            if lock_alive(h) and h.get("run")]
    if busy:
        print(f"{dest} has an open run ({', '.join(busy)}): a join would change its files under it; end it with "
              "`concord.py --end RUN` or abort it with `concord.py --abort RUN` there first")
        return 4
    # The apply fence (a governed ticket): stale work joins nothing, with or without --ungraded (exit 12); checked
    # here, and again under the decision lock held until the graded change is applied.
    governed_fork = bool(fork_governed_runs(repo, since))
    if governed_fork and (why := fork_stale_reason(repo, since)):
        print(why)
        return GOVERN_REFUSED
    runs = [m for _run, m in run_records(runs_root(repo))
            if m.get("repo") == str(repo) and (m.get("started") or 0) >= since]
    if not runs:
        print("no Concord run graded this fork")
        return 1
    passed = [m for m in runs if m.get("verdict") == "PASS" and m.get("verdict_candidate")]
    if not passed:
        print(f"the fork {repo.name} has Concord runs but none passed with a graded candidate: grade it with "
              f"`concord.py --grade RUN --repo {repo}` and record PASS there (a run recorded before 3.1.0 runs again)")
        return 1
    newest = max(passed, key=lambda m: m.get("verdict_at") or 0)
    try:
        tree = graded_tree(repo, newest)
    except TreeError as exc:
        die(f"cannot capture the fork's tree: {exc}")
    if tree == newest["verdict_candidate"]:
        matched = (f"graded: the fork matches the candidate of run {newest['run_id']} (PASS"
                   + (", forced)" if newest.get("verdict_forced") else ")"))
        if dest and not args.ungraded:
            if not governed_fork:
                return joined_result(repo, dest, newest, matched)
            if why := fork_stale_reason(repo, since, joined=newest["run_id"]):
                print(why)
                return GOVERN_REFUSED
            test_pause("join")
            with decision_lock(runs_root(repo)):
                if why := fork_stale_reason(repo, since, joined=newest["run_id"]):
                    print(why)
                    return GOVERN_REFUSED
                return joined_result(repo, dest, newest, matched)
        print(matched)
        return 0
    res = run_git(["diff-tree", "-r", "--name-only", "-z", newest["verdict_candidate"], tree], repo)
    differ = ", ".join([p for p in res.stdout.split("\0") if p][:15]) if res.returncode == 0 else \
        "files not known (the candidate's tree is no longer stored)"
    print(f"the fork {repo.name} no longer matches the candidate of its newest PASS run {newest['run_id']} ({differ}): "
          f"grade the current files with `concord.py --grade {newest['run_id']} --repo {repo}` and record PASS there")
    return 1


def cmd_grade(args):
    """--grade under this checkout's whole lock (checkout_reserved): no run writes while grade_checkout captures the
    checkout and records the grade, and two grades never interleave."""
    with checkout_reserved(repo_root(args.repo or os.getcwd()), f"--grade {args.grade}"):
        return grade_checkout(args)


def print_grade(run_dir, meta, results, changed, check_lines):
    """The grade: the candidate, each acceptance result, the lines of the other checks and the next step."""
    print(f"GRADED {run_dir.name}: candidate {meta['candidate'][:12]}; acceptance after run: "
          f"{acceptance_tally(meta, [r for _, r, _ in results], nothing_flags(results))[1]}")
    for c, r, _out in results:
        print(f"  exit {r}: {c}")
    for line in filter(None, check_lines):
        print(line)
    if changed:
        print("POST-RUN COMMAND CHANGED THE TREE: " + "; ".join(f"{t['path']} by `{t['command']}`" for t in changed)
              + " (PASS is refused until a grade leaves the tree and the grading files as it found them)")
    if meta.get("verdict"):
        print(f"note: the recorded verdict {meta['verdict']} stays, for candidate "
              f"{str(meta.get('verdict_candidate') or '?')[:12]}")
    print(f"next: concord.py --verdict {run_dir.name} PASS|FAIL")


def grade_checkout(args):
    """Grade the current checkout for a reported run that has a start tree: refuse when the run wrote through a linked
    folder, the tree differs from the start tree outside the run's write scope, the checkout differs from the run's
    start state in a way that rejects a run (state_problems: HEAD, the branch, the index, git internals, the files
    outside the checkout, the plan of a run that may not write it, permission bits outside the write scope), or an
    ignored file that rejected the run (no tree holds it) differs from the start, else take it as the new candidate,
    record the plan and the state in the write scope that a verdict holds it to (graded_state), and run the run's
    recorded acceptance commands on it, watching the tree after each one. The earlier acceptance.after.txt is kept as
    acceptance.after-<k>.txt. A recorded verdict stays, with the candidate it was given for."""
    repo = repo_root(args.repo or os.getcwd())
    run_dir = find_run(repo, args.grade, want="reported")
    meta_path = run_dir / "meta.json"
    meta = json.loads(meta_path.read_text())
    if str(meta.get("repo") or "") != str(repo):
        die(f"{run_dir.name} was recorded in {meta.get('repo') or 'an unknown checkout'}, not in {repo}; run --grade there")
    if not meta.get("start_tree"):
        die(f"{run_dir.name} predates 3.1.0 candidate grading: run the phase again")
    if why := run_stale_reason(run_dir.parent, run_dir):
        print(credit_refusal(why))
        return GOVERN_REFUSED
    if linked := [r for r in meta.get("rejected") or [] if "linked folder" in r]:
        die(f"{run_dir.name} wrote through a linked folder ({'; '.join(linked)}), which --grade cannot check again: "
            "restore it, then run the phase again", code=7)
    st = json.loads((run_dir / "state.json").read_text())
    if not trees_stored(repo, meta["start_tree"]):
        die(f"the start tree of {run_dir.name} is no longer stored (git gc prunes unreferenced objects after "
            "gc.pruneExpire): run the phase again", code=7)
    try:
        current = graded_tree(repo, meta)
    except TreeError as exc:
        die(f"cannot capture the checkout's tree: {exc}", code=7)
    source = [p for p in tree_paths(repo, meta["start_tree"], current) if not in_write_scope(meta, p)]
    if trees_stored(repo, phase_base(meta)):          # what the phase's earlier attempts left outside the scope
        source += phase_leftovers(repo, meta, current, meta.get("concurrent_files") or [])
    if source:
        graders = [p for p in source if p in (meta.get("grading_files") or [])]
        die(f"the checkout differs from the run's start outside its write scope ({', '.join(meta['files']) or 'none'}): "
            + ", ".join(source) + "; restore or clean up, then grade again"
            + (f" ({', '.join(graders)}: a run is graded by the tests it started with; after changing them, run the "
               "phase again)" if graders else ""), code=7)
    if moved := state_problems(repo, st, meta):
        die("the checkout differs from the run's start besides its files: " + "; ".join(moved)
            + "; restore that state, then grade again", code=7)
    pre, post = st["pre"], snapshot(repo, st["track_ignored"])
    plan_now, graded = file_hash(repo / st["plan"]), graded_state(repo, st, post)
    stray = meta.get("out_of_scope", []) + [d for d in meta.get("deleted", []) if not in_write_scope(meta, d)]
    ignored = [p for p in stray if "!!" in (pre.get(p, [""])[0], post.get(p, [""])[0]) and pre.get(p) != post.get(p)]
    if ignored:
        die("ignored files the run changed outside its write scope differ from the start: " + ", ".join(ignored)
            + "; delete the ones the run created; one it changed or deleted means running the phase again", code=7)
    # The static checks finish runs: on the files the candidate changed against the start tree, findings new against
    # the start tree's (static_pre).
    checked = [p for p in tree_paths(repo, meta["start_tree"], current) if (repo / p).is_file()] \
        if st.get("static_on") else []
    runner = static_runner(repo, checked, load_conf()) if checked else None
    static_line, static_new, timeout_s = "", {}, st.get("check_timeout", CHECK_TIMEOUT_S)
    follow = st.get("follow_through") or []
    own = [f for f in st["files"] if f not in follow]
    interfaces = []
    try:
        with graded_copy(repo, run_dir, meta, current) as (work, watch):
            if runner:
                static_line, static_new = static_check(work, st, checked, runner, timeout_s, watch)
            char_line = characterization_line(run_dir, st, work, watch) if st.get("characterize") else None
            if st.get("interfaces"):
                interfaces = interface_problems(work, own, st["interfaces"])
            results = run_acceptance(work, meta.get("acceptance") or [], timeout_s, watch)
            changed = watch.changed
        states = tree_states(repo, meta["start_tree"], current)      # the PR gate attributes this candidate to the run
    except TreeError as exc:
        die(f"cannot grade a copy of the checkout's tree: {exc}", code=7)
    static_line = checker_hint(static_line, checked)
    interfaces_changed = [p for p in interfaces if not p.endswith(": not found")]
    # the results file and meta.json change together, as one grade; a governed run's decisions are checked again under
    # the decision lock held until both are written
    with decision_lock(run_dir.parent) if run_assignment(run_dir) else contextlib.nullcontext(), \
            meta_lock(meta_path, meta):
        if why := run_stale_reason(run_dir.parent, run_dir):
            print(credit_refusal(why))
            return GOVERN_REFUSED
        meta.update(candidate=current, acceptance_after_rc=[r for _, r, _ in results], grading_changed=changed,
                    acceptance_after_nothing_ran=nothing_flags(results), interfaces_changed=interfaces_changed,
                    rejected=[], static_new=static_new, plan_hash_after=plan_now,
                    plan_modified=plan_now != st["plan_hash"], **graded,
                    **({"characterization": char_line} if char_line else {}))
        meta.setdefault("graded", []).append({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                              "candidate": current, "states": states})
        write_meta(meta_path, meta)         # the record first; the readable results file follows it
        after = run_dir / "acceptance.after.txt"
        if after.exists():
            after.rename(run_dir / f"acceptance.after-{len(list(run_dir.glob('acceptance.after-*.txt'))) + 1}.txt")
        write_atomic(after, acceptance_text(results))
    print_grade(run_dir, meta, results, changed, (static_line, char_line))
    return 0


def unreadable_runs(root):
    """Names of the run folders whose state.json cannot be read and that have no report: a run that is still
    starting or was torn, which the report treats as open (its plan is unknown, so it blocks every plan)."""
    return [_flat(p.parent.name) for p in sorted(root.glob("*/state.json"))
            if phase_run_folder(p.parent.name) and read_json(p) is None
            and not (p.with_name("report.md").exists() or p.with_name("aborted").exists())]


def last_verdict_time(root, meta):
    """Newest verdict_at among earlier reported runs of the same plan, so consecutive phases tile the session."""
    times = [m.get("verdict_at") for _run, m in run_records(root)
             if m.get("run_id") != meta.get("run_id") and m.get("plan") == meta.get("plan")]
    return max((t for t in times if t and t <= time.time()), default=None)


def frontier_tokens_since(repo, since):
    """Token sums recorded since `since` (epoch seconds) in this session's transcript (by CLAUDE_CODE_SESSION_ID),
    else the newest transcript of the repository's project directory; None without a transcript.
    Returns {own, input, cache_write, cache_read, output, fresh, subagent_fresh}; own: whether it is this session's own
    transcript (the newest one may be another session's); fresh = input + cache writes + output;
    subagent_fresh = the same fresh sum over this session's subagent transcripts (<projects>/*/<sid>/subagents/*.jsonl)."""
    projects = Path("~/.claude/projects").expanduser()
    # This session's own transcript when Claude Code tells us the id (CLAUDE_CODE_SESSION_ID is set for Bash runs);
    # otherwise the newest transcript of the repository's project directory (a concurrent session may own it).
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID", "").strip()
    files = sorted(projects.glob(f"*/{sid}.jsonl"), key=lambda p: p.stat().st_mtime) if sid else []
    own = bool(files)
    if not files:
        proj = projects / re.sub(r"[^A-Za-z0-9]", "-", str(repo))
        files = sorted(proj.glob("*.jsonl"), key=lambda p: p.stat().st_mtime) if proj.is_dir() else []
    if not files:
        return None
    keys = {"input": "input_tokens", "cache_write": "cache_creation_input_tokens",
            "cache_read": "cache_read_input_tokens", "output": "output_tokens"}

    def accumulate(path, into):
        with open(path, "rb") as fh:
            for raw in fh:
                if b'"usage"' not in raw:
                    continue
                try:
                    rec = json.loads(raw)
                    ts = datetime.fromisoformat(rec["timestamp"].replace("Z", "+00:00")).timestamp()
                except (ValueError, KeyError, TypeError):
                    continue
                if ts < since:
                    continue
                usage = (rec.get("message") or {}).get("usage") or {}
                for k, field in keys.items():
                    into[k] += int(usage.get(field) or 0)

    sums = {k: 0 for k in keys}
    accumulate(files[-1], sums)
    sums["fresh"] = sums["input"] + sums["cache_write"] + sums["output"]   # cache reads excluded: comparable to exec tok
    sub = {k: 0 for k in keys}
    for sp in (sorted(projects.glob(f"*/{sid}/subagents/*.jsonl")) if sid else []):
        accumulate(sp, sub)
    sums["subagent_fresh"] = sub["input"] + sub["cache_write"] + sub["output"]
    return {**sums, "own": own}
