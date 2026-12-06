#!/usr/bin/env python3
"""Choose the checks a change can break. Print one command per line.

Usage, from the repository root:
  python3 scripts/ci_scope.py [--event NAME] [PATH ...]

Changed paths come from the arguments, else one path per line from stdin. With `--event pull_request`
the paths come from `git diff --name-only HEAD^1 HEAD`: GitHub checks out a merge commit whose first
parent is the base. Any other event is a push to main, which prints the full run.

The map below is the one source of what a path runs (CONTRIBUTING.md step 5 points here). A path is compared, never printed or run. The
output holds the Concord suites in table order, then `bash tests/package_test.sh`, then
`bash tests/demo_test.sh`, each command once.
"""
import argparse
import os
import subprocess
import sys

RUN_ALL = "bash concord/tests/run_all.sh"
PACKAGE = "bash tests/package_test.sh"
DEMO = "bash tests/demo_test.sh"
FULL = (RUN_ALL, PACKAGE, DEMO)

# Module -> suites that hold its promises (the former CONTRIBUTING.md module table). report runs
# delegate for `--estimate`, verdicts runs worktree for `wt.py join`, and the refusals for a held or
# superseded assignment in verdicts, report and wt.py are govern_steer's. The tier lint lives in
# executors (plan_dispatch), the signature gate in checks and verdicts (guards section T).
MODULE_SUITES = {
    "executors": ("delegate", "sandbox", "plan_dispatch", "keyproxy"),
    "keyproxy": ("keyproxy", "delegate", "sandbox"),
    "checks": ("testquality", "papers", "run_lifecycle", "guards"),
    "interfaces": ("guards", "run_lifecycle"),
    "verdicts": ("papers", "grading_state", "run_lifecycle", "worktree", "govern_steer", "guards"),
    "restore": ("restore", "cpptools"),
    "mutation": ("testquality", "cpptools"),
    "review": ("protocol", "reviewfocus", "review_coverage", "simplify"),
    "schema": ("protocol", "reviewfocus", "review_coverage", "simplify"),
    "tiers": ("protocol", "reviewfocus", "review_coverage", "simplify"),
    "prgate": ("prgate", "pr_review", "delta"),
    "prreview": ("prgate", "pr_review", "delta"),
    "diffs": ("prgate", "pr_review", "delta"),
    "report": ("handoff", "review_coverage", "delegate", "govern_steer"),
    "decisions": ("govern_steer",),
}
VIEW_SUITES = ("govern_view", "govern_flow", "govern_live", "govern_steer")

# A change to one of these feeds most suites: base, records, store, tree, the run state and the verdict rules.
SHARED_MODULES = {"base", "records", "store", "tree", "plan", "gates", "runs", "rules"}

# run_all.sh splits these suites into parts (run_all.sh:18-27), so a change to one of their files runs all.
SPLIT_SUITES = {"cpptools", "prgate", "papers", "govern_live", "govern_steer", "worktree", "delta", "guards"}


def suite_command(name):
    if name == "layer1":
        return "python3 concord/tests/layer1_test.py"
    return "bash concord/tests/%s_test.sh" % name


def is_docs(path):
    if path.startswith(("docs/", "site/", "assets/")):
        return True
    return "/" not in path and path.startswith(("README", "CITATION", "SECURITY", "CONTRIBUTING"))


def route(path):
    """Return (suites, package, demo) for a path, or None for the full run."""
    if path.startswith("examples/") or path == "scripts/demo.sh":
        return ((), True, True)
    if is_docs(path):
        return ((), True, False)
    if path.startswith("adapters/") or path == "install.sh":
        return ((), True, False)
    if path.startswith("concord/concordlib/view/") or path == "concord/govern.py":
        return (VIEW_SUITES, True, True)
    if path == "concord/wt.py":
        return (("worktree", "govern_steer"), True, True)
    prefix = "concord/concordlib/"
    if path.startswith(prefix) and path.endswith(".py") and path.count("/") == 2:
        module = path[len(prefix):-len(".py")]
        if module in SHARED_MODULES:
            return None
        return (MODULE_SUITES[module], True, True) if module in MODULE_SUITES else None
    prefix = "concord/tests/"
    if path.startswith(prefix) and path.count("/") == 2 and path.endswith("_test.sh"):
        name = path[len(prefix):-len("_test.sh")]
        # a deleted suite file has nothing to run: the full run covers what it held
        return None if name in SPLIT_SUITES or not os.path.exists(path) else ((name,), False, False)
    return None


def changed_paths(args):
    if args:
        return args
    return [line.strip() for line in sys.stdin if line.strip()]


def scoped(paths):
    if not paths:
        return FULL
    suites = []
    package = False
    demo = False
    for path in paths:
        step = route(path)
        if step is None:
            return FULL
        names, wants_package, wants_demo = step
        for name in names:
            if name not in suites:
                suites.append(name)
        package = package or wants_package
        demo = demo or wants_demo
    lines = [suite_command(name) for name in suites]
    if package:
        lines.append(PACKAGE)
    if demo:
        lines.append(DEMO)
    return tuple(lines)


def main(argv):
    parser = argparse.ArgumentParser(description="Choose the checks a change can break.")
    parser.add_argument("--event", help="the GitHub event name")
    parser.add_argument("paths", nargs="*", help="changed paths; stdin when absent")
    args = parser.parse_args(argv)
    if args.event is not None and args.event != "pull_request":
        lines = FULL
    elif args.event == "pull_request":
        diff = subprocess.run(
            ["git", "diff", "--name-only", "--no-renames", "HEAD^1", "HEAD"],
            check=True, capture_output=True, text=True,
        )
        lines = scoped(diff.stdout.splitlines())
    else:
        lines = scoped(changed_paths(args.paths))
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
