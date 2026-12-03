"""A run from start to finish: the start state, the launch, the report and meta.json, and the commands that start, end
and abort one."""
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .plan import (acceptance_tails, approval_text, clean_executor_name, current_revision, field_names, governed,
                   parse_acceptance, parse_acceptance_marked, parse_backticked, parse_executor, parse_files,
                   parse_notes_pointers, parse_scope, parse_word, phase_spans, plan_number, test_plan_files, text_hash)
from .rules import RESOURCE_RC, acceptance_problems, baseline_failing, nothing_ran, red_result
from .base import (CONF, HERE, NOTES_DIR, branch_of, conf_flag, die, extract_phase, file_hash, file_identity,
                   file_mode, fork_origin, git, load_models, load_plan_phase, plan_text, repo_name, repo_root,
                   runs_root, test_pause, ticket_id, write_text_atomic)
from .executors import (ANSI, SESSION_EXECUTORS, billing, build_command, executor_blocked, executor_tokens, guard,
                        norm, opencode_tool_calls, opencode_usage, parse_wall, pi_usage, provider_refusals, redact_cmd,
                        resolve_bin, resolve_target, run_process, tail, try_resolve, usage_line)
from .tree import (GENERATED_GLOBS, capture_tree, changed_keys, changed_since, compare, edit_patterns, expand_scope,
                   generated_globs, git_internals, graded_state, graded_tree, grading_copy, in_scope, in_write_scope,
                   index_changes, index_entries, leaves_checkout, line_count, linked_targets, mode_changes,
                   outside_files, pin_grading_inputs, snapshot, split_out_of_scope, tracked_modes, tree_numstat,
                   tree_paths, TreeError)
from .checks import (CHECK_TIMEOUT_S, characterize, index_append, post_run_checks, run_check, static_findings,
                     static_runner)
from .store import (acquire_lock, decision_lock, find_run, latest_run, load_drift, lock_file, lock_guard, lock_shared,
                    new_run_dir, release_lock, stop_executor, write_holders, write_meta, write_state)
from .gates import (acceptance_lint, closed_refusal, notes_pointer_text, plan_gates, record_found_notes, repo_cases,
                    repo_notes, ticket_notes, write_plan_read)
from .decisions import (GOVERN_OPT_IN, GOVERN_REFUSED, govern_fields, govern_moved, govern_start, governance_block,
                        identity_fields, launched, record_relayed, run_extra, ticket_governed)
from .review import prose_line


CONTRACT = HERE / "CONTRACT.md"
GUARDS_NOTE = ("guards: the contract and bash deny rules are advisory; the write scope is enforced only on OpenCode "
               "(edit/write/patch tools, not shell redirection); the backup is the real safety net")
FAILS_UNTIL = re.compile(r"\(fails until")


def acceptance_list(repo, plan_text, files):
    """The acceptance files of a run: the plan's Test plan Home paths minus the paths the phase's Files: lists (a
    file the phase may change does not grade it), plus the repository notes' `Cases:` file, which stays even when
    Files: lists it (only the session changes it, the KB step)."""
    out = [p for p in test_plan_files(plan_text) if not in_scope(p, files)]   # membership; lock overlap is wider
    cases = repo_cases(repo)
    if cases and cases not in out:
        out.append(cases)
    return out


def start_state(run_dir, repo, plan, plan_rel, phase, phase_text, who, mode, track_ignored, notes,
                executor="", model="", name="", conf=None, do_baseline=True, *, revision, extra=None):
    """Refuse a declared path that leaves the checkout, back up in-scope files, record plan hash, take the start tree,
    pin the grading files and take the start state (the snapshot, permission bits, index, HEAD, branch, git internals
    and outside files), then run the baseline (red run), characterization and static checks on a grading copy of the
    start tree, so what they change in the checkout counts as the run's change."""
    conf = conf or {}
    own, follow = parse_scope(phase_text)
    files = own + follow
    grading = acceptance_list(repo, plan_text(plan), own)
    if outside := [p for p in files + grading if leaves_checkout(p)]:
        die("a path the plan declares must stay inside the checkout (relative, with no `..` part): " + ", ".join(outside))
    acceptance = parse_acceptance(phase_text)
    risk = parse_word(phase_text, "Risk", ("low", "medium", "high"), "medium")
    baseline_mode = parse_word(phase_text, "Baseline", ("fail", "pass", "skip"), "fail")
    char_cmds = parse_backticked(phase_text, "Characterize")
    timeout_s = parse_wall(conf.get("check_timeout") or f"{CHECK_TIMEOUT_S}s")
    if not files:
        notes.append("phase has no parsable `Files:` list; every change will count as out of scope")
    backup = run_dir / "backup"
    to_back_up, cap_note = expand_scope(repo, files)
    if cap_note:
        notes.append(cap_note)
    backup_hashes, start_kinds, start_exec, backup_links = {}, {}, {}, {}
    for f in to_back_up:
        start_kinds[f], start_exec[f] = file_identity(repo / f)[:2]
        dst = backup / f
        dst.parent.mkdir(parents=True, exist_ok=True)
        if (repo / f).is_symlink():
            backup_links[f] = os.readlink(repo / f)      # --restore writes the link again from this text
        shutil.copy2(repo / f, dst, follow_symlinks=False)  # a link is backed up as the link, never its target's bytes
        backup_hashes[f] = file_identity(dst)[2]         # a file's content hash, a link's target-text hash
    (run_dir / "plan.snapshot.md").write_text(revision["text"] + "\n")     # the verified approved text (plan_gates)
    (run_dir / "phase.md").write_text(phase_text + "\n")
    # The start tree, the pinned grading files and the start state are taken first; the red run, the characterization
    # and the static checks then run on a grading copy of that tree, and a change they make in the checkout (a command
    # that writes through an absolute path or the shared git metadata) is a change of the run.
    keep = sorted(set(to_back_up) | set(grading))           # in-scope files and graders stay in the tree, build-named or not
    try:
        start_tree = capture_tree(repo, tuple(generated_globs(conf)), frozenset(keep))
    except TreeError as exc:
        die(f"cannot capture the checkout's tree before the run: {exc}")
    pins, pin_execs = pin_grading_inputs(repo, run_dir, grading, start_tree)
    start = {"head_before": git(repo, "rev-parse", "HEAD").strip(), "branch_before": branch_of(repo),
             "index_before": index_entries(repo), "git_internals": git_internals(repo), "outside": outside_files(repo),
             "pre": snapshot(repo, track_ignored), "modes_before": tracked_modes(repo)}
    static_on = conf_flag(conf, "static_checks", True)
    runner = static_runner(repo, to_back_up, conf) if static_on else None
    red_run = bool(do_baseline and baseline_mode != "skip" and acceptance and conf_flag(conf, "baseline", True))
    red_skipped = "" if red_run or not acceptance else ("--no-baseline" if not do_baseline else
                                                        "Baseline: skip" if baseline_mode == "skip" else
                                                        "baseline = no (executors.conf)")
    baseline, static_pre = [], {}
    if red_run or char_cmds or runner:                    # a copy only when something runs in it
        try:
            with grading_copy(repo, start_tree, run_dir, pins) as work:
                for c in acceptance if red_run else []:
                    rc, out = run_check(c, work, timeout_s)
                    baseline.append({"cmd": c, "rc": rc, "nothing_ran": nothing_ran(c, rc, out),
                                     "tail": "\n".join(out.strip().splitlines()[-12:])})
                if char_cmds:
                    (run_dir / "characterize.before.txt").write_text(characterize(char_cmds, work, timeout_s))
                if runner:
                    try:
                        static_pre = static_findings(work, to_back_up, runner, timeout_s)
                    except (subprocess.TimeoutExpired, OSError) as exc:
                        notes.append(f"static checks skipped before the run ({exc.__class__.__name__})")
        except TreeError as exc:
            die(f"cannot make a grading copy of the start tree: {exc}")
    if red_run:
        (run_dir / "baseline.txt").write_text(
            "\n\n".join(f"$ {b['cmd']}\n[exit {b['rc']}]\n{b['tail']}" for b in baseline) + "\n")
    # Per-command red run (D1): an unmarked acceptance command that already passes before an implementing change
    # makes the dispatcher refuse (done in cmd_run, exit 6); a marked command that fails before the change is only
    # noted. An unmarked command that times out, cannot run, ends by a signal other than an abort (failing_test) or
    # shows that nothing ran (nothing_ran) is no red result: the report and the start line say so. `Baseline: pass` and
    # `skip` are unchanged.
    marks = [marked for _, marked in parse_acceptance_marked(phase_text)]
    green_unmarked, char_failed, not_red = [], [], []
    if baseline_mode == "fail":
        for i, b in enumerate(baseline):
            marked = marks[i] if i < len(marks) else False
            if b["rc"] == 0 and not marked:
                green_unmarked.append(b["cmd"])
            elif b["rc"] != 0 and marked:
                char_failed.append(b["cmd"])
            elif not marked and not red_result(b["rc"], b.get("nothing_ran")):
                not_red.append(f"{b['cmd']} (exit {b['rc']}" + (", nothing ran)" if b.get("nothing_ran") else ")"))
    if char_failed:
        notes.append("characterization command failed before the change: " + "; ".join(char_failed))
    expect = ["red" if FAILS_UNTIL.search(tail) else "green" for _cmd, tail in acceptance_tails(phase_text)]
    origin_branch, origin_head = fork_origin(repo)
    state = {
        "run_id": run_dir.name, "repo": str(repo), "plan": plan_rel, "plan_hash": text_hash(plan_text(plan)),
        "ticket": revision["ticket"], "revision": revision["n"], "revision_hash": revision["hash"],
        "acceptance_expect": expect, "no_baseline": not do_baseline, "backup_hashes": backup_hashes,
        "start_kinds": start_kinds, "start_exec": start_exec, "backup_links": backup_links,
        "phase": phase, "who": who, "executor": executor, "model": model, "name": name, "mode": mode,
        "files": files, "follow_through": follow, "acceptance": acceptance, "grading_files": grading,
        "grading_inputs": pins,
        "grading_inputs_exec": pin_execs,
        "backed_up": to_back_up, "notes": notes,
        "risk": risk, "baseline_mode": baseline_mode, "baseline": baseline,
        "baseline_green_unmarked": green_unmarked,
        "baseline_not_red": not_red, "red_run_skipped": red_skipped,
        "characterize": char_cmds, "check_timeout": timeout_s,
        "pid": os.getpid(), "track_ignored": track_ignored, **start,
        "origin_branch": origin_branch, "origin_head": origin_head,
        "generated_globs": list(generated_globs(conf)), "static_on": static_on, "static_pre": static_pre,
        **(extra or {}),
        "started": time.time(), "start_tree": start_tree, "tree_keep": keep,
    }
    write_state(run_dir, state)
    return state


def finish_run(run_dir, rc, secs=None, st=None):
    """Snapshot after the run and write report.md + meta.json. Returns the report text. An executor run passes its
    start state from memory, so the executor cannot rewrite the hashes that grade it; that state is written back to
    state.json, which --grade reads."""
    if st is not None:
        write_state(run_dir, st)
    st = st if st is not None else json.loads((run_dir / "state.json").read_text())
    repo = Path(st["repo"])
    plan = repo / st["plan"]
    files, pre = st["files"], st["pre"]
    secs = secs if secs is not None else time.time() - st["started"]
    post = snapshot(repo, st["track_ignored"])
    head_after = git(repo, "rev-parse", "HEAD").strip()
    branch_after = branch_of(repo)
    plan_modified = file_hash(plan) != st["plan_hash"]
    # D4: an executor's `FOUND: path:line fact` lines reach this plan's notes file, once each, for later tasks.
    record_found_notes(repo, st.get("plan"), run_dir / "output.log")

    changed, created, deleted = compare(pre, post, repo)
    changed = sorted(set(changed) | (set(mode_changes(repo, st.get("modes_before"))) - set(created) - set(deleted)))
    # The Files of a run that held the lock beside this one: its changes are that run's work, not this run's, so
    # they leave DELETED, the diff size, diff_lines and OUT OF SCOPE alike.
    concurrent = lock_shared(repo, st["run_id"])
    changed, created, deleted = ([p for p in group if in_scope(p, files) or not in_scope(p, concurrent)]
                                 for group in (changed, created, deleted))
    # The write scope is the phase's Files: and Follow-through: (a planner session run also writes the plan and the
    # grading files, the tests that grade the phase): a change outside it, like the other changes listed below, rejects
    # the run.
    touched = changed + created
    scope_in = [p for p in touched if in_write_scope(st, p)]
    scope_out = [p for p in touched if not in_write_scope(st, p)]
    # Build and cache output by one rule on both sides of the run (the snapshot before and after it): a cache file the
    # run deleted counts no more than one it created or rewrote, so it leaves DELETED for the generated line.
    globs = tuple(st.get("generated_globs") or GENERATED_GLOBS)
    source_oos, generated = split_out_of_scope(scope_out, post, globs, pre)
    gone_oos, gone_generated = split_out_of_scope([p for p in deleted if not in_write_scope(st, p)], post, globs, pre)
    deleted = [p for p in deleted if p not in gone_generated]
    generated = sorted(generated + gone_generated)
    staged_new = index_changes(repo, st)
    internals_changed = changed_keys(st.get("git_internals") or {}, git_internals(repo))
    # Changes outside the checkout the snapshot sees: Concord, the Claude/OpenCode config, the main checkout's
    # rule files and the folders wt.py linked into this worktree (which writes go straight through). A state
    # written before this feature has no stored hashes: skip the comparison rather than report every file new.
    outside_changed = changed_keys(st["outside"], outside_files(repo)) if "outside" in st else []
    for rel, target in linked_targets(repo):
        hits = changed_since(target, st["started"])
        capped = any(h.startswith("... (scan capped") for h in hits)   # the marker is not a path
        paths = [h for h in hits if not h.startswith("... (scan capped")]
        outside_changed += [f"{rel}/{h} (linked folder)" for h in paths[:20]]
        if len(paths) > 20:
            outside_changed.append(f"{rel}/... ({len(paths) - 20} more, linked folder)")
        if capped:
            outside_changed.append(f"{rel}/ (linked folder: scan capped, rest not checked)")

    # Rejection: a run that changed anything outside its write scope is not graded. No post-run command runs for it
    # and it has no candidate, so PASS is impossible until the planner restores or cleans up and runs --grade. The
    # plan counts even where no snapshot sees it (an ignored plan with ignored files untracked).
    rejected = ([f"{p} (out of scope)" for p in source_oos]
                + [f"{p} (deleted)" for p in gone_oos]
                + ([f"{st['plan']} (plan modified)"] if plan_modified and not in_write_scope(st, st["plan"])
                   and st["plan"] not in source_oos else [])
                + [f"{p} (staged)" for p in staged_new]
                + [f"{x} (git internals)" for x in internals_changed]
                + [f"{x} (outside the checkout)" for x in outside_changed]
                + ([f"HEAD moved {st['head_before'][:10]} -> {head_after[:10]}"] if head_after != st["head_before"] else [])
                + ([f"branch changed {st['branch_before']} -> {branch_after}"] if branch_after != st["branch_before"] else []))
    # The candidate: the checkout as the executor left it. Every post-run command is watched; a command that
    # changes the tree refuses PASS, because the acceptance results would not describe the candidate.
    rule = {**st, "tree_keep": sorted(set(st["tree_keep"]) | set(scope_in)), "concurrent_files": concurrent}
    candidate, end_tree = None, None
    try:                # a rejected run's tree too: it measures the run's size
        end_tree = graded_tree(repo, rule)
    except TreeError as exc:
        if not rejected:
            rejected.append(f"the tree could not be captured ({exc})")
    if end_tree and not rejected:       # the trees also see a change that git status misses (an assume-unchanged file)
        rejected += [f"{p} (out of scope)" for p in tree_paths(repo, st["start_tree"], end_tree)
                     if not in_write_scope(st, p) and (in_scope(p, files) or not in_scope(p, concurrent))]
        candidate = None if rejected else end_tree
    # Diff size: the run's change from the start tree to the tree it left (its candidate), the added and removed lines
    # of each text file it changed, created or deleted, a concurrent run's files aside as in the lists above; no tree
    # holds an ignored file or build output, so neither counts.
    numbers = {p: n for p, n in tree_numstat(repo, st["start_tree"], end_tree).items()
               if in_scope(p, files) or not in_scope(p, concurrent)} if end_tree else {}
    stats = {p: "binary" if a is None else f"+{a} -{r}" for p, (a, r) in numbers.items()}
    added, removed = sum(a or 0 for a, _r in numbers.values()), sum(r or 0 for _a, r in numbers.values())
    diff_lines = added + removed if end_tree else None
    graded = graded_state(repo, st, post)        # what a verdict holds the checkout to besides the tree and the plan
    static_line, static_new, char_line, acceptance_after_rc, acceptance_after_line, grading_changed, \
        acceptance_after_nothing_ran = \
        post_run_checks(run_dir, st, rule, candidate, touched, generated, rc) if candidate else \
        ("", {}, "", [], "", [], [])
    # Tokens and cost: exact from OpenCode's store or pi's session files, else a heuristic read of the harness output.
    usage = opencode_usage(st["run_id"]) if st.get("executor") == "opencode" else pi_usage(run_dir)
    # Tool calls and denied webfetch hosts, from the same store (OpenCode runs only).
    tool_calls = opencode_tool_calls(st["run_id"]) if st.get("executor") == "opencode" else None
    # fresh tokens (input + cache writes + output + reasoning); cache reads are stored separately so the figure is
    # comparable to the planner's own `frontier_tokens`
    exec_tokens = (usage["input"] + usage["cache_write"] + usage["output"] + usage["reasoning"]) if usage \
        else executor_tokens(run_dir / "output.log")

    def describe(p):
        ignored = " [gitignored path]" if post.get(p, [""])[0] == "!!" else ""
        if p in created:
            return f"{p} (new, {line_count(repo / p)}){ignored}"
        extra = " [file had uncommitted changes before the run]" if p in pre else ""
        return f"{p} ({stats.get(p, 'modified')}){extra}{ignored}"

    if rc is None:
        status = "MANUAL (session run; verify yourself)"
    else:
        status = {124: "TIMEOUT", RESOURCE_RC: "RESOURCE"}.get(rc) or ("OK" if rc == 0 else f"EXIT {rc}")
    lines = [f"DELEGATE RESULT {st['run_id']}", f"executor: {st['who']}",
             f"status: {status}   mode: {st['mode']}   duration: {int(secs // 60)}m{int(secs % 60):02d}s   "
             f"plan: {st['plan']}   phase: {st['phase']}"]
    if st.get("revision") is not None:
        lines.append(f"plan revision: {st['revision']} ({str(st.get('revision_hash') or '')[:12]})")
    if rejected:
        lines.insert(1, "REJECTED (not graded): " + "; ".join(rejected))
        lines.insert(2, f"  no post-run command ran and there is no candidate: restore with concord.py --restore "
                        f"{st['run_id']} or clean up, then grade the checkout with concord.py --grade {st['run_id']}")
    follow = st.get("follow_through") or []
    own = [f for f in files if f not in follow]
    lines += [
        "changed in scope: " + (", ".join(describe(p) for p in scope_in) or "none"),
        *(["follow-through: " + (", ".join(p for p in scope_in if in_scope(p, follow) and not in_scope(p, own))
                                 or "none")] if follow else []),
        "OUT OF SCOPE (source): " + (", ".join(describe(p) for p in source_oos) or "none"),
        "generated (untracked build/cache output; not counted): "
        + (f"{len(generated)} file(s): " + ", ".join(generated[:5]) + (", ..." if len(generated) > 5 else "")
           if generated else "none"),
        "DELETED: " + (", ".join(deleted) or "none"),
    ]
    if candidate:
        lines.append(f"graded candidate: {candidate} (the run's change: git diff {st['start_tree']} {candidate})")
    if rc == 0 and st["mode"] == "full" and not (changed or created or deleted):
        lines.append(f"NO CHANGES: executor exited {rc} without changing any file in the working tree "
                     "(early completion or nothing to do; check the log)")
    if grading_changed:
        lines.append("POST-RUN COMMAND CHANGED THE TREE: " + "; ".join(
            f"{t['path']} by `{t['command']}`" for t in grading_changed)
            + " (a post-run command must leave the tree and the grading files as it found them; a file it generates "
            "belongs in the phase's own changes or in output that .gitignore or the `generated` setting declares; "
            "PASS is refused until --grade)")
    if staged_new:
        lines.append("STAGED BY EXECUTOR: " + ", ".join(staged_new)
                     + " (git add; plain `git diff` hides these, review with `git diff HEAD -- <path>`)")
    if internals_changed:
        lines.append("GIT INTERNALS CHANGED: " + ", ".join(internals_changed)
                     + " (hooks, config or excludes; inspect before any commit, hooks run as you)")
    if outside_changed:
        lines.append("OUTSIDE CHECKOUT CHANGED: " + ", ".join(outside_changed)
                     + " (Concord, Claude/OpenCode config, main-checkout rule files or linked folders; this "
                       "executor or a concurrent session: check the executor log before any verdict)")
    if head_after != st["head_before"]:
        lines.append(f"HEAD MOVED: {st['head_before'][:10]} -> {head_after[:10]} (executor committed or reset)")
    if branch_after != st["branch_before"]:
        lines.append(f"BRANCH CHANGED: {st['branch_before']} -> {branch_after}")
    lines.append(f"diff size: {diff_lines} lines (+{added} -{removed})" if end_tree else
                 "diff size: not measured (the tree could not be captured)")
    if char_line:
        lines.append(char_line)
    if static_line:
        lines.append(static_line)
    if usage:
        lines.append(usage_line(usage, st.get("model", ""), tool_calls["tool_calls"] if tool_calls else None))
    sandbox_state = None
    if st.get("executor") in ("opencode", "pi"):
        sb_path = run_dir / "sandbox.state"
        sandbox_state = sb_path.read_text().strip() if sb_path.exists() else "unknown"
        lines.append(f"sandbox: {sandbox_state}")
    elif st.get("executor") not in (None, "", "planner"):
        # Every other harness has no sandbox wrapper: the run is recorded as unsandboxed, so the report lists it.
        sandbox_state = f"off (no sandbox wrapper for the {st['executor']} harness)"
        lines.append(f"sandbox: {sandbox_state}")
    if st.get("executor") == "opencode":
        lines.append("network: webfetch denied; shell network not mediated")
        if tool_calls and tool_calls["webfetch_attempts"]:
            lines.append("WEBFETCH ATTEMPTED (denied): " + ", ".join(tool_calls["webfetch_attempts"]))
    lines.append(f"risk: {st.get('risk', 'medium')}  (verification depth; see /concord:run, Check)")
    bl = st.get("baseline") or []
    if bl:
        passed = [b["cmd"] for b in bl if b["rc"] == 0]
        failed = [b["cmd"] for b in bl if b["rc"] != 0]
        if st.get("baseline_mode") == "pass":
            lines.append("BASELINE WARNING: acceptance was already failing before a behaviour-preserving phase: "
                         + "; ".join(failed) if failed else
                         "baseline: acceptance passed before the change, as expected for a behaviour-preserving phase")
        elif not failed and st.get("baseline_green_unmarked", True):   # absent key (older state.json): warn
            lines.append("BASELINE WARNING: acceptance already passed before the change, so it does not test this "
                         "phase (TEST_DEFECT), or the phase preserves behaviour (set `Baseline: pass`)")
        elif not failed:
            lines.append("baseline: every acceptance command passed before the change and is marked "
                         "(characterization)")
        else:
            not_red = st.get("baseline_not_red") or []
            if passed:
                lines.append("BASELINE: these acceptance commands already passed before the change: " + "; ".join(passed))
            if not_red:
                lines.append("BASELINE WARNING: no failing test before the change (a timeout, a command that cannot run, "
                             "one a signal other than an abort ended or a check where nothing ran is no red run): "
                             f"{'; '.join(not_red)}; output: "
                             f"{run_dir / 'baseline.txt'}")
            if not passed and not not_red:
                lines.append("baseline: all acceptance commands failed before the change, as expected "
                             f"(check they failed for the intended reason: {run_dir / 'baseline.txt'})")
    backup = run_dir / "backup"
    lines += [
        "acceptance (captured before the run; re-run these, not the plan on disk): "
        + ("; ".join(st["acceptance"]) or "none listed"),
    ]
    if acceptance_after_line:
        lines.append(acceptance_after_line)
    lines += [
        f"backup of in-scope files: {backup if st['backed_up'] else 'none'}"
        + (f"  (restore: concord.py --restore {st['run_id']})" if st["backed_up"] else ""),
        f"log: {run_dir / 'output.log'}" if (run_dir / "output.log").exists() else "log: none (session run)",
        f"record your verdict: concord.py --verdict {st['run_id']} PASS|FAIL [--note ...]",
    ] + [f"note: {note}" for note in st["notes"]] \
      + [f"note: {GUARDS_NOTE}"]
    log_path = run_dir / "output.log"
    if log_path.exists():
        question = executor_blocked(ANSI.sub("", log_path.read_bytes().decode("utf-8", "replace")))
        if question is not None:
            lines.insert(1, f"EXECUTOR BLOCKED: {question} (answer it in the phase's Decisions, record FAIL --cause BLOCKED: not an attempt; a second BLOCKED on this phase is a PLAN_GAP)")
        if rc == RESOURCE_RC:                 # the watchdog's RESOURCE LIMIT line ends the log
            lines.insert(1, tail(log_path, 1))
    # Only a failed run can be a provider refusal, and the refusal ends the log: read its tail, not the source
    # text the executor printed earlier.
    failed = rc != 0 or bool(acceptance_after_rc
                             and acceptance_problems(st, acceptance_after_rc, acceptance_after_nothing_ran))
    refusals = provider_refusals(tail(log_path, 60)) if failed and log_path.exists() else []
    for label, advice in refusals:
        lines.insert(1, f"{label}: {advice} (record a FAIL with --cause PROVIDER; not an executor attempt)")
    if (run_dir / "output.log").exists():
        # Short tail on success (the planner only needs the report block); longer on failure.
        lines += ["--- executor output (tail) ---", tail(run_dir / "output.log", 20 if rc == 0 else 60)]
    report = "\n".join(lines)
    ends = {f: file_identity(repo / f) for f in [*st["backed_up"], *changed, *created, *deleted]}
    meta = {
        "run_id": st["run_id"], "repo": st["repo"], "who": st["who"], "executor": st.get("executor", ""),
        "model": st.get("model", ""), "name": st.get("name", ""), "mode": st["mode"], "rc": rc,
        "seconds": round(secs, 1), "plan": st["plan"], "phase": st["phase"], "plan_modified": plan_modified,
        "files": files, "acceptance": st["acceptance"], "acceptance_expect": st.get("acceptance_expect") or [],
        "changed": changed, "created": created,
        "start_tree": st["start_tree"], "candidate": candidate, "rejected": rejected,
        "grading_files": st["grading_files"], "grading_inputs": st.get("grading_inputs") or {},
        "grading_inputs_exec": st.get("grading_inputs_exec") or {},
        "grading_changed": grading_changed, "tree_keep": rule["tree_keep"],
        "generated_globs": list(st.get("generated_globs") or GENERATED_GLOBS), "concurrent_files": concurrent,
        "acceptance_after_rc": acceptance_after_rc,
        "acceptance_after_nothing_ran": acceptance_after_nothing_ran,
        "tool_calls": tool_calls["tool_calls"] if tool_calls else None,
        "webfetch_attempts": tool_calls["webfetch_attempts"] if tool_calls else [],
        "deleted": deleted, "out_of_scope": source_oos, "generated": generated, "backed_up": st["backed_up"],
        "concurrent": concurrent,
        "head_before": st["head_before"], "head_after": head_after, "branch_before": st["branch_before"],
        "origin_branch": st.get("origin_branch"), "origin_head": st.get("origin_head"),
        "branch_after": branch_after, "started": st["started"], "verdict": None, "cause": None,
        "provider_refusals": [label for label, _ in refusals],
        "risk": st.get("risk"), "baseline_mode": st.get("baseline_mode"),
        "baseline_rc": [b["rc"] for b in st.get("baseline") or []],
        "diff_lines": diff_lines, "no_baseline": st.get("no_baseline"), "backup_hashes": st.get("backup_hashes") or {},
        "red_run_skipped": st.get("red_run_skipped"), "baseline_not_red": st.get("baseline_not_red") or [],
        "baseline_forced": st.get("baseline_forced") or [],
        "start_kinds": st.get("start_kinds") or {}, "start_exec": st.get("start_exec") or {},
        "backup_links": st.get("backup_links") or {},
        # The end state of every file the run backed up, changed, created or deleted: content hash (a link's target
        # text), type, executable bit and (end_modes, regular files) the full permission bits. --restore compares it
        # for the backed-up files; the PR gate looks the hash up
        # in the PR's commits.
        "end_hashes": {f: e[2] for f, e in ends.items()},
        "end_kinds": {f: e[0] for f, e in ends.items()},
        "end_exec": {f: e[1] for f, e in ends.items()},
        "end_modes": {f: file_mode(repo / f) for f, e in ends.items() if e[0] == "file"},
        "user_approved": [n for n in st.get("notes") or [] if str(n).startswith("user approved")],
        "characterization": char_line or None, "staged": staged_new, "git_internals_changed": internals_changed,
        "sandbox": sandbox_state,
        "plan_hash_after": file_hash(plan), **graded, "executor_tokens": exec_tokens,
        "ticket": st.get("ticket"), "revision": st.get("revision"), "revision_hash": st.get("revision_hash"),
        "executor_cache_read": usage["cache_read"] if usage else None, "static_new": static_new,
        "executor_cost": usage["cost_usd"] if usage else None, "usage": usage,
        "outside_changed": outside_changed,
    }
    # meta.json first, then report.md, each replaced whole: a run is "reported" (report.md) only once its meta.json is
    # complete, and one interrupted before its report stays open, so --end finishes it again.
    write_meta(run_dir / "meta.json", meta)
    write_text_atomic(run_dir / "report.md", report + "\n")
    index_append({k: meta[k] for k in ("run_id", "repo", "executor", "model", "name", "mode", "rc",
                                       "seconds", "plan", "phase", "plan_modified", "started", "verdict",
                                       "executor_tokens", "executor_cost", "sandbox", "diff_lines")}
                 | {"out_of_scope_n": len(source_oos), "generated_n": len(generated), "deleted_n": len(deleted),
                    "staged_n": len(staged_new), "git_internals_n": len(internals_changed),
                    "outside_n": len(outside_changed)})
    return report


def pick_executor(args, target, phase, conf, entries):
    res = resolve_target(target, entries)
    executor, model = res["executor"], res["model"]
    if args.via and args.via != executor:
        keep = res["how"] == "model id" or (args.via in ("opencode", "pi") and "/" in model)
        executor = args.via
        model = model if keep else conf.get(f"{executor}.model", "")
    if res["how"] == "executor" and executor not in SESSION_EXECUTORS:
        model = conf.get(f"{executor}.model", "")
    if args.model:
        model = args.model
    if executor == "planner":
        die(f"phase {phase} is assigned to the planner: do it in the planning session, wrapped with "
            f"--begin {phase} --label planner / --end", code=3)
    if executor == "claude":
        die(f"'{res['name']}' is a Claude model: it runs as the implementer subagent on the Claude "
            f"subscription, not through this script (wrap it with --begin {phase} / --end)", code=3)
    guard(executor, model)
    return res["name"], executor, model


def register_run(root, run_dir, repo, plan_rel, phase, gov=None):
    """Record the run in the runs root under the decision lock (drift.lock), the lock --report holds for its final
    check of the plan's runs and its close: a run either registers before that check (the report refuses and names
    it) or finds the plan closed here. Returns (exit code, text), or (None, None) once the run is registered: 10 when
    the plan is closed; 12 on a governed ticket (`gov`, from govern_start) when a decision committed after the run's
    input was built moved its assignment's instruction revision or holds the assignment: the run gets a NOT RUN report
    naming the decision and an aborted marker, so it shows as not launched, and no worker starts. The placeholder
    state.json, which carries the dispatcher's process identity and the run's governance fields, is replaced by
    start_state's; both writes are atomic (write_state), so the placeholder is never torn."""
    test_pause("run")
    with decision_lock(root):
        closed = closed_refusal(repo, plan_rel)
        if closed:
            return 10, closed
        state = {"run_id": run_dir.name, "repo": str(repo), "plan": plan_rel, "phase": phase,
                 "started": time.time(), "registering": True, **identity_fields()}
        if gov:
            state.update(ticket=gov["ticket"], **govern_fields(gov))
        write_state(run_dir, state)
        why = govern_moved(root, gov) if gov else None
        if why:
            msg = (f"NOT RUN {run_dir.name}: a decision committed after this run's input was built: {why}. Nothing "
                   "was launched; dispatch again, and the new prompt carries the current instruction.")
            (run_dir / "report.md").write_text(msg + "\n")
            (run_dir / "aborted").write_text(f"{time.time()}\n")      # terminal, no executor verdict: the report skips it
            return GOVERN_REFUSED, f"{msg}\nREFUSED (governance): {why}"
    return None, None


def unregister_run(run_dir):
    """A start that failed before start_state wrote the real state leaves no open run behind."""
    try:
        if json.loads((run_dir / "state.json").read_text()).get("registering"):
            (run_dir / "aborted").write_text(f"{time.time()}\n")
    except (OSError, ValueError):
        pass


def build_task(repo, plan_rel, phase, phase_text, extra, revision=None, snapshot=None):
    """The executor's task. `snapshot` is the run's copy of the approved plan (a dry run, which has none, names the
    revision's plan read)."""
    notes = repo_notes(repo)
    task = f"Plan file: {plan_rel} (repository root: {repo}).\n"
    if revision:
        task += f"Approved plan (revision {revision['n']}): {snapshot or revision['path']}\n"
    if notes:
        task += f"\nRepository notes (binding; written by the maintainers):\n{notes}\n"
    found = ticket_notes(repo, plan_rel)
    if found:
        task += f"\nTicket notes (found by earlier executors of this plan):\n{found}\n"
    task += f"\nExecute Phase {phase} of the plan, and only Phase {phase}.\n\n{phase_text}\n"
    pointers = parse_notes_pointers(phase_text)
    if pointers:
        task += "\nPlanner notes (the current code at each pointer):\n"
        for spec, line in pointers:
            code = notes_pointer_text(repo, spec)
            task += f"\n--- {line}\n"
            task += (code + "\n") if code else f"(not found: {spec})\n"
    if extra:
        task += f"\nFeedback from the previous attempt:\n{extra}\n"
    task += f"\n{prose_line()}\n"
    task += "\nFinish with the report block defined in your contract."
    return task


def phase_runs(root, repo, plan_rel, phase):
    """(started, run_id, meta) for this checkout, plan and phase's runs; dry, lint, review and partial runs skipped."""
    runs = []
    for meta_path in root.glob("*/meta.json"):
        if meta_path.parent.name == "ledger":            # the review ledger directory is not a run
            continue
        try:
            rec = json.loads(meta_path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict):
            continue
        run_id = str(rec.get("run_id") or "")
        if not run_id or run_id.split("-", 2)[-1].startswith(("dry-", "lint-", "review-")):
            continue
        if rec.get("kind") == "pr-review" or rec.get("repo") != str(repo) or rec.get("plan") != plan_rel:
            continue
        if str(phase) == str(rec.get("phase")):          # a missing phase never matches
            started = rec.get("started")
            runs.append((started if isinstance(started, (int, float)) and not isinstance(started, bool) else 0,
                         run_id, rec))
    return runs


def cmd_run(args, target, phase, conf):
    entries, settings = load_models()
    if not CONTRACT.is_file():
        die(f"contract missing: {CONTRACT}")
    repo, plan, plan_rel, phase_text = load_plan_phase(args, phase)
    source = "command line"
    if not target:
        target, source = parse_executor(phase_text), "plan"
    if not target:
        target, source = settings.get("default", ""), "models.conf default"
    if not target:
        die("no executor: name a model, add `Executor:` to the phase, or set default in models.conf")
    name, executor, model = pick_executor(args, target, phase, conf, entries)
    binary = resolve_bin(executor, conf)
    if not binary:
        die(f"{executor}: binary not found (set {executor}.bin in {CONF})")

    wall_text = args.wall or conf.get("wall") or "30m"
    wall_s = parse_wall(wall_text)
    track_ignored = not args.no_ignored and conf_flag(conf, "track_ignored", True)
    contract = CONTRACT.read_text().strip()
    who = f"{name} -> {executor} {model} [{billing(executor, model)}] (from {source})"
    files = parse_files(phase_text)

    root = runs_root(repo)
    if refusal := plan_change_check(repo, plan, plan_rel):
        die(refusal)
    approval = " ".join((args.user_approved or "").split())     # the owner's words: they lift a DRIFT BLOCK only
    # the gate below holds the approved text to the plan's; once on, a ticket stays governed (ticket_governed)
    tid = ticket_id(repo, plan_rel)[0]
    gov_on = governed(approval_text(plan_text(plan))) or ticket_governed(root, tid, plan_text(plan))
    if args.parent and not gov_on:
        die(GOVERN_OPT_IN)
    relayed, approval = (approval, "") if gov_on else ("", approval)     # on a governed ticket relayed words lift nothing
    if relayed and not args.dry_run:
        record_relayed(root, tid, phase, relayed)
    approval_note = f"user approved: {approval}" if approval else None
    if args.dry_run:                  # no gate: the prompt names the ticket's newest revision, if it has one
        revision = current_revision(root, (load_drift(root).get("tickets") or {}).get(tid), plan_text(plan))
    else:
        code, refusal, revision = plan_gates(repo, plan_rel, plan_text(plan), approval)
        if code:
            print(refusal)
            return code
        phase_text = extract_phase(revision["text"], phase)      # the phase as approved (equal to the plan's own)
    gov = govern_start(repo, root, plan_rel, phase, parse_files(phase_text), name or executor, args.parent,
                       args.dry_run) if gov_on else None
    if gov and gov.get("refusal"):
        print(gov["refusal"])
        return GOVERN_REFUSED
    run_dir = new_run_dir(root, name or executor, phase, prefix="dry-" if args.dry_run else "")
    task = build_task(repo, plan_rel, phase, phase_text, args.extra, revision,
                      snapshot=None if args.dry_run else run_dir / "plan.snapshot.md")
    if gov:
        task += governance_block(gov)
    allow_edit = edit_patterns(repo, files) if executor == "opencode" else None      # [] with no Files: deny all
    grading = acceptance_list(repo, plan_text(plan), parse_scope(phase_text)[0])      # as start_state pins them
    deny_edit = [form for p in [plan_rel, *grading] for form in (p, str(repo / p))]
    cmd, env, combined = build_command(executor, binary, task, contract, model, "full", wall_text, run_dir, conf,
                                       allow_edit=allow_edit, repo=repo, args=args, deny_edit=deny_edit)
    (run_dir / "prompt.txt").write_text(combined)
    shown = redact_cmd(cmd, contract, combined, task)
    (run_dir / "cmd.json").write_text(json.dumps(shown, indent=1))
    notes = []
    if approval_note:
        notes.append(approval_note)
    if relayed:
        notes.append(f"governed ticket: the relayed words ({relayed}) are recorded as a refusal and lift nothing")
    if allow_edit:
        notes.append(f"edit scope enforced: OpenCode may edit only the {len(files)} Files: and Follow-through: entries, "
                     "never the plan or a grading file (edit/write/patch tools; shell redirection is not covered)")
    elif allow_edit is not None:
        notes.append("edit scope enforced: no Files: entries, so OpenCode's edit tools may edit nothing (shell "
                     "redirection is not covered)")
    elif files:
        notes.append(f"edit scope is advisory on {executor} (contract only)")

    if args.dry_run:
        print(f"DRY RUN {run_dir.name}\nexecutor: {who}\ncwd: {repo}\ncmd: {json.dumps(shown)}")
        if (run_dir / "sandbox.state").exists():
            print(f"sandbox: {(run_dir / 'sandbox.state').read_text().strip()}")
        if "OPENCODE_CONFIG_CONTENT" in env:
            print(f"opencode permission: {env['OPENCODE_CONFIG_CONTENT']}")
        print(f"environment names passed to the executor: {', '.join(sorted(env))}")
        print(f"files in scope: {files or '-'}\nacceptance: {parse_acceptance(phase_text) or '-'}")
        print(f"risk: {parse_word(phase_text, 'Risk', ('low', 'medium', 'high'), 'medium')}   "
              f"baseline: {parse_word(phase_text, 'Baseline', ('fail', 'pass', 'skip'), 'fail')}   "
              f"characterize: {parse_backticked(phase_text, 'Characterize') or '-'}")
        print(f"repo notes: {'yes (' + str(NOTES_DIR / (repo_name(repo) + '.md')) + ')' if repo_notes(repo) else 'none'}")
        if not files:
            print("note: phase has no parsable `Files:` list; every change will count as out of scope")
        for note in notes:
            print(f"note: {note}")
        print(f"prompt: {run_dir / 'prompt.txt'}")
        return 0

    acquire_lock(repo, run_dir.name, files=files)
    try:
        code, refusal = register_run(root, run_dir, repo, plan_rel, phase, gov)
        if code:                         # the finally below releases the lock
            print(refusal)
            return code
        st = start_state(run_dir, repo, plan, plan_rel, phase, phase_text, who, "full", track_ignored, notes,
                         executor=executor, model=model, name=name, conf=conf, do_baseline=not args.no_baseline,
                         revision=revision, extra=run_extra(gov))
        bl = st["baseline"]
        green = st.get("baseline_green_unmarked") or []
        if green and not args.force:
            msg = (f"NOT RUN {run_dir.name}: these acceptance commands already pass BEFORE the change: "
                   f"{'; '.join(green)}. Mark each (characterization) if it guards existing behaviour, or fix the "
                   f"test (TEST_DEFECT); set Baseline: pass if the whole phase preserves behaviour; --force runs "
                   f"anyway. Baseline output: {run_dir / 'baseline.txt'}")
            (run_dir / "report.md").write_text(msg + "\n")
            (run_dir / "aborted").write_text(f"{time.time()}\n")     # terminal, no executor verdict: the report skips it
            print(msg)
            return 6
        if green:
            st["notes"].append("forced: acceptance already green before the change: " + "; ".join(green))
            st["baseline_forced"] = green                       # the report lists it under Overrides
            write_state(run_dir, st)
        bl_note = (f"; baseline: {baseline_failing(st)}/{len(bl)} acceptance commands fail before the change"
                   if bl else "")
        print(f"delegate: started {run_dir.name}: {who}, wall {wall_text}{bl_note}; "
              f"log: {run_dir / 'output.log'}", flush=True)
        rc, secs = run_process(cmd, env, repo, run_dir / "output.log", wall_s + 60,
                               on_start=lambda pid: launched(repo, run_dir, gov, pid))
        report = finish_run(run_dir, rc, secs, json.loads(json.dumps(st)))
    except KeyboardInterrupt:                # an interrupt, or --abort's SIGTERM (run_process): the executor is stopped
        unregister_run(run_dir)
        print(f"delegate: {run_dir.name} interrupted; the executor was stopped and its lock is released", file=sys.stderr)
        return 130
    except BaseException:
        unregister_run(run_dir)
        raise
    finally:
        release_lock(repo, run_dir.name)
    print(report)
    return rc


def cmd_lint(args, phase, target, conf):
    """Zero-token pre-flight of one phase and the plan head: ACCEPTANCE LINT and PLAN LINT lines, no model call.
    A MODEL word, --via, --model and --dry-run are accepted and ignored (older callers)."""
    repo, plan, plan_rel, phase_text = load_plan_phase(args, phase)
    files = parse_files(phase_text)
    for f in acceptance_lint(repo, phase_text, files):
        print(f"ACCEPTANCE LINT: {f}")
    text = plan_text(plan)
    approved = approval_text(text)
    spans = phase_spans(approved)
    head = approved[:spans[0][1]] if spans else approved                   # title, Done when, Ship
    keys = [key for key, _, _ in spans]
    for key in dict.fromkeys(k for k in keys if keys.count(k) > 1):
        print(f"PLAN LINT: phase {key} has {keys.count(key)} headings; every command reads the first")
    fields = {}
    for name in field_names(phase_text):
        fields.setdefault(name.lower(), [name, 0])[1] += 1
    for name, count in fields.values():
        if count > 1:
            print(f"PLAN LINT: phase {phase} has {count} `{name}:` fields; only the first counts")
    if re.search(r"\b((port|mirror)(s|ed|ing)?|parity)\b", head, re.I) and "mismatch" not in text.lower():
        print("ACCEPTANCE LINT: port with no differential oracle (a first phase printing mismatches: 0 vs the reference)")
    for label in ("Size", "ETA"):
        if plan_number(text, label) is None:
            print(f"PLAN LINT: no `{label}:` line, so --drift cannot measure it")
    if not re.search(r"^Tests:", head, re.M):
        print("PLAN LINT: no `Tests:` line (the planning estimate of test lines added and removed)")
    cases = repo_cases(repo)
    if cases and (parse_executor(phase_text) or "").lower() not in ("planner", "session") and in_scope(cases, files):
        print(f"PLAN LINT: phase {phase} lists the Cases file {cases} in Files; only the session merges case changes "
              "(KB step)")
    read, _h = write_plan_read(runs_root(repo), text)
    print(f"PLAN-READ: {read}")
    return 0


def session_executor_for(label, phase):
    """planner | claude for a --begin label; exits when the label names a harness model or nothing known."""
    if norm(label) in ("planner", "me", "self"):
        return "planner"
    if norm(label) in ("claude", "implementer"):
        return "claude"
    entries, _ = load_models()
    res = try_resolve(label, entries)
    if isinstance(res, tuple):
        die(f"--label {label!r}: not planner, implementer or a name from models.conf ({res[1]})", code=4)
    if res["executor"] != "claude":
        die(f"{label!r} resolves to {res['executor']} {res['model']}: run it with `concord.py {label} {phase}`; "
            "--begin is for the planner and Claude models only", code=3)
    return "claude"


def cmd_begin(args, phase, conf):
    repo, plan, plan_rel, phase_text = load_plan_phase(args, phase)
    label = clean_executor_name(args.label or "") or parse_executor(phase_text) or "implementer"
    executor = session_executor_for(label, phase)
    track_ignored = not args.no_ignored and conf_flag(conf, "track_ignored", True)
    who = f"{label} -> {executor} [{billing(executor, '')}] (session run)"
    root = runs_root(repo)
    if refusal := plan_change_check(repo, plan, plan_rel):
        die(refusal)
    approval = " ".join((args.user_approved or "").split())
    # the gate below holds the approved text to the plan's; once on, a ticket stays governed (ticket_governed)
    tid = ticket_id(repo, plan_rel)[0]
    gov_on = governed(approval_text(plan_text(plan))) or ticket_governed(root, tid, plan_text(plan))
    if args.parent and not gov_on:
        die(GOVERN_OPT_IN)
    relayed, approval = (approval, "") if gov_on else ("", approval)     # on a governed ticket relayed words lift nothing
    if relayed:
        record_relayed(root, tid, phase, relayed)
    approval_note = f"user approved: {approval}" if approval else None
    code, refusal, revision = plan_gates(repo, plan_rel, plan_text(plan), approval)
    if code:
        print(refusal)
        return code
    phase_text = extract_phase(revision["text"], phase)          # the phase as approved (equal to the plan's own)
    files = parse_files(phase_text)
    gov = govern_start(repo, root, plan_rel, phase, files, label, args.parent, False) if gov_on else None
    if gov and gov.get("refusal"):
        print(gov["refusal"])
        return GOVERN_REFUSED
    run_dir = new_run_dir(root, label, phase)
    acquire_lock(repo, run_dir.name, manual=True, files=files)
    try:
        code, refusal = register_run(root, run_dir, repo, plan_rel, phase, gov)
        if code:
            release_lock(repo, run_dir.name)
            print(refusal)
            return code
        notes = []
        if approval_note:
            notes.append(approval_note)
        if relayed:
            notes.append(f"governed ticket: the relayed words ({relayed}) are recorded as a refusal and lift nothing")
        st = start_state(run_dir, repo, plan, plan_rel, phase, phase_text, who, "session", track_ignored,
                         notes, executor=executor, model=label, name=label, conf=conf,
                         do_baseline=not args.no_baseline, revision=revision, extra=run_extra(gov))
    except BaseException:
        unregister_run(run_dir)
        release_lock(repo, run_dir.name)
        raise
    bl = st["baseline"]
    if not bl:
        bl_line = f"baseline: not run (Baseline: {st['baseline_mode']})"
    elif st["baseline_mode"] == "fail" and all(b["rc"] == 0 for b in bl):
        bl_line = ("BASELINE WARNING: every acceptance command already passes before the change; the tests do not "
                   "test this phase. Fix them first (or set `Baseline: pass`), then --abort and --begin again")
    else:
        bl_line = (f"baseline: {baseline_failing(st)}/{len(bl)} acceptance commands fail before the "
                   f"change (expected: {'all fail' if st['baseline_mode'] == 'fail' else 'all pass'}); "
                   f"reasons in {run_dir / 'baseline.txt'}")
        if st.get("baseline_not_red"):
            bl_line += ("\nBASELINE WARNING: no failing test before the change (a timeout, a command that cannot run, "
                        "one a signal other than an abort ended or a check where nothing ran): "
                        + "; ".join(st["baseline_not_red"]))
    print(f"BEGIN {run_dir.name}\nexecutor: {who}\nrisk: {st['risk']}\nfiles in scope: {st['files'] or '-'}\n"
          f"acceptance: {st['acceptance'] or '-'}\n{bl_line}\nbacked up: {len(st['backed_up'])} file(s)\n"
          + "".join(f"note: {n}\n" for n in st["notes"])
          + f"phase text: {run_dir / 'phase.md'}\napproved plan: {run_dir / 'plan.snapshot.md'}\nwhen the work is done: concord.py --end {run_dir.name}")
    return 0


def cmd_end(args, conf):
    """Finish a session run: it must be open (find_run, endable), a session run (--begin), begun in this checkout and
    hold this checkout's lock as a session holder; each is checked before any file changes."""
    repo = repo_root(args.repo or os.getcwd())
    run_dir = find_run(repo, args.end, want="endable")
    st = json.loads((run_dir / "state.json").read_text())
    if "start_tree" not in st:
        die(f"{run_dir.name} was begun before 3.1.0 candidate grading: concord.py --abort {run_dir.name}, then run the "
            "phase again")
    if st.get("mode") != "session":
        die(f"{run_dir.name} is an executor run, not a session run (--begin): its dispatcher writes its report; one "
            f"that stopped without a report is closed with --abort {run_dir.name}")
    if str(st.get("repo") or "") != str(repo):
        die(f"{run_dir.name} was begun in {st.get('repo') or 'an unknown checkout'}, not in {repo}; run --end there")
    with lock_guard(lock_file(repo)) as holders:
        held = any(h.get("run") == run_dir.name and h.get("manual") for h in holders)
    if not held:
        die(f"{run_dir.name} holds no session lock in this checkout, so --end cannot release it: "
            f"concord.py --abort {run_dir.name}, then run the phase again")
    report = finish_run(run_dir, None)
    release_lock(repo, run_dir.name)
    print(report)
    return 0


def cmd_abort(args):
    """Close an open run (run_open), one whose close was cut between its meta.json and its report.md included: a
    session run's lock is released; a live executor run is stopped first
    (stop_executor), so its writer never outlives its lock. A run begun in another checkout that still exists is
    aborted there."""
    repo = repo_root(args.repo or os.getcwd())
    run_dir = find_run(repo, args.abort, want="open")
    with contextlib.suppress(OSError, ValueError):         # an unreadable start state is what --abort clears
        made_in = Path(str(json.loads((run_dir / "state.json").read_text()).get("repo") or ""))
        if str(made_in) not in ("", ".") and made_in.is_dir() and made_in.resolve() != repo.resolve():
            die(f"{run_dir.name} was begun in {made_in}, not in {repo}; run --abort there")
    stop_executor(repo, run_dir.name)
    lock = lock_file(repo)
    if lock.exists():
        with lock_guard(lock) as holders:                   # the dispatcher of a stopped run released its own holder
            if any(h.get("run") == run_dir.name for h in holders):
                write_holders(lock, [h for h in holders if h.get("run") != run_dir.name])
    (run_dir / "aborted").write_text(f"{time.time()}\n")     # the report no longer waits for this run
    print(f"aborted {run_dir.name}; lock released. Backup (if any): {run_dir / 'backup'}")
    return 0


def plan_change_check(repo, plan, plan_rel):
    """The refusal when the plan on disk is still the version an executor wrote during the newest reported run of the
    same plan (its acceptance commands would run as the user, even once that text is approved), else "". Only a run
    whose state records executor "planner" may edit its plan."""
    last = latest_run(repo, "reported")
    if last is None or not (last / "state.json").exists():
        return ""
    try:
        prev = json.loads((last / "state.json").read_text())
        meta = json.loads((last / "meta.json").read_text()) if (last / "meta.json").exists() else {}
    except (OSError, ValueError):
        return ""
    if prev.get("plan") == plan_rel and meta.get("plan_modified") and prev.get("executor") != "planner" \
            and meta.get("plan_hash_after") == text_hash(plan_text(plan)):
        return (f"the plan on disk is still the version the executor wrote during {last.name}; restore it first (the "
                f"approved text it ran: {last / 'plan.snapshot.md'}), its acceptance commands run as you")
    return ""
