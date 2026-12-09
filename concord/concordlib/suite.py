"""The old-test check (--suite): the base revision's tests run on the base code and on the candidate code (the
checkout's files with the base's test files put back), and the check reports each old test that passed on the base and
fails, is skipped or is missing on the candidate. The command and the test files come from the repo notes' `Suite:`
line. It reports and blocks nothing: whether the ticket requires a change to an old test is the reviewer's call.

The candidate side runs first. The base side's results are kept per base commit and Suite line in the folder of the run
records, which the worktrees share: a later check of the same base runs the base again only when the kept results list
a broken test or lack a test that fails on the candidate, so every test it lists failed or went missing against a fresh
base run.

It trusts the runner's report: a Suite command that imports the code under test from an installed or editable copy,
not from its working folder, tests the same code on both sides. Both sides run with the checkout's Git metadata, and a
flaky test can show as broken. Kept base results outlive a change to the environment (installed packages, the
interpreter), and a test that failed by chance in the kept base run stays unlisted for that base: remove
<git common dir>/concord/suite/ after either. The check makes no model call."""
import hashlib
import json
import os
import re
import shlex
import tempfile
from pathlib import Path

from .base import NOTES_DIR, die, git, owner_rules, repo_name, repo_root, run_git, runs_root
from .checks import run_check
from .tree import TreeError, capture_tree, grading_copy, path_matches, temporary_index

SUITE_TIMEOUT_S = 3600                  # one run of the Suite command on one side
SUITE_FORMAT = "Suite: `<command>` (tests: <globs>)"
ORDER = ("regression", "lost", "pre-existing", "fixed", "skipped", "kept")
ADDRESS = re.compile(r"(?<= at )0x[0-9a-fA-F]+")     # a memory address in an object's repr, different in every run


def repo_suite(repo):
    """(command, test globs) from the `Suite: `<command>` (tests: <globs>)` line of the repo notes' owner rules, or
    None when they have no Suite line. A Suite line in another form exits 2."""
    notes = owner_rules(repo)
    if not re.search(r"^\s*(?:[-*]\s+)?Suite:", notes, re.M):
        return None
    m = re.search(r"^\s*(?:[-*]\s+)?Suite:\s*`([^`\n]+)`\s*\(tests:\s*([^)\n]+)\)", notes, re.M)
    globs = [g.strip().strip("`") for g in m.group(2).split(",") if g.strip()] if m else []
    if not m or not globs:
        die(f"the Suite: line of the repo notes is not in the form {SUITE_FORMAT}")
    return m.group(1).strip(), globs


def results_of(folder, copy):
    """{(result file, test id): {result: count}} from the JUnit XML files a run wrote into `folder`, each result pass,
    fail or skip. A test id is `<classname>::<name>`, with memory addresses and the path of the copy the run worked in
    (`copy`) blanked, so that it is the same in every run and every check; a test reported more than once in one file
    counts each report. A file that is no XML exits 2."""
    import xml.etree.ElementTree as ET       # here, not at the top: only --suite reads XML, and the import costs every start
    out = {}
    for path in sorted(Path(folder).rglob("*.xml")):
        where = path.relative_to(folder).as_posix()
        try:
            cases = list(ET.parse(path).getroot().iter("testcase"))
        except (ET.ParseError, OSError) as exc:
            die(f"SUITE ERROR: {where}, written by the Suite command, is no XML ({exc})")
        for case in cases:
            cls, name = case.get("classname") or "", case.get("name") or ""
            kinds = {child.tag for child in case}
            result = "fail" if kinds & {"failure", "error"} else "skip" if "skipped" in kinds else "pass"
            test = ADDRESS.sub("0x?", f"{cls}::{name}" if cls else name).replace(copy, "<copy>")
            counts = out.setdefault((where, test), {})
            counts[result] = counts.get(result, 0) + 1
    return out


def decide(base, cand):
    """{test: decision} for each test of the base run, from how often it passed and failed on each side ({result:
    count}). A test that passed on the base is a regression when the candidate fails it more often than the base did,
    else lost when the candidate passes it fewer times (skipped or missing), else kept. A test that never passed on the
    base gives no evidence: fixed when the candidate passes it, pre-existing when it failed on the base, skipped when it
    was only skipped."""
    out = {}
    for test, b in base.items():
        c = cand.get(test, {})
        if b.get("pass"):
            out[test] = ("regression" if c.get("fail", 0) > b.get("fail", 0) else
                         "lost" if c.get("pass", 0) < b["pass"] else "kept")
        elif b.get("fail"):
            out[test] = "fixed" if c.get("pass") else "pre-existing"
        else:
            out[test] = "skipped"
    return out


def change(counts):
    """What the candidate did to an old test that passed on the base, from its results there ({result: count})."""
    return ("fails" if counts.get("fail") else "is skipped" if counts.get("skip") else
            "passes fewer times" if counts else "is missing")


def checked_tree(repo, tree, base_tree, globs):
    """`tree` with every path the test globs match taken from `base_tree`: the candidate's code with the base's tests.
    A test file the candidate changed or deleted is put back; one it added is left out. Globs that match no file of
    the base exit 2, since the candidate's own tests would run in place of the base's."""
    try:
        with temporary_index(repo) as run:
            run("read-tree", tree)
            ours = [p for p in run("ls-files", "-z").split("\0") if p and path_matches(p, globs)]
            if ours:
                run("update-index", "--force-remove", "-z", "--stdin", stdin="\0".join(ours) + "\0")
            theirs = [e for e in run("ls-tree", "-r", "-z", base_tree).split("\0")
                      if e and path_matches(e.split("\t", 1)[1], globs)]
            if not theirs:
                die(f"SUITE ERROR: the test globs of the Suite: line ({', '.join(globs)}) match no file of the base, "
                    "so the candidate's own tests would run: name the base's test files, such as tests/**")
            run("update-index", "-z", "--index-info", stdin="\0".join(theirs) + "\0")
            return run("write-tree").strip()
    except TreeError as exc:
        die(f"SUITE ERROR: cannot put the base's tests into the candidate: {exc}")


def run_suite(repo, tree, command, side, scratch):
    """The results (results_of) of one run of the Suite command in a grading copy whose files are `tree`. Both runs of
    one check make their copy at the same path (`scratch` names it), and each run has a Python bytecode cache of its
    own, since a cache keyed by that path would hand one side the other side's bytecode. Exit 2 for a run past the
    timeout and for a base run in which no test passed."""
    out, cache = (tempfile.mkdtemp(prefix=f"{kind}-", dir=scratch) for kind in ("results", "pycache"))
    try:
        with grading_copy(repo, tree, scratch) as work:
            rc, output = run_check(f"export CONCORD_SUITE_RESULTS={shlex.quote(out)} "
                                   f"PYTHONPYCACHEPREFIX={shlex.quote(cache)}; {command}", work, SUITE_TIMEOUT_S)
    except TreeError as exc:
        die(f"SUITE ERROR: cannot make the grading copy: {exc}")
    if rc == 124:
        die(f"SUITE ERROR: the Suite command ran past {SUITE_TIMEOUT_S} s on the {side}")
    results = results_of(out, str(work))
    if side == "base" and not any(counts.get("pass") for counts in results.values()):
        tail = "\n".join(output.strip().splitlines()[-5:])
        die(f"SUITE ERROR: no test passed on the base (exit {rc}, {len(results)} reported), so the check has nothing "
            "to compare: the Suite command runs every test file and writes JUnit XML into $CONCORD_SUITE_RESULTS "
            "(pytest stops at a collection error unless --continue-on-collection-errors is given). Its last "
            f"output:\n{tail}")
    return results


def base_results_file(repo, base, command, globs):
    """The file that keeps the base side's results for this base commit and Suite line (cmd_suite)."""
    key = hashlib.sha256("\0".join([base, command, *globs]).encode()).hexdigest()[:16]
    return runs_root(repo) / "suite" / f"{key}.json"


def read_results(path):
    """The results that keep_results wrote into `path`, or {} when there are none."""
    return {(where, test): counts for where, test, counts in json.loads(path.read_text())} if path.is_file() else {}


def keep_results(path, results):
    path.parent.mkdir(exist_ok=True)
    part = path.with_name(f"{path.name}.{os.getpid()}")
    part.write_text(json.dumps([[where, test, counts] for (where, test), counts in results.items()]))
    os.replace(part, path)          # a check beside this one reads the old file or the new one, never a part


def cmd_suite(args):
    """--suite: report each old test that the checkout broke or lost against --base, the commit the ticket started
    from. The base's results are kept and reused by a later check of the same base unless they hold a test that the
    candidate broke or lost, or lack one that fails on the candidate. Exit 0 when there is none, 1 when there is one,
    2 when the check cannot run."""
    repo = repo_root(args.repo or os.getcwd())
    suite = repo_suite(repo)
    if suite is None:
        die(f"no Suite: line in the repo notes ({NOTES_DIR / (repo_name(repo) + '.md')}): add one in the form "
            f"{SUITE_FORMAT}, a command that writes JUnit XML into $CONCORD_SUITE_RESULTS")
    command, globs = suite
    if not args.base:
        die("--suite needs --base <commit>: the commit the ticket started from (HEAD before its first edit), so that "
            "work committed since is still compared with it")
    res = run_git(["rev-parse", "--verify", "--quiet", f"{args.base}^{{commit}}"], repo)
    if res.returncode != 0:
        die(f"--base {args.base} names no commit")
    base = res.stdout.strip()
    base_tree = git(repo, "rev-parse", f"{base}^{{tree}}").strip()
    try:
        candidate = capture_tree(repo)
    except TreeError as exc:
        die(f"SUITE ERROR: cannot read the checkout's tree: {exc}")
    checked = checked_tree(repo, candidate, base_tree, globs)
    kept = base_results_file(repo, base, command, globs)
    with tempfile.TemporaryDirectory(prefix="concord-suite-") as scratch:
        on_cand = run_suite(repo, checked, command, "candidate", Path(scratch))
        on_base = read_results(kept)
        decisions = decide(on_base, on_cand)
        unseen = any(counts.get("fail") and key not in on_base for key, counts in on_cand.items())
        reused = bool(on_base) and not unseen and not any(d in ("regression", "lost") for d in decisions.values())
        if not reused:
            on_base = run_suite(repo, base_tree, command, "base", Path(scratch))
            keep_results(kept, on_base)
            decisions = decide(on_base, on_cand)
    count = {k: sum(1 for d in decisions.values() if d == k) for k in ORDER}
    broken = count["regression"] + count["lost"]
    several = len({where for where, _test in on_base}) > 1     # name the result file only when the base wrote several
    source = ", its results kept from an earlier check" if reused else ""
    print(f"OLD TESTS: {broken or 'none'} of the {broken + count['kept']} old tests that passed on the base broke or "
          f"went missing on the candidate (base {base[:8]}{source})")
    for kind in ("regression", "lost"):
        for key in sorted(k for k, d in decisions.items() if d == kind):
            where, test = key
            print(f"  {kind.upper()} {f'{test} [{where}]' if several else test}: passed on the base, "
                  f"{change(on_cand.get(key, {}))} on the candidate")
    print("  " + ", ".join(f"{count[k]} {k}" for k in ORDER))
    if broken:
        print("  Each one needs the ticket text that requires it, or a fix. A flaky test can show here: run the check "
              "again before acting on one.")
    return 1 if broken else 0
