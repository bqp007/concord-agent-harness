"""A run from start to finish: the start state, the launch, the report and meta.json, and the commands that start, end
and abort one."""
import contextlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from .plan import (acceptance_tails, approval_text, clean_executor_name, current_revision, default_entries,
                   field_names, governed, parse_acceptance, parse_acceptance_marked, parse_backticked, parse_executor,
                   parse_files, parse_notes_pointers, parse_scope, parse_word, phase_spans, plan_number, plan_section,
                   test_plan_files, text_hash, ticket_outside_fence, ticket_record)
from .records import read_json, run_records
from .rules import (RESOURCE_RC, acceptance_problems, baseline_failing, green_result, nothing_ran, phase_run_folder,
                    red_result)
from .base import (CONF, HERE, NOTES_DIR, branch_of, conf_flag, die, extract_phase, file_hash, file_identity,
                   file_mode, fork_origin, git, load_conf, load_models, load_plan_phase, plan_text, repo_name,
                   repo_root, runs_root, test_pause, ticket_id, write_atomic)
from .executors import (ANSI, SESSION_EXECUTORS, billing, build_command, executor_blocked, executor_tier, executor_tokens,
                        guard, norm, opencode_tool_calls, opencode_usage, parse_wall, pi_usage, provider_refusals,
                        redact_cmd, resolve_bin, resolve_target, run_process, tail, try_resolve, usage_line)
from .tree import (GENERATED_GLOBS, PHASE_RECORDS, capture_tree, changed_keys, changed_since, compare, earlier_change,
                   edit_patterns, expand_scope, generated_globs, git_internals, graded_state, graded_tree, grading_copy,
                   in_scope, in_write_scope, index_changes, index_entries, leaves_checkout, line_count,
                   linked_targets, mode_changes, observed_change, outside_files, phase_leftovers, pin_grading_inputs,
                   revert_to, snapshot, split_out_of_scope, tracked_modes, tree_numstat, tree_paths, trees_stored,
                   unknown_authors, TreeError)
from .checks import (CHECK_TIMEOUT_S, characterize, index_append, post_run_checks, run_check, static_findings,
                     static_runner)
from .interfaces import python_signatures
from .store import (acquire_lock, decision_lock, find_run, latest_run, load_drift, lock_file, lock_guard, lock_shared,
                    new_run_dir, phase_attempts, phase_changes, release_lock, run_registering, stop_executor,
                    write_holders, write_meta, write_state)
from .gates import (acceptance_conflicts, acceptance_lint, closed_refusal, conflict_lines, notes_pointer_text,
                    plan_gates, record_found_notes, repo_cases, repo_notes, ticket_notes, write_plan_read)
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


def declared(phase_text):
    """What the phase text declares for its run: the scope, the acceptance commands with their marks and expected
    results, the risk, the baseline mode, the characterization commands and the signatures of its `Interfaces:`."""
    own, follow = parse_scope(phase_text)
    interfaces, interfaces_not_checked = python_signatures(phase_text)
    return SimpleNamespace(
        own=own, follow=follow, files=own + follow, acceptance=parse_acceptance(phase_text),
        marks=[marked for _, marked in parse_acceptance_marked(phase_text)],
        expect=["red" if FAILS_UNTIL.search(rest) else "green" for _cmd, rest in acceptance_tails(phase_text)],
        risk=parse_word(phase_text, "Risk", ("low", "medium", "high"), "medium"),
        baseline=parse_word(phase_text, "Baseline", ("fail", "pass", "skip"), "fail"),
        characterize=parse_backticked(phase_text, "Characterize"),
        interfaces=interfaces, interfaces_not_checked=interfaces_not_checked)


def back_up(repo, run_dir, paths):
    """Copy the files into the run's backup folder. Returns their start record: type, executable bit, content hash of
    the backup and, for a link, its target text."""
    saved = {"backup_hashes": {}, "start_kinds": {}, "start_exec": {}, "backup_links": {}}
    for f in paths:
        saved["start_kinds"][f], saved["start_exec"][f] = file_identity(repo / f)[:2]
        dst = run_dir / "backup" / f
        dst.parent.mkdir(parents=True, exist_ok=True)
        if (repo / f).is_symlink():
            saved["backup_links"][f] = os.readlink(repo / f)      # --restore writes the link again from this text
        shutil.copy2(repo / f, dst, follow_symlinks=False)  # a link is backed up as the link, never its target's bytes
        saved["backup_hashes"][f] = file_identity(dst)[2]   # a file's content hash, a link's target-text hash
    return saved


def red_run_results(work, want):
    """Each acceptance command's result on the grading copy of the start tree."""
    out = []
    for c in want.acceptance:
        rc, text = run_check(c, work, want.timeout)
        out.append({"cmd": c, "rc": rc, "nothing_ran": nothing_ran(c, rc, text),
                    "tail": "\n".join(text.strip().splitlines()[-12:])})
    return out


def judge_red_run(want, baseline):
    """Per-command red run (D1), as (green and unmarked, marked and failed, no red result). An unmarked acceptance
    command that already passes before an implementing change makes the dispatcher refuse (done in cmd_run, exit 6); a
    marked command that fails before the change is only noted. An unmarked command that times out, cannot run, ends by a
    signal other than an abort (failing_test) or shows that nothing ran (nothing_ran, at exit 0 too) is no red result:
    the report and the start line say so. `Baseline: pass` and `skip` are unchanged."""
    green, char_failed, not_red = [], [], []
    for i, b in enumerate(baseline if want.baseline == "fail" else []):
        marked = want.marks[i] if i < len(want.marks) else False
        passes = green_result(b["rc"], b.get("nothing_ran"))
        if passes and not marked:
            green.append(b["cmd"])
        elif not passes and marked:
            char_failed.append(b["cmd"])
        elif not marked and not red_result(b["rc"], b.get("nothing_ran")):
            not_red.append(f"{b['cmd']} (exit {b['rc']}" + (", nothing ran)" if b.get("nothing_ran") else ")"))
    return green, char_failed, not_red


def start_state(run_dir, repo, plan, plan_rel, phase, phase_text, who, mode, track_ignored, notes,
                executor="", model="", name="", conf=None, do_baseline=True, *, revision, extra=None):
    """Refuse a declared path that leaves the checkout, back up in-scope files, record plan hash, take the start tree,
    pin the grading files and take the start state (the snapshot, permission bits, index, HEAD, branch, git internals
    and outside files), then run the baseline (red run), characterization and static checks on a grading copy of the
    checkout with the phase's change undone, so what they change in the checkout counts as the run's change. The phase
    base is the start tree of the first of the phase's attempts since its last PASS (phase_attempts), whose surviving
    changes this run starts on; grading and review cover the phase's change since then. The red run's copy holds the
    phase base's content in the phase's write scope and in the files whose content a closing record of the phase shows
    (phase_changes), and every other file as the checkout holds it, so the red run reads the grading files that grading
    reads."""
    conf = conf or {}
    want = declared(phase_text)
    grading = acceptance_list(repo, plan_text(plan), want.own)
    if outside := [p for p in want.files + grading if leaves_checkout(p)]:
        die("a path the plan declares must stay inside the checkout (relative, with no `..` part): " + ", ".join(outside))
    want.timeout = parse_wall(conf.get("check_timeout") or f"{CHECK_TIMEOUT_S}s")
    if not want.files:
        notes.append("phase has no parsable `Files:` list; every change will count as out of scope")
    to_back_up, cap_note = expand_scope(repo, want.files)
    if cap_note:
        notes.append(cap_note)
    saved = back_up(repo, run_dir, to_back_up)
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
    attempts = phase_attempts(run_dir.parent, repo, plan_rel, phase)
    try:
        seen = phase_changes(run_dir.parent, repo, attempts, start_tree)
    except TreeError as exc:
        die(f"cannot compare the checkout with the trees that the phase's earlier attempts left: {exc}")
    if seen.still_open:
        die(f"{', '.join(seen.still_open)}, an earlier attempt of phase {phase} since its last PASS, is still open "
            f"with no closing record: close it with --abort {seen.still_open[0]}, which stops any executor of it "
            "still running and records the changes it observes at recovery, then run the phase again")
    if seen.unrecorded:
        notes.append(f"{', '.join(seen.unrecorded)}, an earlier attempt of the phase, was aborted before --abort "
                     "recorded the changes it observes: none of its changes count as the phase's")
    base, lost, red, kept = start_tree, [], start_tree, []
    first = attempts[0][0] if attempts else None
    if first and first["start_tree"] != start_tree and trees_stored(repo, first["start_tree"]):
        base = first["start_tree"]
        notes.append(f"phase base: the start of {first['run_id']}, the first of {len(attempts)} earlier attempt(s) "
                     "since the phase's last PASS; the red run, grading and review cover the phase's change since")
        # The phase's change lies in its write scope and in the files whose content a closing record of the phase
        # shows; any other change is rejected or not the phase's. The red run measures the checkout with that change
        # undone, so every other file, a grading file or script included, is the one that grading reads.
        scope = {"executor": executor, "files": want.files, "grading_files": grading, "plan": plan_rel}
        try:
            red = revert_to(repo, start_tree, base, lambda p: in_write_scope(scope, p) or p in seen.changes)
        except TreeError as exc:
            die(f"cannot build the tree that the red run measures: {exc}")
        kept = tree_paths(repo, base, red)              # named if the red run passes (refuse_green)
        if unknown := unknown_authors(seen.recovered, seen.unmatched):
            notes.append(f"who made the content of these files is not known: {unknown}; the review shows the ones "
                         "still changed with the phase's change, and nothing asks to put them back")
    elif first and first["start_tree"] != start_tree:
        lost = [state["run_id"] for state, _meta in attempts]
        notes.append(f"phase base lost: the start tree of {first['run_id']}, the phase's first attempt since its last "
                     "PASS, is no longer stored (git gc prunes unreferenced objects), so the red run, grading and "
                     f"review cover this run's own change only; what the earlier attempt(s) changed "
                     f"({earlier_change(seen.changes, seen.recovered, seen.unmatched) or 'nothing they recorded'}) "
                     "is neither graded nor reviewed, and the run's review coverage and the report's Overrides say so")
    start = {"head_before": git(repo, "rev-parse", "HEAD").strip(), "branch_before": branch_of(repo),
             "index_before": index_entries(repo), "git_internals": git_internals(repo), "outside": outside_files(repo),
             "pre": snapshot(repo, track_ignored), "modes_before": tracked_modes(repo)}
    static_on = conf_flag(conf, "static_checks", True)
    runner = static_runner(repo, to_back_up, conf) if static_on else None
    red_run = bool(do_baseline and want.baseline != "skip" and want.acceptance and conf_flag(conf, "baseline", True))
    red_skipped = "" if red_run or not want.acceptance else ("--no-baseline" if not do_baseline else
                                                             "Baseline: skip" if want.baseline == "skip" else
                                                             "baseline = no (executors.conf)")
    baseline, static_pre = [], {}
    if red_run or want.characterize or runner:            # a copy only when something runs in it
        try:
            with grading_copy(repo, red, run_dir, pins) as work:
                if red_run:
                    baseline = red_run_results(work, want)
                if want.characterize:
                    (run_dir / "characterize.before.txt").write_text(
                        characterize(want.characterize, work, want.timeout))
                if runner:
                    try:
                        static_pre = static_findings(work, to_back_up, runner, want.timeout)
                    except (subprocess.TimeoutExpired, OSError) as exc:
                        notes.append(f"static checks skipped before the run ({exc.__class__.__name__})")
        except TreeError as exc:
            die(f"cannot make a grading copy of the start tree: {exc}")
    if red_run:
        (run_dir / "baseline.txt").write_text(
            "\n\n".join(f"$ {b['cmd']}\n[exit {b['rc']}]\n{b['tail']}" for b in baseline) + "\n")
    green_unmarked, char_failed, not_red = judge_red_run(want, baseline)
    if char_failed:
        notes.append("characterization command failed before the change: " + "; ".join(char_failed))
    origin_branch, origin_head = fork_origin(repo)
    named = base != start_tree or lost                  # the earlier attempts' records count only from a phase base
    state = {
        "run_id": run_dir.name, "repo": str(repo), "plan": plan_rel, "plan_hash": text_hash(plan_text(plan)),
        "ticket": revision["ticket"], "revision": revision["n"], "revision_hash": revision["hash"],
        "acceptance_expect": want.expect, "no_baseline": not do_baseline, **saved,
        "phase": phase, "who": who, "executor": executor, "model": model, "name": name, "mode": mode,
        "files": want.files, "follow_through": want.follow, "acceptance": want.acceptance, "grading_files": grading,
        "interfaces": want.interfaces, "interfaces_not_checked": want.interfaces_not_checked,
        "grading_inputs": pins, "grading_inputs_exec": pin_execs, "backed_up": to_back_up, "notes": notes,
        "risk": want.risk, "baseline_mode": want.baseline, "baseline": baseline,
        "baseline_green_unmarked": green_unmarked, "baseline_not_red": not_red, "red_run_skipped": red_skipped,
        "characterize": want.characterize, "check_timeout": want.timeout,
        "pid": os.getpid(), "track_ignored": track_ignored, **start,
        "origin_branch": origin_branch, "origin_head": origin_head,
        "generated_globs": list(generated_globs(conf)), "static_on": static_on, "static_pre": static_pre,
        **(extra or {}),
        "started": time.time(), "start_tree": start_tree, "tree_keep": keep, "phase_base": base,
        "phase_attempts": [state["run_id"] for state, _meta in attempts] if base != start_tree else [],
        "phase_changes": seen.changes if named else {}, "phase_recovered": seen.recovered if named else {},
        "phase_unmatched": seen.unmatched if named else {}, "phase_base_lost": lost, "red_run_kept": kept,
    }
    write_state(run_dir, state)
    return state


def outside_changes(st, repo):
    """The run's changes outside the checkout the snapshot sees: Concord, the Claude/OpenCode config, the main
    checkout's rule files and the folders wt.py linked into this worktree (which writes go straight through). A state
    written before this feature has no stored hashes: skip the comparison rather than report every file new."""
    out = changed_keys(st["outside"], outside_files(repo)) if "outside" in st else []
    for rel, target in linked_targets(repo):
        hits = changed_since(target, st["started"])
        capped = any(h.startswith("... (scan capped") for h in hits)   # the marker is not a path
        paths = [h for h in hits if not h.startswith("... (scan capped")]
        out += [f"{rel}/{h} (linked folder)" for h in paths[:20]]
        if len(paths) > 20:
            out.append(f"{rel}/... ({len(paths) - 20} more, linked folder)")
        if capped:
            out.append(f"{rel}/ (linked folder: scan capped, rest not checked)")
    return out


def run_changes(st, repo):
    """What the run left, the files of a concurrent run aside: HEAD and the branch, the changed files in and outside the
    write scope, build output, the index, the git internals and the changes outside the checkout."""
    files, pre, post = st["files"], st["pre"], snapshot(repo, st["track_ignored"])
    end = SimpleNamespace(post=post, head_after=git(repo, "rev-parse", "HEAD").strip(), branch_after=branch_of(repo),
                          plan_modified=file_hash(repo / st["plan"]) != st["plan_hash"])
    changed, created, deleted = compare(pre, post, repo)
    changed = sorted(set(changed) | (set(mode_changes(repo, st.get("modes_before"))) - set(created) - set(deleted)))
    # The Files of a run that held the lock beside this one: its changes are that run's work, not this run's, so
    # they leave DELETED, the diff size, diff_lines and OUT OF SCOPE alike.
    end.concurrent = lock_shared(repo, st["run_id"])
    end.changed, end.created, deleted = ([p for p in group if in_scope(p, files) or not in_scope(p, end.concurrent)]
                                         for group in (changed, created, deleted))
    # The write scope is the phase's Files: and Follow-through: (a planner session run also writes the plan and the
    # grading files, the tests that grade the phase): a change outside it, like the other changes listed below, rejects
    # the run.
    end.touched = end.changed + end.created
    end.scope_in = [p for p in end.touched if in_write_scope(st, p)]
    # Build and cache output by one rule on both sides of the run (the snapshot before and after it): a cache file the
    # run deleted counts no more than one it created or rewrote, so it leaves DELETED for the generated line.
    globs = tuple(st.get("generated_globs") or GENERATED_GLOBS)
    end.source_oos, generated = split_out_of_scope([p for p in end.touched if not in_write_scope(st, p)], post, globs,
                                                   pre)
    end.gone_oos, gone = split_out_of_scope([p for p in deleted if not in_write_scope(st, p)], post, globs, pre)
    end.deleted, end.generated = [p for p in deleted if p not in gone], sorted(generated + gone)
    end.staged_new = index_changes(repo, st)
    end.internals_changed = changed_keys(st.get("git_internals") or {}, git_internals(repo))
    end.outside_changed = outside_changes(st, repo)
    return end


def run_rejections(st, end):
    """Why the run is rejected: a run that changed anything outside its write scope is not graded. No post-run command
    runs for it and it has no candidate, so PASS is impossible until the planner restores or cleans up and runs --grade.
    The plan counts even where no snapshot sees it (an ignored plan with ignored files untracked)."""
    head, branch = st["head_before"], st["branch_before"]
    return ([f"{p} (out of scope)" for p in end.source_oos]
            + [f"{p} (deleted)" for p in end.gone_oos]
            + ([f"{st['plan']} (plan modified)"] if end.plan_modified and not in_write_scope(st, st["plan"])
               and st["plan"] not in end.source_oos else [])
            + [f"{p} (staged)" for p in end.staged_new]
            + [f"{x} (git internals)" for x in end.internals_changed]
            + [f"{x} (outside the checkout)" for x in end.outside_changed]
            + ([f"HEAD moved {head[:10]} -> {end.head_after[:10]}"] if end.head_after != head else [])
            + ([f"branch changed {branch} -> {end.branch_after}"] if end.branch_after != branch else []))


def take_candidate(st, repo, end):
    """The tree the run left (a rejected run's too: it measures the run's size) and the candidate: that tree, as long as
    nothing rejects the run."""
    end.candidate, end.tree = None, None
    try:
        end.tree = graded_tree(repo, end.rule)
    except TreeError as exc:
        if not end.rejected:
            end.rejected.append(f"the tree could not be captured ({exc})")
    if end.tree and not end.rejected:   # the trees also see a change that git status misses (an assume-unchanged file)
        end.rejected += [f"{p} (out of scope)" for p in tree_paths(repo, st["start_tree"], end.tree)
                         if not in_write_scope(st, p) and (in_scope(p, st["files"]) or not in_scope(p, end.concurrent))]
        end.rejected += [f"{p} (out of scope, changed by {', '.join(st['phase_changes'][p])}, an earlier attempt of the "
                         f"phase: put back its content from the phase base {st['phase_base'][:12]}, then --grade)"
                         for p in phase_leftovers(repo, st, end.tree, end.concurrent)]
        end.candidate = None if end.rejected else end.tree


def measure_change(st, repo, end):
    """Diff size: the run's change from the start tree to the tree it left (its candidate), the added and removed lines
    of each text file it changed, created or deleted, a concurrent run's files aside; no tree holds an ignored file or
    build output, so neither counts."""
    numbers = {p: n for p, n in tree_numstat(repo, st["start_tree"], end.tree).items()
               if in_scope(p, st["files"]) or not in_scope(p, end.concurrent)} if end.tree else {}
    end.stats = {p: "binary" if a is None else f"+{a} -{r}" for p, (a, r) in numbers.items()}
    end.added, end.removed = sum(a or 0 for a, _r in numbers.values()), sum(r or 0 for _a, r in numbers.values())
    end.diff_lines = end.added + end.removed if end.tree else None


def measure_usage(run_dir, st, end):
    """Tokens and cost, exact from OpenCode's store or pi's session files, else a heuristic read of the harness output;
    and the tool calls and denied webfetch hosts, from the same store (OpenCode runs only). An uncertain total (pi_usage)
    is no number: the run's tokens and cost stay None."""
    opencode = st.get("executor") == "opencode"
    end.usage = opencode_usage(st["run_id"]) if opencode else pi_usage(run_dir)
    end.tool_calls = opencode_tool_calls(st["run_id"]) if opencode else None
    # fresh tokens (input + cache writes + output + reasoning); cache reads are stored separately so the figure is
    # comparable to the planner's own `frontier_tokens`
    if not end.usage:
        end.tokens = executor_tokens(run_dir / "output.log")
    elif end.usage["total"] is None:
        end.tokens = None
    else:
        end.tokens = sum(end.usage[k] for k in ("input", "cache_write", "output", "reasoning"))


def log_lines(run_dir, st, end):
    """The lines that stand first in the report, from the run's log: the provider's refusals, the watchdog's line and
    the question of an executor that stopped BLOCKED."""
    log, lines, end.refusals = run_dir / "output.log", [], []
    if not log.exists():
        return lines
    question = executor_blocked(ANSI.sub("", log.read_bytes().decode("utf-8", "replace")))
    if question is not None:
        lines.insert(0, f"EXECUTOR BLOCKED: {question} (answer it in the phase's Decisions, record FAIL --cause "
                        "BLOCKED: not an attempt; a second BLOCKED on this phase is a PLAN_GAP)")
    if end.rc == RESOURCE_RC:                 # the watchdog's RESOURCE LIMIT line ends the log
        lines.insert(0, tail(log, 1))
    # Only a failed run can be a provider refusal, and the refusal ends the log: read its tail, not the source
    # text the executor printed earlier.
    if end.rc != 0 or (end.acceptance_rc and acceptance_problems(st, end.acceptance_rc, end.nothing_ran)):
        end.refusals = provider_refusals(tail(log, 60))
    for label, advice in end.refusals:
        lines.insert(0, f"{label}: {advice} (record a FAIL with --cause PROVIDER; not an executor attempt)")
    return lines


def head_lines(st, end):
    """The executor, the status and the plan of the run, below the reasons that reject it."""
    if end.rc is None:
        status = "MANUAL (session run; verify yourself)"
    else:
        status = {124: "TIMEOUT", RESOURCE_RC: "RESOURCE"}.get(end.rc) or ("OK" if end.rc == 0 else f"EXIT {end.rc}")
    lines = [f"executor: {st['who']}",
             f"status: {status}   mode: {st['mode']}   duration: {int(end.secs // 60)}m{int(end.secs % 60):02d}s   "
             f"plan: {st['plan']}   phase: {st['phase']}"]
    if st.get("revision") is not None:
        lines.append(f"plan revision: {st['revision']} ({str(st.get('revision_hash') or '')[:12]})")
    if end.rejected:
        lines = ["REJECTED (not graded): " + "; ".join(end.rejected),
                 f"  no post-run command ran and there is no candidate: restore with concord.py --restore "
                 f"{st['run_id']} or clean up, then grade the checkout with concord.py --grade {st['run_id']}", *lines]
    return lines


def change_lines(st, repo, end):
    """What the run changed, in its scope and outside it, and the change's size."""
    def describe(p):
        ignored = " [gitignored path]" if end.post.get(p, [""])[0] == "!!" else ""
        if p in end.created:
            return f"{p} (new, {line_count(repo / p)}){ignored}"
        extra = " [file had uncommitted changes before the run]" if p in st["pre"] else ""
        return f"{p} ({end.stats.get(p, 'modified')}){extra}{ignored}"

    follow = st.get("follow_through") or []
    own = [f for f in st["files"] if f not in follow]
    lines = [
        "changed in scope: " + (", ".join(describe(p) for p in end.scope_in) or "none"),
        *(["follow-through: " + (", ".join(p for p in end.scope_in if in_scope(p, follow) and not in_scope(p, own))
                                 or "none")] if follow else []),
        "OUT OF SCOPE (source): " + (", ".join(describe(p) for p in end.source_oos) or "none"),
        "generated (untracked build/cache output; not counted): "
        + (f"{len(end.generated)} file(s): " + ", ".join(end.generated[:5])
           + (", ..." if len(end.generated) > 5 else "") if end.generated else "none"),
        "DELETED: " + (", ".join(end.deleted) or "none"),
    ]
    if end.candidate:
        base = st.get("phase_base") or st["start_tree"]
        lines.append(f"graded candidate: {end.candidate} (the run's change: git diff {st['start_tree']} {end.candidate}"
                     + (f"; the phase's change since its first attempt, which grading and review cover: git diff "
                        f"{base} {end.candidate})" if base != st["start_tree"] else ")"))
    if end.rc == 0 and st["mode"] == "full" and not (end.changed or end.created or end.deleted):
        lines.append(f"NO CHANGES: executor exited {end.rc} without changing any file in the working tree "
                     "(early completion or nothing to do; check the log)")
    if end.grading_changed:
        lines.append("POST-RUN COMMAND CHANGED THE TREE: " + "; ".join(
            f"{t['path']} by `{t['command']}`" for t in end.grading_changed)
            + " (a post-run command must leave the tree and the grading files as it found them; a file it generates "
            "belongs in the phase's own changes or in output that .gitignore or the `generated` setting declares; "
            "PASS is refused until --grade)")
    if end.staged_new:
        lines.append("STAGED BY EXECUTOR: " + ", ".join(end.staged_new)
                     + " (git add; plain `git diff` hides these, review with `git diff HEAD -- <path>`)")
    if end.internals_changed:
        lines.append("GIT INTERNALS CHANGED: " + ", ".join(end.internals_changed)
                     + " (hooks, config or excludes; inspect before any commit, hooks run as you)")
    if end.outside_changed:
        lines.append("OUTSIDE CHECKOUT CHANGED: " + ", ".join(end.outside_changed)
                     + " (Concord, Claude/OpenCode config, main-checkout rule files or linked folders; this "
                       "executor or a concurrent session: check the executor log before any verdict)")
    if end.head_after != st["head_before"]:
        lines.append(f"HEAD MOVED: {st['head_before'][:10]} -> {end.head_after[:10]} (executor committed or reset)")
    if end.branch_after != st["branch_before"]:
        lines.append(f"BRANCH CHANGED: {st['branch_before']} -> {end.branch_after}")
    lines.append(f"diff size: {end.diff_lines} lines (+{end.added} -{end.removed})" if end.tree else
                 "diff size: not measured (the tree could not be captured)")
    return lines


def sandbox_state(run_dir, st):
    """The sandbox the executor ran in, or None for a session run of the planner."""
    if st.get("executor") in ("opencode", "pi"):
        path = run_dir / "sandbox.state"
        return path.read_text().strip() if path.exists() else "unknown"
    if st.get("executor") not in (None, "", "planner"):
        # Every other harness has no sandbox wrapper: the run is recorded as unsandboxed, so the report lists it.
        return f"off (no sandbox wrapper for the {st['executor']} harness)"
    return None


def executor_lines(st, end):
    """The post-run checks, the usage, the sandbox, the network and the risk of the run."""
    lines, calls = [line for line in (end.char_line, end.static_line) if line], end.tool_calls
    if end.usage:
        lines.append(usage_line(end.usage, st.get("model", ""), calls["tool_calls"] if calls else None))
    if end.sandbox is not None:
        lines.append(f"sandbox: {end.sandbox}")
    if st.get("executor") == "opencode":
        lines.append("network: webfetch denied; shell network not mediated")
        if calls and calls["webfetch_attempts"]:
            lines.append("WEBFETCH ATTEMPTED (denied): " + ", ".join(calls["webfetch_attempts"]))
    return [*lines, f"risk: {st.get('risk', 'medium')}  (verification depth; see /concord:run, Check)"]


def interface_lines(st, end):
    """The signature gate's line: one per changed signature, or the count of the signatures checked and not checked."""
    if end.interfaces_changed:
        return [f"INTERFACE CHANGED: {problem}" for problem in end.interfaces_changed]
    named = st.get("interfaces") or []
    if named or st.get("interfaces_not_checked"):
        # no candidate, no grading copy: nothing was compared
        checked = len(named) - end.interfaces_not_found if end.candidate else 0
        not_checked = st.get("interfaces_not_checked", 0) + len(named) - checked
        return [f"interfaces: {checked} checked, {not_checked} not checked"]
    return []


def baseline_lines(run_dir, st):
    """What the acceptance commands gave before the change."""
    bl = st.get("baseline") or []
    if not bl:
        return []
    passed = [b["cmd"] for b in bl if green_result(b["rc"], b.get("nothing_ran"))]
    failed = [b["cmd"] for b in bl if not green_result(b["rc"], b.get("nothing_ran"))]
    if st.get("baseline_mode") == "pass":
        return ["BASELINE WARNING: acceptance was already failing before a behaviour-preserving phase: "
                + "; ".join(failed) if failed else
                "baseline: acceptance passed before the change, as expected for a behaviour-preserving phase"]
    if not failed and st.get("baseline_green_unmarked", True):   # absent key (older state.json): warn
        return ["BASELINE WARNING: acceptance already passed before the change, so it does not test this "
                "phase (TEST_DEFECT), or the phase preserves behaviour (set `Baseline: pass`)"]
    if not failed:
        return ["baseline: every acceptance command passed before the change and is marked (characterization)"]
    lines, not_red = [], st.get("baseline_not_red") or []
    if passed:
        lines.append("BASELINE: these acceptance commands already passed before the change: " + "; ".join(passed))
    if not_red:
        lines.append("BASELINE WARNING: no failing test before the change (a timeout, a command that cannot run, "
                     "one a signal other than an abort ended or a check where nothing ran is no red run): "
                     f"{'; '.join(not_red)}; output: {run_dir / 'baseline.txt'}")
    if not passed and not not_red:
        lines.append("baseline: all acceptance commands failed before the change, as expected "
                     f"(check they failed for the intended reason: {run_dir / 'baseline.txt'})")
    return lines


def closing_lines(run_dir, st, end):
    """The acceptance commands, the backup, the next step and the notes, then the end of the executor's output."""
    log = run_dir / "output.log"
    lines = [
        "acceptance (captured before the run; re-run these, not the plan on disk): "
        + ("; ".join(st["acceptance"]) or "none listed"),
        *([end.acceptance_line] if end.acceptance_line else []),
        f"backup of in-scope files: {run_dir / 'backup' if st['backed_up'] else 'none'}"
        + (f"  (restore: concord.py --restore {st['run_id']})" if st["backed_up"] else ""),
        f"log: {log}" if log.exists() else "log: none (session run)",
        f"record your verdict: concord.py --verdict {st['run_id']} PASS|FAIL [--note ...]",
        *(f"note: {note}" for note in st["notes"]), f"note: {GUARDS_NOTE}"]
    if log.exists():
        # Short tail on success (the planner only needs the report block); longer on failure.
        lines += ["--- executor output (tail) ---", tail(log, 20 if end.rc == 0 else 60)]
    return lines


def run_meta(st, repo, end):
    """The run's closing record (meta.json)."""
    ends = {f: file_identity(repo / f) for f in [*st["backed_up"], *end.changed, *end.created, *end.deleted]}
    calls = end.tool_calls or {"tool_calls": None, "webfetch_attempts": []}
    return {
        "run_id": st["run_id"], "repo": st["repo"], "who": st["who"], "executor": st.get("executor", ""),
        "model": st.get("model", ""), "name": st.get("name", ""), "mode": st["mode"], "rc": end.rc,
        "seconds": round(end.secs, 1), "plan": st["plan"], "phase": st["phase"], "plan_modified": end.plan_modified,
        "files": st["files"], "acceptance": st["acceptance"], "acceptance_expect": st.get("acceptance_expect") or [],
        "changed": end.changed, "created": end.created,
        "start_tree": st["start_tree"], "candidate": end.candidate, "rejected": end.rejected,
        "phase_base": st.get("phase_base") or st["start_tree"], "phase_attempts": st.get("phase_attempts") or [],
        **{key: st.get(key) or {} for key in PHASE_RECORDS},
        "phase_base_lost": st.get("phase_base_lost") or [], "end_tree": end.tree,
        "grading_files": st["grading_files"], "grading_inputs": st.get("grading_inputs") or {},
        "grading_inputs_exec": st.get("grading_inputs_exec") or {},
        "grading_changed": end.grading_changed, "interfaces_changed": end.interfaces_changed,
        "tree_keep": end.rule["tree_keep"],
        "generated_globs": list(st.get("generated_globs") or GENERATED_GLOBS), "concurrent_files": end.concurrent,
        "acceptance_after_rc": end.acceptance_rc, "acceptance_after_nothing_ran": end.nothing_ran,
        "tool_calls": calls["tool_calls"], "webfetch_attempts": calls["webfetch_attempts"],
        "deleted": end.deleted, "out_of_scope": end.source_oos, "generated": end.generated,
        "backed_up": st["backed_up"], "concurrent": end.concurrent,
        "head_before": st["head_before"], "head_after": end.head_after, "branch_before": st["branch_before"],
        "origin_branch": st.get("origin_branch"), "origin_head": st.get("origin_head"),
        "branch_after": end.branch_after, "started": st["started"], "verdict": None, "cause": None,
        "provider_refusals": [label for label, _ in end.refusals],
        "risk": st.get("risk"), "baseline_mode": st.get("baseline_mode"),
        "baseline_rc": [b["rc"] for b in st.get("baseline") or []],
        "diff_lines": end.diff_lines, "no_baseline": st.get("no_baseline"),
        "backup_hashes": st.get("backup_hashes") or {},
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
        "characterization": end.char_line or None, "staged": end.staged_new,
        "git_internals_changed": end.internals_changed, "sandbox": end.sandbox,
        "plan_hash_after": file_hash(repo / st["plan"]), **end.graded, "executor_tokens": end.tokens,
        "ticket": st.get("ticket"), "revision": st.get("revision"), "revision_hash": st.get("revision_hash"),
        "executor_cache_read": end.usage["cache_read"] if end.usage else None, "static_new": end.static_new,
        "executor_cost": end.usage["cost_usd"] if end.usage else None, "usage": end.usage,
        "outside_changed": end.outside_changed,
    }


def finish_run(run_dir, rc, secs=None, st=None):
    """Snapshot after the run and write report.md + meta.json. Returns the report text. An executor run passes its
    start state from memory, so the executor cannot rewrite the hashes that grade it; that state is written back to
    state.json, which --grade reads."""
    if st is not None:
        write_state(run_dir, st)
    st = st if st is not None else json.loads((run_dir / "state.json").read_text())
    repo = Path(st["repo"])
    secs = secs if secs is not None else time.time() - st["started"]
    # D4: an executor's `FOUND: path:line fact` lines reach this plan's notes file, once each, for later tasks.
    record_found_notes(repo, st.get("plan"), run_dir / "output.log")
    end = run_changes(st, repo)
    end.rc, end.secs, end.rejected = rc, secs, run_rejections(st, end)
    # The candidate: the checkout as the executor left it. Every post-run command is watched; a command that
    # changes the tree refuses PASS, because the acceptance results would not describe the candidate.
    end.rule = {**st, "tree_keep": sorted(set(st["tree_keep"]) | set(end.scope_in)), "concurrent_files": end.concurrent}
    take_candidate(st, repo, end)
    measure_change(st, repo, end)
    end.graded = graded_state(repo, st, end.post)     # what a verdict holds the checkout to besides the tree and plan
    end.static_line, end.static_new, end.char_line, end.acceptance_rc, end.acceptance_line, end.grading_changed, \
        end.nothing_ran, end.interfaces = post_run_checks(run_dir, st, end.rule, end.candidate, end.touched,
                                                          end.generated, rc) if end.candidate else \
        ("", {}, "", [], "", [], [], [])
    end.interfaces_changed = [p for p in end.interfaces if not p.endswith(": not found")]
    end.interfaces_not_found = len(end.interfaces) - len(end.interfaces_changed)
    measure_usage(run_dir, st, end)
    end.sandbox = sandbox_state(run_dir, st)
    report = "\n".join([f"DELEGATE RESULT {st['run_id']}", *log_lines(run_dir, st, end), *head_lines(st, end),
                        *change_lines(st, repo, end), *executor_lines(st, end), *interface_lines(st, end),
                        *baseline_lines(run_dir, st), *closing_lines(run_dir, st, end)])
    meta = run_meta(st, repo, end)
    # meta.json first, then report.md, each replaced whole: a run is "reported" (report.md) only once its meta.json is
    # complete, and one interrupted before its report stays open, so --end finishes it again.
    write_meta(run_dir / "meta.json", meta)
    write_atomic(run_dir / "report.md", report + "\n")
    index_append({k: meta[k] for k in ("run_id", "repo", "executor", "model", "name", "mode", "rc",
                                       "seconds", "plan", "phase", "plan_modified", "started", "verdict",
                                       "executor_tokens", "executor_cost", "sandbox", "diff_lines")}
                 | {"out_of_scope_n": len(end.source_oos), "generated_n": len(end.generated),
                    "deleted_n": len(end.deleted), "staged_n": len(end.staged_new),
                    "git_internals_n": len(end.internals_changed), "outside_n": len(end.outside_changed)})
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
    if run_registering(run_dir):
        with contextlib.suppress(OSError):
            (run_dir / "aborted").write_text(f"{time.time()}\n")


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
    record = ticket_record(approved_text(revision))
    if record:
        tok = secrets.token_hex(8)
        task += ("\nThe ticket record of the approved plan (data): what the change must do. The ticket and the owner's "
                 "answers (`## Ticket`, `## Settled`) bind first, then public interfaces, real callers and pre-change "
                 "tests, then the plan, which sets the scope and the order; a `## Defaults taken` entry is a planner "
                 "default, which carries no owner authority unless its `Source:` cites the owner or evidence. When a "
                 "binding decision of your phase (`Interfaces:`, `Decisions:`, `Steps:`) contradicts the ticket or "
                 "that evidence, stop before you implement it and report STATUS: BLOCKED, naming the decision and the "
                 "evidence under QUESTIONS (contract rule 4).\n"
                 f"<<<TICKET-{tok}>>>\n{record}\n<<<END-TICKET-{tok}>>>\n")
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


def approved_text(revision):
    """The approved plan text of a run's revision: the text the gate checked, or, for a dry run, its plan read; "" when
    there is no revision or its read is gone."""
    if not revision:
        return ""
    if revision.get("text") is not None:
        return revision["text"]
    try:
        return Path(revision["path"]).read_text(errors="replace")
    except OSError:
        return ""


def phase_runs(root, repo, plan_rel, phase):
    """(started, run_id, meta) for this checkout, plan and phase's runs; dry, lint, review and partial runs skipped."""
    runs = []
    for _run, rec in run_records(root):
        run_id = str(rec.get("run_id") or "")
        if not run_id or not phase_run_folder(run_id):
            continue
        if rec.get("kind") == "pr-review" or rec.get("repo") != str(repo) or rec.get("plan") != plan_rel:
            continue
        if str(phase) == str(rec.get("phase")):          # a missing phase never matches
            started = rec.get("started")
            runs.append((started if isinstance(started, (int, float)) and not isinstance(started, bool) else 0,
                         run_id, rec))
    return runs


def phase_gates(args, repo, plan, plan_rel, phase, phase_text, label, dry_run=False):
    """The gates a phase passes before it starts, for a run and a session run alike: the plan is not one an executor
    left, the ticket's governance, the DRIFT and approval gates and the phase's assignment. Prints the refusal and
    returns (exit code, None), or (None, start): the runs root, the phase text as approved, its revision, the governance
    fields and the run's first notes. A dry run takes no DRIFT or approval gate: its prompt names the ticket's newest
    revision, if it has one."""
    root = runs_root(repo)
    if refusal := plan_change_check(repo, plan, plan_rel):
        die(refusal)
    approval = " ".join((args.user_approved or "").split())     # the owner's words: they lift a DRIFT BLOCK only
    # the gate below holds the approved text to the plan's; once on, a ticket stays governed (ticket_governed)
    tid = ticket_id(repo, plan_rel)[0]
    gov_on = governed(approval_text(plan_text(plan))) or ticket_governed(root, tid, plan_text(plan))
    if args.parent and not gov_on:
        die(GOVERN_OPT_IN)
    relayed, approval = (approval, "") if gov_on else ("", approval)      # governed: relayed words lift nothing
    if relayed and not dry_run:
        record_relayed(root, tid, phase, relayed)
    if dry_run:
        revision = current_revision(root, (load_drift(root).get("tickets") or {}).get(tid), plan_text(plan))
    else:
        code, refusal, revision = plan_gates(repo, plan_rel, plan_text(plan), approval)
        if code:
            print(refusal)
            return code, None
        phase_text = extract_phase(revision["text"], phase)      # the phase as approved (equal to the plan's own)
    gov = None
    if gov_on:
        gov = govern_start(repo, root, plan_rel, phase, parse_files(phase_text), label, args.parent, dry_run)
    if gov and gov.get("refusal"):
        print(gov["refusal"])
        return GOVERN_REFUSED, None
    notes = [f"user approved: {approval}"] if approval else []
    if relayed:
        notes.append(f"governed ticket: the relayed words ({relayed}) are recorded as a refusal and lift nothing")
    return None, SimpleNamespace(root=root, phase_text=phase_text, revision=revision, gov=gov, notes=notes)


def edit_scope_note(allow_edit, files, executor):
    """The note on how the harness holds the phase's write scope."""
    if allow_edit:
        return [f"edit scope enforced: OpenCode may edit only the {len(files)} Files: and Follow-through: entries, "
                "never the plan or a grading file (edit/write/patch tools; shell redirection is not covered)"]
    if allow_edit is not None:
        return ["edit scope enforced: no Files: entries, so OpenCode's edit tools may edit nothing (shell "
                "redirection is not covered)"]
    return [f"edit scope is advisory on {executor} (contract only)"] if files else []


def print_dry_run(run_dir, repo, who, phase_text, shown, env, notes):
    """What the run would do: the command, the sandbox, the environment's names, the phase's fields and the notes."""
    files = parse_files(phase_text)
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


def refuse_green(run_dir, green, kept=()):
    """Close a run whose acceptance already passes before the change; no executor starts. `kept`: the files that differ
    from the phase base outside the phase's change, which the red run measured as the checkout holds them."""
    shown = ", ".join(kept[:8]) + (f" and {len(kept) - 8} more" if len(kept) > 8 else "")
    msg = (f"NOT RUN {run_dir.name}: these acceptance commands already pass BEFORE the change: "
           f"{'; '.join(green)}. Mark each (characterization) if it guards existing behaviour, or fix the "
           f"test (TEST_DEFECT); set Baseline: pass if the whole phase preserves behaviour; --force runs "
           f"anyway. Baseline output: {run_dir / 'baseline.txt'}"
           + (f". The red run measured these files, which differ from the phase base outside the phase's change, as "
              f"the checkout holds them: {shown}; check them first" if kept else ""))
    (run_dir / "report.md").write_text(msg + "\n")
    (run_dir / "aborted").write_text(f"{time.time()}\n")     # terminal, no executor verdict: the report skips it
    print(msg)
    return 6


def cmd_run(args, target, phase):
    conf = load_conf()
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
    contract = CONTRACT.read_text().strip()
    who = f"{name} -> {executor} {model} [{billing(executor, model)}] (from {source})"

    code, start = phase_gates(args, repo, plan, plan_rel, phase, phase_text, name or executor, args.dry_run)
    if start is None:
        return code
    root, phase_text, revision, gov, notes = start.root, start.phase_text, start.revision, start.gov, start.notes
    files = parse_files(phase_text)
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
    notes += edit_scope_note(allow_edit, files, executor)
    if args.dry_run:
        print_dry_run(run_dir, repo, who, phase_text, shown, env, notes)
        return 0

    acquire_lock(repo, run_dir.name, files=files)
    try:
        code, refusal = register_run(root, run_dir, repo, plan_rel, phase, gov)
        if code:                         # the finally below releases the lock
            print(refusal)
            return code
        st = start_state(run_dir, repo, plan, plan_rel, phase, phase_text, who, "full",
                         not args.no_ignored and conf_flag(conf, "track_ignored", True), notes,
                         executor=executor, model=model, name=name, conf=conf, do_baseline=not args.no_baseline,
                         revision=revision, extra=run_extra(gov))
        green = st.get("baseline_green_unmarked") or []
        if green and not args.force:
            return refuse_green(run_dir, green, st.get("red_run_kept") or [])
        if green:
            st["notes"].append("forced: acceptance already green before the change: " + "; ".join(green))
            st["baseline_forced"] = green                       # the report lists it under Overrides
            write_state(run_dir, st)
        bl_note = (f"; baseline: {baseline_failing(st)}/{len(st['baseline'])} acceptance commands fail before the change"
                   if st["baseline"] else "")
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


def cmd_lint(args):
    """Zero-token pre-flight of one phase and the plan head: ACCEPTANCE LINT and PLAN LINT lines, no model call.
    A MODEL word, --via, --model and --dry-run are accepted and ignored (older callers)."""
    phase = args.lint
    repo, plan, _plan_rel, phase_text = load_plan_phase(args, phase)
    files = parse_files(phase_text)
    for f in acceptance_lint(repo, phase_text, files):
        print(f"ACCEPTANCE LINT: {f}")
    text = plan_text(plan)
    approved = approval_text(text)
    for line in conflict_lines(acceptance_conflicts(repo, approved), phase):
        print(f"ACCEPTANCE CONFLICT: {line}")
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
    if not plan_section(approved, "Ticket", fences=True):
        print("PLAN LINT: no `## Ticket` section: paste the ticket there verbatim, in a code fence; the executor, the "
              "verifier and the reviewers read it from the approved plan")
    elif end := ticket_outside_fence(approved):
        print(f"PLAN LINT: the ticket in `## Ticket` stands outside a code fence, so the ticket record's copy ends at "
              f"{end}: paste it verbatim between fence lines (```text, or a longer fence than any the ticket holds), "
              "so that its own headings stay in it")
    for entry in default_entries(approved):
        if not re.search(r"\bSource:", entry):
            print("PLAN LINT: a `## Defaults taken` entry names no `Source:` (owner, evidence with its citation, or "
                  f"planner default): {entry}")
    cases = repo_cases(repo)
    if cases and (parse_executor(phase_text) or "").lower() not in ("planner", "session") and in_scope(cases, files):
        print(f"PLAN LINT: phase {phase} lists the Cases file {cases} in Files; only the session merges case changes "
              "(KB step)")
    entries, settings = load_models()
    executor = parse_executor(phase_text)
    if "steps" not in fields and executor_tier(executor, entries, settings) == "assisted":
        print(f"PLAN LINT: phase {phase}: executor {executor or settings.get('default', '')} is assisted (models.conf "
              "frontier) and the phase has no Steps:; an assisted executor gets the method as Steps")
    size = plan_number(text, "Size")
    added = re.search(r"^Tests:\s*\+(\d[\d,_]*)", head, re.M)
    if size is not None and added:
        n = int(re.sub(r"[,_]", "", added.group(1)))
        if n * 2 > size:
            print(f"PLAN LINT: Tests: +{n} is more than half of Size: ~{size}; the test budget is 1, 2 or 4 new "
                  "cases per behaviour by Risk (lean-testing)")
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


def cmd_begin(args):
    phase, conf = args.begin, load_conf()
    repo, plan, plan_rel, phase_text = load_plan_phase(args, phase)
    label = clean_executor_name(args.label or "") or parse_executor(phase_text) or "implementer"
    executor = session_executor_for(label, phase)
    track_ignored = not args.no_ignored and conf_flag(conf, "track_ignored", True)
    who = f"{label} -> {executor} [{billing(executor, '')}] (session run)"
    code, start = phase_gates(args, repo, plan, plan_rel, phase, phase_text, label)
    if start is None:
        return code
    root, gov = start.root, start.gov
    files = parse_files(start.phase_text)
    run_dir = new_run_dir(root, label, phase)
    acquire_lock(repo, run_dir.name, manual=True, files=files)
    try:
        code, refusal = register_run(root, run_dir, repo, plan_rel, phase, gov)
        if code:
            release_lock(repo, run_dir.name)
            print(refusal)
            return code
        st = start_state(run_dir, repo, plan, plan_rel, phase, start.phase_text, who, "session", track_ignored,
                         start.notes, executor=executor, model=label, name=label, conf=conf,
                         do_baseline=not args.no_baseline, revision=start.revision, extra=run_extra(gov))
    except BaseException:
        unregister_run(run_dir)
        release_lock(repo, run_dir.name)
        raise
    bl = st["baseline"]
    if not bl:
        bl_line = f"baseline: not run (Baseline: {st['baseline_mode']})"
    elif st["baseline_mode"] == "fail" and all(green_result(b["rc"], b.get("nothing_ran")) for b in bl):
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


def cmd_end(args):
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


def record_abort_change(repo, run_dir):
    """abort.json of a run that --abort closes before it wrote its meta.json, the changes observed at recovery: the
    files the checkout shows changed since the run started (its start snapshot against the checkout now, the files of
    a run beside it aside) and the tree the checkout holds. It is no closing record: a change that the owner or any
    other process made after the run stopped looks the same, so phase_changes counts no file it names as the run's
    work (`phase_recovered` while it is the newest record of the file), and a later attempt of the phase reviews those
    files and is never rejected for them. Returns the
    files it records. A run whose state holds no start tree or start snapshot (refused or stopped before start_state
    wrote them) changed nothing and gets none. A tree that cannot be captured leaves the snapshot's files alone in
    the record."""
    st = read_json(run_dir / "state.json") or {}
    if not st.get("start_tree") or "pre" not in st or (run_dir / "meta.json").exists():
        return []
    changed, created, deleted = compare(st["pre"], snapshot(repo, st.get("track_ignored", True)), repo)
    changed = sorted(set(changed) | (set(mode_changes(repo, st.get("modes_before"))) - set(created) - set(deleted)))
    shared, files = lock_shared(repo, run_dir.name), st.get("files") or []
    mine = lambda group: [p for p in group if in_scope(p, files) or not in_scope(p, shared)]
    try:
        tree = graded_tree(repo, st)
    except TreeError as exc:
        tree = None
        print(f"note: the tree {run_dir.name} left could not be captured ({exc}); its record holds the files the "
              "checkout shows it changed", file=sys.stderr)
    rec = {"record": "changes observed at recovery", "run_id": run_dir.name, "start_tree": st["start_tree"],
           "end_tree": tree, "files": files, "grading_files": st.get("grading_files") or [],
           "concurrent_files": shared, "changed": mine(changed), "created": mine(created), "deleted": mine(deleted),
           "at": time.time()}
    write_atomic(run_dir / "abort.json", json.dumps(rec, indent=1))
    return observed_change(repo, rec)


def cmd_abort(args):
    """Close an open run (run_open), one whose close was cut between its meta.json and its report.md included: a
    session run's lock is released; a live executor run is stopped first
    (stop_executor), so its writer never outlives its lock. A run begun in another checkout that still exists is
    aborted there."""
    repo = repo_root(args.repo or os.getcwd())
    run_dir = find_run(repo, args.abort, want="open")
    with contextlib.suppress(OSError):                         # a checkout that cannot be looked up keeps no run open
        made_in = Path(str((read_json(run_dir / "state.json") or {}).get("repo") or ""))
        if str(made_in) not in ("", ".") and made_in.is_dir() and made_in.resolve() != repo.resolve():
            die(f"{run_dir.name} was begun in {made_in}, not in {repo}; run --abort there")
    stop_executor(repo, run_dir.name)
    observed = record_abort_change(repo, run_dir)
    lock = lock_file(repo)
    if lock.exists():
        with lock_guard(lock) as holders:                   # the dispatcher of a stopped run released its own holder
            if any(h.get("run") == run_dir.name for h in holders):
                write_holders(lock, [h for h in holders if h.get("run") != run_dir.name])
    (run_dir / "aborted").write_text(f"{time.time()}\n")     # the report no longer waits for this run
    print(f"aborted {run_dir.name}; lock released. Backup (if any): {run_dir / 'backup'}")
    if observed:
        print(f"changes observed at recovery: {', '.join(observed)} (recorded in {run_dir / 'abort.json'}); who "
              "changed them is not known, so a later attempt of the phase reviews them and is not rejected for them")
    return 0


def plan_change_check(repo, plan, plan_rel):
    """The refusal when the plan on disk is still the version an executor wrote during the newest reported run of the
    same plan (its acceptance commands would run as the user, even once that text is approved), else "". Only a run
    whose state records executor "planner" may edit its plan."""
    last = latest_run(repo, "reported")
    if last is None:
        return ""
    prev, meta = (read_json(last / name) or {} for name in ("state.json", "meta.json"))
    if prev.get("plan") == plan_rel and meta.get("plan_modified") and prev.get("executor") != "planner" \
            and meta.get("plan_hash_after") == text_hash(plan_text(plan)):
        return (f"the plan on disk is still the version the executor wrote during {last.name}; restore it first (the "
                f"approved text it ran: {last / 'plan.snapshot.md'}), its acceptance commands run as you")
    return ""
