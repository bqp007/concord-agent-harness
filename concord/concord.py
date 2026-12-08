#!/usr/bin/env python3
"""Run one PLAN.md phase on an external coding-agent CLI under the shared executor contract.

Usage:
  concord.py [MODEL] PHASE [--plan PLAN.md] [--via EXECUTOR] [--model ID]
              [--wall 30m] [--repo DIR] [--extra TEXT] [--no-ignored] [--no-baseline] [--force] [--dry-run]
              [--user-approved QUOTE]
  concord.py --lint PHASE [--plan PLAN.md] [--repo DIR]                   # zero-token pre-flight: ACCEPTANCE LINT and PLAN LINT lines;
                                              # writes the plan read for the plan-verifier and prints PLAN-READ: <path>
  concord.py --plan-verdict FILE [--plan PLAN.md] [--repo DIR]            # record the plan-verifier's answer (VERDICT, PLAN-HASH)
  concord.py --review RUN_ID|last [MODEL] [--repo DIR] [--files GLOBS] [--exclude GLOBS]
                                              # read-only review of a run's diff (prompt in REVIEW.md)
  concord.py --review RUN_ID|last --packet                                # prompt file for a Claude reviewer subagent (subscription)
  concord.py --review-record RUN_ID|last --reviewer NAME --file F         # store that reviewer's answer on the run (it quotes
                                              # the packet_sha of a packet of that run)
  concord.py --review-pr PR [MODEL] [--delta] [--repo DIR] [--files GLOBS] [--exclude GLOBS]
              [--tier low|medium|high] [--packet] [--dry-run] [--wall 10m] [--via X] [--model M]
              [--user-approved QUOTE]          # with --exclude: the owner's words waive an excluded file only by naming it
                                              # read-only review of an open GitHub PR at its head (N | owner/repo#N | URL)
                                              # --delta: review only the fix commits since the latest reviewed head
                                              # --findings FILE: with --delta, another reviewer's findings for the PR's ledger
  concord.py --pr-status PR [--repo DIR]                                 # recorded PR reviews and the gate state of the current head
                                              # (exit 0 only when it is REVIEWED)
  concord.py --begin PHASE [--label NAME] [--plan PLAN.md] [--repo DIR] [--user-approved QUOTE]
                                              # before a Claude implementer / planner run
  concord.py --end RUN_ID|last [--repo DIR]                                # after it: same report as a CLI run
  concord.py --abort RUN_ID|last [--repo DIR]
  concord.py --estimate [--plan PLAN.md] [--repo DIR]                     # phase minutes, lanes, critical path, ETA from the run ledger
  concord.py --phases [--plan PLAN.md] [--repo DIR]                       # each approved phase and the state its runs leave it in
  concord.py --report [--plan PLAN.md] [--repo DIR]                       # test report for the owner's acceptance test; stops the drift clock
  concord.py --verdict RUN_ID|last PASS|FAIL [--cause EXECUTOR|PLAN_GAP|TEST_DEFECT|FLAKY|PROVIDER|BLOCKED] [--note TEXT]
              [--tokens N]
  concord.py --suite --base REV [--plan PLAN.md] [--repo DIR]            # old-test check: the base's tests on the base and
                                              # on the checkout (exit 1 when a regression or lost test is undeclared)
  concord.py --route direct|repair|ask|needs-decision|plan --note REASON (--plan PLAN.md [--label TICKET] | --label TICKET)
              [--outcome delivered|withheld|rerouted|stopped] [--model MODEL] [--repo DIR]   # record a route of /concord:run
  concord.py --resolve "MODEL WORDS"
  concord.py --models [--verify]
  concord.py --list | --check
  concord.py --show RUN_ID|last [--repo DIR]
  concord.py --restore RUN_ID|last [--repo DIR]
  concord.py --mutate RUN_ID|last [--max 10] [--repo DIR]      # opt-in: mutants of the run's own lines, in a
                                              # copy of its candidate; a check off its expected result stops it

MODEL is a name from models.conf ("deepseek pro", "kimi-k3", "glm 5.3"), a raw provider/model ID,
or an executor name (qwen, opencode, pi, dsh, kimi). Without MODEL, the phase's `Executor:` line
decides, then `default` in models.conf.

Billing rule: Claude models (sonnet, haiku, opus) never run here. They run as Claude Code's
implementer subagent on the Claude subscription; `planner` phases are done by the planning
session itself. Wrap both with --begin / --end so they get the same backup, scope report and
plan-integrity check. The billing guard is a filter on the model's name: it refuses a model id that
holds a Claude family word (claude, anthropic, sonnet, opus, haiku) on another harness, and a harness
started without an explicit model. It cannot see which provider or account a harness routes an id to.

The script grades the work and leaves the judgment to the planner. It snapshots the working tree (including
gitignored paths), hashes the plan, runs the CLI in the repo root, and reports the in-scope changes and what rejects
the run: changes outside the phase's write scope, its `Files:` and `Follow-through:` lists (source counted; build and
cache output listed separately), deletions, index changes, git hooks/config edits, branch or HEAD movement, and an
edit to the plan file. On OpenCode the write scope is enforced through its edit permission rules; elsewhere it is
advisory. A run it does not reject gets a candidate, the checkout's tree, and its acceptance commands run on a grading
copy of that tree against each command's expected result (exit 0, or a failing test for one marked `(fails until`).
The planner reads the diff and those results, records the verdict with --verdict (a PASS is refused while a result is
not the expected one or the checkout no longer holds the graded candidate and state) and names a FAIL's cause.
Before the executor starts, the acceptance commands run once on a grading copy of the untouched tree (red run): a
phase whose acceptance already passes is not run (exit 6), because its tests do not test it.
Exit codes: 1 --pr-status short of REVIEWED, --plan-verdict REVISE, a partial --restore, --fork-graded with no run or no
PASS for the fork, --suite with an undeclared regression or lost test; 2 usage, plan, lock or run state (a declared
path that leaves the checkout, a lock that cannot be read, --grade or --restore beside a live run, a run id that does
not fit the command, a verifier or review answer that does not hold one answer, a closed or empty PR, --mutate of a run
with no candidate, a --suite that cannot run); 3 a Claude model on the run path,
a tool (git, gh) missing or failing, a model review that ended with no usable answer, --check with a required tool
missing; 4 unknown model (--fork-graded: a run in the fork or --dest is open); 5 billing guard; 6 baseline; 7 PASS
refused (an acceptance result missing or not the expected one, a rejected run, a checkout that no longer holds the
graded candidate, its grading files or the state it was graded in), or --grade refused (the checkout differs from the
run's start outside its write scope); 8 PR review-round cap; 9 provider refusal; 10 DRIFT BLOCK or a reported plan;
11 plan text with no plan-verifier APPROVE, or the approved revision's plan read gone, unreadable or changed after it;
75 PR head unsettled or unverified (gh's head and the fetched pull ref differ, or one is unreadable; run again); 124
timeout; 125 resource limit (run watchdog, or free disk below the floor); 130 a delegate run interrupted (its executor
stopped and its lock released).
Run artifacts live in <git-common-dir>/concord/<run-id>/ (outside the working tree).
Repository notes for executors: ~/.claude/concord/repo-notes/<repo-dir-name>.md (binding facts,
kept short; prepended to every task for that repository).
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
from importlib import import_module
from pathlib import Path

HERE = Path(__file__).resolve().parent
if sys.path[:1] != [str(HERE)]:
    sys.path.insert(0, str(HERE))
# Concord caches no bytecode of its own: a file in __pycache__/ or concordlib/__pycache__/, which Python would run in
# place of the module, is never its own, and the tamper watch (outside_files) hashes it.
sys.dont_write_bytecode = True
from concordlib.plan import phase_key
from concordlib.base import _rel_files, die, keep_git_layout, load_conf, load_models, phase_arg, repo_root
from concordlib.executors import EXECUTORS, MODE_ENFORCED, billing, clean_env, resolve_bin, resolve_target
from concordlib.store import find_run
from concordlib.gates import cmd_drift, cmd_drift_hook, cmd_plan_verdict
from concordlib.decisions import cmd_govern_check
from concordlib.review import cmd_review, cmd_review_packet, cmd_review_record
from concordlib.prreview import cmd_pr_status, cmd_review_pr
from concordlib.runs import cmd_abort, cmd_begin, cmd_end, cmd_lint, cmd_run
from concordlib.verdicts import CAUSES, cmd_fork_graded, cmd_grade, cmd_verdict
from concordlib.report import cmd_estimate, cmd_phases, cmd_report
from concordlib.routes import OUTCOMES, ROUTES, cmd_route
from concordlib.suite import cmd_suite


def cmd_resolve(text):
    entries, _ = load_models()
    res = resolve_target(text, entries)
    res["billing"] = billing(res["executor"], res["model"])
    print(json.dumps(res))
    return 0


def cmd_models(verify):
    entries, settings = load_models()
    listed, checked, notes = set(), (), []
    if verify:
        # Both catalogs are public; `opencode models` prints nothing in some builds.
        import urllib.request
        for prefix, url, label in (("opencode/", "https://opencode.ai/zen/v1/models", "Zen"),
                                   ("opencode-go/", "https://opencode.ai/inference/go/v1/models", "Go")):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "concord.py/1.0"})  # 403 without a UA
                with urllib.request.urlopen(req, timeout=20) as resp:
                    data = json.loads(resp.read().decode())
                items = data.get("data", data) if isinstance(data, dict) else data
                ids = {prefix + (x.get("id") if isinstance(x, dict) else str(x)) for x in items}
                listed |= ids
                checked += (prefix,) if ids else ()      # mark only the lines of a catalog that answered
                if not ids:
                    notes.append(f"note: {label} catalog returned no models")
            except Exception as exc:  # network or format problem: say so, do not guess
                notes.append(f"note: {label} catalog not reachable ({exc.__class__.__name__}); not checked")
    print(f"default: {settings.get('default') or '(none: ask)'}   lint: {settings.get('lint') or '(default)'}   "
          f"ladder: {' > '.join(x.strip() for x in settings.get('ladder', '').split(',') if x.strip()) or '-'}")
    for e in entries:
        mark = ""
        if e["model"].startswith(checked):
            cat = "Go" if e["model"].startswith("opencode-go/") else "Zen"
            mark = "  [available]" if e["model"].split("#")[0] in listed else f"  [NOT LISTED in the {cat} catalog]"
        names = e["aliases"][0] + (f" ({', '.join(e['aliases'][1:])})" if len(e["aliases"]) > 1 else "")
        print(f"{names:32s} {e['executor']:9s} {e['model']:32s} {billing(e['executor'], e['model'])}{mark}")
    for note in notes:
        print(note)
    return 0


def cmd_show(args):
    repo = repo_root(args.repo or os.getcwd())
    run_dir = find_run(repo, args.show, want="shown")
    report = run_dir / "report.md"
    if not report.exists():
        die(f"{run_dir.name} has no report yet (open session run? finish it with --end {run_dir.name})")
    print(report.read_text())
    return 0


def cmd_list():
    conf = load_conf()
    for name in EXECUTORS:
        binary = resolve_bin(name, conf) or "NOT FOUND"
        modes = "readonly enforced" if name in MODE_ENFORCED else "readonly by contract only"
        print(f"{name:9s} {binary}   default model: {conf.get(name + '.model') or '-'}   {modes}")
    print("claude    implementer subagent (sonnet / haiku / opus) on the Claude subscription; wrap with --begin / --end")
    print("planner   the planning session itself (tests, trivial edits); wrap with --begin PHASE --label planner / --end")
    return 0


def _same_bytes(a, b):
    try:
        with open(a, "rb") as fa, open(b, "rb") as fb:
            return fa.read() == fb.read()
    except OSError:
        return False


def _differing(a, b):
    """The relative paths of the files that only one of the folders `a` and `b` holds, or whose bytes differ; compiled
    Python does not count."""
    mine, theirs = _rel_files(a), _rel_files(b)
    return sorted(r for r in {*mine, *theirs} if "__pycache__" not in r.split(os.sep)
                  and (r not in mine or r not in theirs or not _same_bytes(mine[r], theirs[r])))


def release_lines():
    """--check lines: the installed plugin and dispatcher against their marketplace source, or the record that
    could not be read. Never raises: any unreadable, malformed or wrongly shaped record is 'not checked'."""
    prefix = f"{'release':9s} "
    P = Path.home() / ".claude" / "plugins"
    try:
        entry = json.loads((P / "installed_plugins.json").read_text())["plugins"]["concord@concord"][0]
        install_path, version = entry["installPath"], entry["version"]
        if not isinstance(install_path, str):
            raise ValueError(install_path)
    except Exception:
        return [prefix + f"not checked: no concord@concord in {P}/installed_plugins.json"]
    try:
        market = json.loads((P / "known_marketplaces.json").read_text())["concord"]["installLocation"]
        M = Path(market)
    except Exception:
        return [prefix + f"not checked: no concord marketplace in {P}/known_marketplaces.json"]
    manifest = M / ".claude-plugin" / "marketplace.json"
    try:
        item = next(p for p in json.loads(manifest.read_text())["plugins"] if p.get("name") == "concord")
        source = M / item["source"]
    except Exception:
        return [prefix + f"not checked: no concord plugin in {manifest}"]
    out = []
    if not os.path.isdir(source):
        out.append(prefix + f"not checked: no plugin source at {source}")
    elif not os.path.isdir(install_path):
        out.append(prefix + f"not checked: no installed plugin at {install_path}")
    else:
        differs = _differing(source, install_path)
        if differs:
            out.append(prefix + f"plugin concord@concord {version}: differs from {source} in {len(differs)} file(s): "
                       f"{', '.join(differs)}; update: claude plugin marketplace update concord && "
                       "claude plugin update concord@concord")
        else:
            out.append(prefix + f"plugin concord@concord {version}: in sync with {source}")
    D = M / "concord" / "concord.py"
    if not os.path.isfile(D):
        out.append(prefix + f"not checked: no dispatcher source at {D}")
    elif _same_bytes(D, Path(__file__)) and not _differing(HERE / "concordlib", M / "concord" / "concordlib"):
        out.append(prefix + f"dispatcher: same as {D}")
    else:
        out.append(prefix + f"dispatcher: differs from {D}; install both from one checkout "
                   f"(bash {M}/install.sh, then update the plugin)")
    return out


def cmd_check():
    """Each harness, git and the release lines. Exit 3 when a required tool is missing: git, which every command
    needs, or a harness whose binary executors.conf names (`<name>.bin`); any other harness is optional (a missing
    one is listed and the exit stays 0)."""
    conf, missing = load_conf(), [] if shutil.which("git") else ["git"]
    print(f"{'git':9s} {'found' if not missing else 'NOT FOUND (required)'}")
    for name in EXECUTORS:
        binary = resolve_bin(name, conf)
        if not binary:
            required = bool((conf.get(f"{name}.bin") or "").strip())
            print(f"{name:9s} NOT FOUND" + (f" (required: {name}.bin = {conf[f'{name}.bin'].strip()})" if required else ""))
            missing += [name] if required else []
            continue
        try:
            res = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=60,
                                 stdin=subprocess.DEVNULL, env=clean_env())
            out = [l for l in (res.stdout + res.stderr).splitlines()
                   if l.strip() and "trust settings of system certificate" not in l]
            print(f"{name:9s} exit {res.returncode}: {out[0] if out else ''}"[:160])
        except subprocess.TimeoutExpired:
            print(f"{name:9s} timeout")
    for line in release_lines():
        print(line)
    if missing:
        print(f"MISSING required tool(s): {', '.join(missing)}")
    return 3 if missing else 0


def run_options(parser):
    """A run: its target, its limits, its feedback and the gates it passes."""
    parser.add_argument("--plan", default=None, help="plan path, relative to the repo root")
    parser.add_argument("--via", choices=EXECUTORS, help="force this harness for the run")
    parser.add_argument("--model", help="explicit model ID for this run; with --route, the model that implemented the "
                        "ticket")
    parser.add_argument("--wall", help="wall-clock limit, e.g. 30m (default from executors.conf)")
    parser.add_argument("--repo", help="repository directory (default: current directory)")
    parser.add_argument("--extra", help="extra instructions, e.g. feedback for a retry (use --extra=TEXT)")
    parser.add_argument("--no-ignored", action="store_true", help="do not monitor gitignored paths")
    parser.add_argument("--no-sandbox", action="store_true",
                        help="launch the opencode executor without sandbox-exec (also CONCORD_NO_SANDBOX=1, "
                             "opencode.sandbox = no)")
    parser.add_argument("--no-baseline", action="store_true",
                        help="skip the pre-run acceptance check (red run); the Characterize: commands still run "
                             "before the change, and the report lists the skip under Overrides")
    parser.add_argument("--force", action="store_true",
                        help="run the executor even when acceptance already passes before the change; with "
                             "--verdict PASS, record the PASS anyway as PASS (forced) over any refusal: an acceptance "
                             "result missing or not the expected one, a rejected run, a post-run command that changed "
                             "the tree, or a checkout that no longer holds the graded candidate")
    parser.add_argument("--user-approved", metavar="QUOTE",
                        help="the user's words: they lift a DRIFT BLOCK (exit 10) or the PR review-round cap (exit 8) "
                             "and, with --review-pr --exclude, waive an excluded file they name; they never open "
                             "the plan-verifier gate (exit 11) and never raise a reviewer's rank; recorded in the run")
    parser.add_argument("--dry-run", action="store_true")


def plan_options(modes):
    """The plan: its check, its approval, its estimate, its phases, its drift and its report."""
    modes.add_argument("--lint", metavar="PHASE", type=phase_arg, help="read-only pre-flight review of a phase")
    modes.add_argument("--plan-verdict", metavar="FILE", help="record the plan-verifier's answer (its VERDICT: "
                        "line) for this plan text; --begin and executor runs need an APPROVE (exit 11)")
    modes.add_argument("--estimate", action="store_true", help="phase minutes from the run ledger, lanes, critical "
                        "path and ETA of the plan; stores the ETA for the drift gate")
    modes.add_argument("--phases", action="store_true", help="print each phase of the plan's current approved "
                        "revision and the state its runs leave it in: PASS, CHANGED (a later revision changed what its "
                        "PASS graded), SUPERSEDED (a governed ticket: an owner's amend came after its run), FAIL, "
                        "OPEN, NO VERDICT or NOT RUN; a CHANGED, SUPERSEDED, FAIL or NOT RUN phase needs a run, an OPEN "
                        "run --end and a verdict, a NO VERDICT run a verdict; exit 11 when the plan on disk has no "
                        "recorded APPROVE")
    modes.add_argument("--drift", action="store_true", help="print the plan's drift: time against ETA:, size "
                        "against Size:, changed files against Files: and Follow-through: (warn at 1.2x, block at 1.5x: "
                        "exit 10)")
    modes.add_argument("--drift-hook", action="store_true", help="PostToolUse hook: tick the drift clock; print "
                        "only when the drift level changes")
    modes.add_argument("--report", action="store_true", help="write the test report for the owner's acceptance test "
                        "(REPORT_<ticket>-<id>.md in the runs root) and stop the drift clock")


def record_options(parser, modes):
    """The life of a run: open, close, judge and grade it, join its fork, show, restore or mutate it."""
    modes.add_argument("--begin", metavar="PHASE", type=phase_arg, help="open a session run (Claude implementer or planner)")
    parser.add_argument("--label", help="with --begin: executor label for the report (default: plan's Executor); "
                        "with --route: the ticket of a route that has no plan; beside --plan, a label whose routes the "
                        "plan's report also lists (PLAN_<name>.md lists those of <name> itself)")
    parser.add_argument("--parent", metavar="ASSIGNMENT", help="governed ticket (`Governance: on`), with --begin or a "
                        "dispatch: the parent of the phase's assignment, recorded at its first run (default: none)")
    modes.add_argument("--end", metavar="RUN_ID", help="close a session run and write its report")
    modes.add_argument("--abort", metavar="RUN_ID", help="close an open run without a report: release a session run's "
                        "lock; a live executor run is stopped first")
    modes.add_argument("--verdict", nargs=2, metavar=("RUN_ID", "PASS|FAIL"), help="record the phase's outcome; PASS "
                        "needs each acceptance command's expected result: exit 0, or for one marked `(fails until`, a "
                        "failing test (not a timeout 124, a command that cannot run 126 or 127, or a signal other than an "
                        "abort, which a failed C or C++ assertion gives). Acceptance "
                        "commands run under /bin/sh -c without pipefail: a pipeline's exit is its last command's")
    parser.add_argument("--note", help="with --verdict: short reason; with --route: why the session took that route")
    parser.add_argument("--cause", choices=CAUSES, help="with --verdict: why a FAIL failed (only EXECUTOR counts as an attempt)")
    parser.add_argument("--tokens", metavar="N|auto",
                        help="with --verdict: Claude-session tokens for this phase; 'auto' sums the repository's newest "
                             "session transcript since the previous verdict")
    modes.add_argument("--grade", metavar="RUN_ID", help="grade the current checkout for a reported run: record it as "
                        "the candidate and re-run the run's acceptance commands on it (after a rejection or an edit)")
    modes.add_argument("--fork-graded", action="store_true", help="wt.py join: whether the fork (--repo) has no open "
                        "run and is the candidate of its newest PASS run")
    parser.add_argument("--dest", metavar="DIR", help="with --fork-graded: the checkout the fork joins; the fork's "
                        "graded change is applied to it when the result is the candidate or passes the acceptance")
    parser.add_argument("--ungraded", action="store_true", help="with --fork-graded --dest: check both checkouts for "
                        "open runs and report the fork's grade, joining nothing (wt.py join --ungraded)")
    modes.add_argument("--govern-check", action="store_true", help="wt.py join: exit 12 when the fork (--repo) "
                        "holds stale governed work (a superseded run or a held assignment), else 0; takes no lock")
    modes.add_argument("--show", metavar="RUN_ID")
    modes.add_argument("--restore", metavar="RUN_ID")
    modes.add_argument("--mutate", metavar="RUN_ID",
                        help="opt-in mutation testing of a reported run's own changed lines (Python, C/C++) in a "
                             "grading copy of its candidate; each mutant stops at the first acceptance command whose "
                             "exit code is not its expected result (126 or 127, or a red check that neither fails as "
                             "a test does nor passes: invalid; a crash by a signal: killed)")
    parser.add_argument("--max", type=int, default=10, help="with --mutate: sample at most N mutants (default 10)")
    parser.add_argument("--mutants", metavar="FILE", help="with --mutate: a JSON list of planner-written mutants "
                        "{id, file, old, new, occ?, check?, what?} to grade in a grading copy of the run's candidate")
    parser.add_argument("--build", metavar="CMD", help="with --mutate (isolated): build command; it must configure and "
                        "build from a clean copy (it runs before the acceptance); a mutant whose build fails is stillborn")


def review_options(parser, modes):
    """Reviews of a run and of a pull request."""
    modes.add_argument("--review", metavar="RUN_ID", help="read-only review of a reported run's diff by a cheap model "
                                                           "with the prompt in ~/.claude/concord/REVIEW.md")
    parser.add_argument("--packet", action="store_true",
                        help="with --review: write the review prompt for a Claude reviewer subagent, call no model")
    modes.add_argument("--review-record", metavar="RUN_ID", help="store a Claude reviewer's output on the run")
    parser.add_argument("--reviewer", help="with --review-record: reviewer name (e.g. reviewer-opus55; the "
                        "plugin's concord:reviewer-opus55 is stored without its prefix); with --findings: who found them")
    parser.add_argument("--file", help="with --review-record: file holding the reviewer's REVIEW-JSON answer")
    modes.add_argument("--review-pr", metavar="PR", help="review an open GitHub PR at its head (N, owner/repo#N or URL)")
    parser.add_argument("--delta", action="store_true",
                        help="with --review-pr: review only the fix commits since the latest reviewed head; a file they "
                             "rewrite for the most part stays out and needs a full review")
    parser.add_argument("--findings", metavar="FILE", help="with --review-pr --delta: a JSON list of findings from "
                        "another reviewer, {path, severity (BLOCKER, HIGH or MEDIUM), problem, line?, fix?, repro?}, to "
                        "enter in the PR's ledger, so the delta can resolve them and explain the fix by them")
    modes.add_argument("--pr-status", metavar="PR", help="list recorded PR reviews and whether the current head has one")
    parser.add_argument("--files", help="with --review or --review-pr: comma-separated globs to keep (default: all)")
    parser.add_argument("--exclude", help="with --review or --review-pr: comma-separated globs to drop "
                                          "(--review-pr lists them, not diffed)")
    parser.add_argument("--tier", choices=["low", "medium", "high"], default=None,
                        help="with --review-pr: review tier (default: the highest needed tier of the files in scope; a "
                             "value below a file's needed tier is refused)")


def ticket_options(parser, modes):
    """A ticket's old-test check and its route records."""
    modes.add_argument("--suite", action="store_true", help="the old-test check: run the repo notes' `Suite:` command "
                        "on the base and on the checkout with the base's test files, decide each base test (regression, "
                        "lost, pre-existing, fixed, kept) and record the result; with --plan, the REPLACE and DELETE "
                        "rows with a Source of the Test plan's newest approved revision declare changed tests (exit 1: "
                        "an undeclared regression or lost test)")
    parser.add_argument("--base", metavar="REV", help="with --suite (required): the commit the ticket started from, "
                        "HEAD before its first edit (a PR's merge base when the checkout holds the PR head)")
    modes.add_argument("--route", choices=ROUTES, help="record the route the session took for a ticket (the rows of "
                        "/concord:run's routing table), with --note REASON and --plan or --label TICKET")
    parser.add_argument("--outcome", choices=OUTCOMES, help="with --route: how the route ended")


def registry_options(parser, modes):
    """The models, the executors and the installed tools."""
    modes.add_argument("--resolve", metavar="MODEL", help="print how a model name resolves, then exit")
    modes.add_argument("--models", action="store_true", help="print the model registry")
    parser.add_argument("--verify", action="store_true", help="with --models: check IDs against the Zen catalog")
    modes.add_argument("--list", action="store_true")
    modes.add_argument("--check", action="store_true")


# The commands, by the option that names each one. --lint and --begin stand in main: their phase may be 0.
MODES = {
    "plan_verdict": cmd_plan_verdict,
    "estimate": cmd_estimate,
    "phases": cmd_phases,
    "drift": cmd_drift,
    "report": cmd_report,
    "end": cmd_end,
    "abort": cmd_abort,
    "verdict": cmd_verdict,
    "grade": cmd_grade,
    "fork_graded": cmd_fork_graded,
    "govern_check": cmd_govern_check,
    "show": cmd_show,
    "restore": lambda args: import_module("concordlib.restore").cmd_restore(args),       # these two load on demand
    "mutate": lambda args: import_module("concordlib.mutation").cmd_mutate(args),
    "review": lambda args: (cmd_review_packet if args.packet else cmd_review)(args),
    "review_record": cmd_review_record,
    "review_pr": cmd_review_pr,
    "pr_status": cmd_pr_status,
    "suite": cmd_suite,
    "route": cmd_route,
    "resolve": lambda args: cmd_resolve(args.resolve),
    "models": lambda args: cmd_models(args.verify),
    "list": lambda args: cmd_list(),
    "check": lambda args: cmd_check(),
}


def main():
    keep_git_layout()
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("words", nargs="*", help="[MODEL WORDS ...] PHASE   (with --lint: [MODEL WORDS ...])")
    modes = parser.add_mutually_exclusive_group()          # one command per call: argparse refuses two (exit 2)
    run_options(parser)
    plan_options(modes)
    for options in (record_options, review_options, ticket_options, registry_options):
        options(parser, modes)
    args = parser.parse_intermixed_args()   # allows: kimi --via dsh 2
    for name in ("reviewer", "label"):     # plugin agents are named concord:<agent>; record the bare name
        value = getattr(args, name, None)
        if isinstance(value, str) and value.lower().startswith("concord:"):
            setattr(args, name, value[len("concord:"):])
    args.plan_given = args.plan is not None
    if args.drift_hook:
        return cmd_drift_hook()
    if args.plan is None:
        args.plan = "PLAN.md"
    if args.repo and not os.path.isdir(args.repo):
        die(f"--repo takes a directory (the checkout path), not a name: {args.repo}")
    if args.lint is not None:
        return cmd_lint(args)
    if args.begin is not None:
        return cmd_begin(args)
    command = next((run for mode, run in MODES.items() if getattr(args, mode)), None)
    if command:
        return command(args)
    if not args.words or phase_key(args.words[-1]) is None:
        parser.error("usage: concord.py [MODEL WORDS ...] PHASE   (PHASE is a number such as 2, or 2.1 for a sub-phase)")
    return cmd_run(args, " ".join(args.words[:-1]).strip(), phase_key(args.words[-1]))


if __name__ == "__main__":
    sys.exit(main())
