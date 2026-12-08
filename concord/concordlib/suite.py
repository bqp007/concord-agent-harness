"""The old-test check (--suite). The base revision's tests run on the base code and on the candidate code, in the same
environment, and each test is decided by its two results (decide). The command and the test files come from the repo
notes' `Suite:` line. A failing old test counts as declared only when the ticket's approved Test plan names it in a
REPLACE or DELETE row with a Source: the evidence comes from outside the candidate, and its author cannot change it.
The check makes no model call."""
import json
import os
import re
import shlex
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from .base import NOTES_DIR, die, git, read_plan, repo_name, repo_root, run_git, runs_root, ticket_id, write_atomic
from .checks import run_check
from .gates import ticket_approved
from .plan import plan_rows, row_action, row_source
from .records import read_json
from .tree import TreeError, capture_tree, grading_copy, path_matches, temporary_index

SUITE_TIMEOUT_S = 3600                  # one run of the Suite command on one side
SUITE_FORMAT = "Suite: `<command>` (tests: <globs>)"
BAD = ("regression", "lost")            # the decisions that withhold the candidate unless the Test plan declares them
ORDER = ("regression", "lost", "flaky", "pre-existing", "fixed", "skipped", "kept")
LISTED = ("regression", "lost", "flaky", "fixed")      # the decisions a report lists by name; the others it counts
SUITE_V = 3                             # the record version; the PR gate counts no record of another version
SAID = {"pass": "passes", "fail": "fails", "skip": "is skipped", None: "is missing"}
ADDRESS = re.compile(r"(?<= at )0x[0-9a-fA-F]+")     # a memory address in an object's repr, different in every run
# The import probe, put first on each run's PYTHONPATH as sitecustomize.py: every Python process of the run marks that
# it ran, and records each module of the tree's own code (CONCORD_SUITE_NAMES) that it imports from outside the grading
# copy, from an installed copy, an editable install or any other folder alike, but not the standard library's module of
# that name. It needs no bytecode. It then runs the sitecustomize it shadows, if there is one.
PROBE = r'''import os, sys, sysconfig


def _concord_probe():
    out, copy = os.environ.get("CONCORD_SUITE_PROBE"), os.environ.get("CONCORD_SUITE_COPY")
    if not out or not copy or not os.path.isdir(out):
        return
    names = set(filter(None, os.environ.get("CONCORD_SUITE_NAMES", "").split(",")))
    copy = os.path.realpath(copy)
    std = tuple(os.path.realpath(sysconfig.get_paths()[k]) + os.sep for k in ("stdlib", "platstdlib"))
    log = os.path.join(out, "imports-%d.txt" % os.getpid())
    open(log, "a").close()

    def check(name, origin):
        if name.partition(".")[0] in names and origin and os.path.isabs(origin):
            real = os.path.realpath(origin)
            if real.startswith(std) and "-packages" + os.sep not in real:
                return
            if real != copy and not real.startswith(copy + os.sep):
                with open(log, "a") as fh:
                    fh.write("%s\t%s\n" % (name, real))

    class Watch:
        @staticmethod
        def find_spec(name, path=None, target=None):
            if name.partition(".")[0] not in names:
                return None
            for finder in list(sys.meta_path):
                find = None if finder is Watch else getattr(finder, "find_spec", None)
                spec = find(name, path, target) if find else None
                if spec is not None:
                    check(name, spec.origin)
                    return spec
            return None

    sys.meta_path.insert(0, Watch)
    for name, module in list(sys.modules.items()):
        check(name, getattr(module, "__file__", None))


def _concord_chain():
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or os.curdir) != here]
    me = sys.modules.pop("sitecustomize", None)
    try:
        import sitecustomize  # noqa: F401 - the sitecustomize this one shadows
    except ImportError as exc:
        if exc.name != "sitecustomize":
            raise
        sys.modules["sitecustomize"] = me


_concord_probe()
_concord_chain()
'''
DECLARE_HINT = ("  A REPLACE or DELETE row of the approved Test plan, with a Source, declares a test by its id as shown "
                "here (in backticks), by its test file, or by a name that no other old test has.")


def repo_suite(repo):
    """(command, test globs) from the repo notes' `Suite: `<command>` (tests: <globs>)` line, or None when the notes
    have no Suite line. A Suite line in another form exits 2. The whole notes file counts, not only the part that
    executors read."""
    path = NOTES_DIR / f"{repo_name(repo)}.md"
    notes = path.read_text(errors="replace") if path.is_file() else ""
    if not re.search(r"^\s*(?:[-*]\s+)?Suite:", notes, re.M):
        return None
    m = re.search(r"^\s*(?:[-*]\s+)?Suite:\s*`([^`\n]+)`\s*\(tests:\s*([^)\n]+)\)", notes, re.M)
    globs = [g.strip().strip("`") for g in m.group(2).split(",") if g.strip()] if m else []
    if not m or not globs:
        die(f"the Suite: line of the repo notes is not in the form {SUITE_FORMAT}")
    return m.group(1).strip(), globs


def results_of(folder):
    """{test id: {result file: {result: count}}} from the JUnit XML files a run wrote into `folder`, each result pass,
    fail or skip. A test id is `<classname>::<name>`, with memory addresses blanked so that the name is the same in
    every run. A test reported more than once in one file (parameters that differ only in an address, say) counts each
    report."""
    out = {}
    for path in sorted(Path(folder).rglob("*.xml")):
        try:
            root = ET.parse(path).getroot()
        except (ET.ParseError, OSError) as exc:
            die(f"SUITE ERROR: {path.name}, written by the Suite command, is no JUnit XML ({exc})")
        where = path.relative_to(folder).as_posix()
        for case in root.iter("testcase"):
            cls, name = case.get("classname") or "", case.get("name") or ""
            if not name:
                continue
            kinds = {child.tag for child in case}
            result = "fail" if kinds & {"failure", "error"} else "skip" if "skipped" in kinds else "pass"
            test = ADDRESS.sub("0x?", f"{cls}::{name}" if cls else name)
            counts = out.setdefault(test, {}).setdefault(where, {})
            counts[result] = counts.get(result, 0) + 1
    return out


def keyed(raw, split):
    """{test: {result: count}} of one run's results_of: a test the base run reported from more than one result file
    (`split`: the same tests run once per backend, say) is one test per file, `<id> [<file>]`, in every run, so that
    results swapping between files show; any other test counts its reports from every file together, so that a backend
    the candidate adds does not make the test look lost."""
    out = {}
    for test, files in raw.items():
        for where, counts in files.items():
            mine = out.setdefault(f"{test} [{where}]" if test in split else test, {})
            for result, n in counts.items():
                mine[result] = mine.get(result, 0) + n
    return out


def decide(base, cand):
    """{test: decision} for each test of the base run, from how often it passed and failed on each side ({result:
    count}). A test that passed on the base is a regression when the candidate fails it more often than the base did,
    else lost coverage when the candidate passes it fewer times (skipped or missing), else kept. A test that never
    passed on the base gives no evidence: fixed when the candidate passes it, a pre-existing failure when it failed on
    the base, skipped when it was only skipped."""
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


def shown(counts):
    """The one result a line names for a test's reports on one side ({result: count}): a failure before a skip before a
    pass; None when the side did not report the test."""
    return next((r for r in ("fail", "skip", "pass") if counts.get(r)), None)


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


def tree_modules(paths, globs):
    """The top-level names under which Python imports the tree's own code (its files `paths`, the test files the globs
    match left out): a module at the top level or under src/, a package under src/, and a package at the top level that
    has an __init__.py."""
    present = set(paths)
    names = set()
    for path in paths:
        if not path.endswith(".py") or path_matches(path, globs):
            continue
        parts = path.split("/")
        if parts[0] == "src" and len(parts) > 1:
            parts = parts[1:]
        elif len(parts) > 1 and f"{parts[0]}/__init__.py" not in present:
            continue
        name = parts[0][:-3] if len(parts) == 1 else parts[0]
        if name.isidentifier():
            names.add(name)
    return names


def probe_findings(out):
    """(whether a Python process of the run ran the import probe, the `module from file` imports from outside the
    grading copy that it recorded) from the probe's folder `out`."""
    logs = list(Path(out).glob("imports-*.txt"))
    found = sorted({" from ".join(line.split("\t", 1)) for log in logs
                    for line in log.read_text(errors="replace").splitlines() if "\t" in line})
    return bool(logs), found


def run_suite(repo, tree, command, side, scratch, globs):
    """The results (results_of) of one run of the Suite command in a grading copy whose files are `tree`. Every run of
    one check makes its copy at the same path (`scratch` names it), so a test named after the folder it runs in keeps
    its name; each run has a Python bytecode cache of its own (PYTHONPYCACHEPREFIX), since a cache keyed by that path
    would hand one side the bytecode compiled from the other side's files, and the import probe (PROBE) first on its
    PYTHONPATH. Exit 2 for a run past the timeout; a run that imported the tree's code from outside its grading copy, or
    that reported the results of Python test files while no process of it ran the probe; a base run in which no test
    passes; and a base run whose exit status does not match its results. The check reads 0 as every test passed and 1
    as a test failed: any other status is a crash or an interrupted run, and 0 with a failing test or 1 with none hides
    one, so the base's results, which decide what the candidate must keep, may be partial. A candidate run's exit status
    proves nothing about the old tests: one it does not report is lost."""
    paths = [p for p in git(repo, "ls-tree", "-r", "--name-only", "-z", tree).split("\0") if p]
    out, cache, probe, seen = (tempfile.mkdtemp(prefix=f"{kind}-", dir=scratch)
                               for kind in ("results", "pycache", "probe", "imports"))
    (Path(probe) / "sitecustomize.py").write_text(PROBE)
    names = ",".join(sorted(tree_modules(paths, globs)))
    try:
        with grading_copy(repo, tree, scratch) as work:
            env = " ".join(f"{k}={shlex.quote(str(v))}" for k, v in (
                ("CONCORD_SUITE_RESULTS", out), ("PYTHONPYCACHEPREFIX", cache), ("CONCORD_SUITE_PROBE", seen),
                ("CONCORD_SUITE_COPY", work), ("CONCORD_SUITE_NAMES", names)))
            rc, output = run_check(f'export {env} PYTHONPATH={shlex.quote(probe)}"${{PYTHONPATH:+:$PYTHONPATH}}"; '
                                   f"unset PYTHONDONTWRITEBYTECODE; {command}", work, SUITE_TIMEOUT_S)
    except TreeError as exc:
        die(f"SUITE ERROR: cannot make the grading copy: {exc}")
    if rc == 124:
        die(f"SUITE ERROR: the Suite command ran past {SUITE_TIMEOUT_S} s on the {side}")
    ran, leaked = probe_findings(seen)
    if leaked:
        more = f" and {len(leaked) - 3} more" if len(leaked) > 3 else ""
        die(f"SUITE ERROR: the {side} run imported the tree's code from outside its grading copy "
            f"({'; '.join(leaked[:3])}{more}), so it did not test the {side}'s code: make the Suite command import the "
            "code under test from its working folder (PYTHONPATH=src:$PYTHONPATH, or pytest's `pythonpath` setting once "
            "the base has it), not from an installed copy, an editable install or a PYTHONPATH that points elsewhere")
    raw = results_of(out)
    reports = [counts for files in raw.values() for counts in files.values()]
    passed, failed = (any(counts.get(r) for counts in reports) for r in ("pass", "fail"))
    tail = "\n".join(output.strip().splitlines()[-5:])
    if raw and not ran and any(p.endswith(".py") and path_matches(p, globs) for p in paths):
        die(f"SUITE ERROR: the {side} run reported test results, but no Python process of it ran the check's import "
            "probe, so the check cannot see whether it imported the tree's code from its grading copy: let the Suite "
            "command keep the PYTHONPATH it is given (PYTHONPATH=src:$PYTHONPATH, not PYTHONPATH=src) and run Python "
            "on this machine, without -I, -E or -S and not through a runner that clears the environment (tox, a "
            f"container). Its last output:\n{tail}")
    if side == "base" and not passed:
        die(f"SUITE ERROR: no test passed on the base (exit {rc}, {len(raw)} reported), so the check has nothing to "
            "compare: the Suite command runs every test file and writes JUnit XML into $CONCORD_SUITE_RESULTS (pytest "
            f"stops at a collection error unless --continue-on-collection-errors is given). Its last output:\n{tail}")
    if side == "base" and rc not in (0, 1):
        die(f"SUITE ERROR: the Suite command exited {rc} on the base. The check reads 0 as every test passed and 1 as "
            "a test failed (pytest's convention), and any other status as a run that did not finish (a crash or an "
            "interruption), whose results cannot say what the candidate must keep: wrap a runner whose statuses differ "
            f"so that it exits 0 or 1. Its last output:\n{tail}")
    if side == "base" and rc == 1 and not failed:
        die(f"SUITE ERROR: the Suite command exited 1 on the base but reported no failing test, so its results may be "
            "partial (a step that failed without a test result, such as a coverage threshold) and cannot say what the "
            f"candidate must keep. Its last output:\n{tail}")
    if side == "base" and rc == 0 and failed:
        die("SUITE ERROR: the Suite command exited 0 on the base although a test failed, so its exit status cannot show "
            "a run that stopped early: let the runner's exit status through (no `|| true`, and no later step that "
            f"resets it). Its last output:\n{tail}")
    if not raw:
        print(f"note: the candidate run reported no test (exit {rc}); its last output:\n{tail}")
    return raw


def test_parts(name):
    """The parts of a test id, or of a name that a Test plan cell gives, for matching: its module path, class and test
    name, without a file's `.py`, its parameters in brackets or an argument list."""
    name = re.sub(r"[\[(].*", "", name).replace("::", ".").replace("/", ".")
    return tuple(p for p in name.split(".") if p and p != "py")


def anchor(got, parts, in_file):
    """Where the name parts `got` match a test's `parts`: the parts up to the end of the match, or None. A test file's
    name (`in_file`) matches anywhere in them; any other name matches at their end."""
    n = len(got)
    if in_file:
        ends = [i + n for i in range(len(parts) - n + 1) if parts[i:i + n] == got]
    else:
        ends = [len(parts)] if n <= len(parts) and parts[len(parts) - n:] == got else []
    return parts[:ends[0]] if ends else None


def names_test(cell, test, tests):
    """Whether a Test plan cell names `test`, one of the base's tests (`tests`): by its id as --suite prints it, in
    backticks; by its test file (`tests/test_calc.py`, `test_calc.py::TestAdd`), which names every test in it; or by a
    name that ends with the test's name (`test_add`, `TestAdd.test_add`). A name without parameters covers every
    parameter of its test; an id in backticks with parameters names only that test. A name that matches tests in two
    places (two files, or two tests of one name) names none of them, and a folder names no test."""
    cell = ADDRESS.sub("0x?", cell)
    if test in (span.strip() for span in re.findall(r"`([^`]+)`", cell)):
        return True
    loose = re.sub(r"`[^`]*\[[^`]*`", " ", cell)          # an id with parameters names only its own test
    parts = test_parts(test)
    for tok in re.findall(r"[A-Za-z_][\w./:]*", re.sub(r"\[[^\]]*\]|\([^)]*\)", "", loose)):
        got, in_file = test_parts(tok.rstrip(".:/")), ".py" in tok
        if got and anchor(got, parts, in_file) is not None \
                and len({anchor(got, test_parts(t), in_file) for t in tests} - {None}) == 1:
            return True
    return False


def declaration(rows, test, tests):
    """(row, source) of the approved Test plan row that declares a change to `test`: a REPLACE or DELETE row whose
    Existing tests cell names it among the base's `tests`. A row with a Source wins; source '' when only rows without
    one name it, and row None when none does."""
    named = [r for r in rows if row_action(r) in ("REPLACE", "DELETE")
             and names_test(r.get("existing tests", ""), test, tests)]
    sourced = [r for r in named if row_source(r)]
    row = (sourced or named or [None])[0]
    return row, row_source(row) if row else ""


def item(test, decision, base, cand, rows, tests):
    """The record of one listed test: its decision, its result on the candidate (`base` and `cand` are its {result:
    count} on each side, kept as `reports` when either side reported it more than once) and, for a regression or a lost
    test, the Test plan row that declares it, the row included: the PR gate looks for it in the ticket's approved Test
    plan."""
    it = {"test": test, "decision": decision, "candidate": shown(cand), "declared": None, "unsourced": None}
    if max(sum(base.values()), sum(cand.values())) > 1:
        it["reports"] = {"base": base, "candidate": cand}
    if decision in BAD:
        row, source = declaration(rows, test, tests)
        if source:
            it["declared"] = {"action": row_action(row), "source": source, "row": row}
        elif row:
            it["unsourced"] = {"action": row_action(row), "behavior": row.get("behavior", "")}
    return it


def undeclared(rec):
    """The listed tests of an old-test record that withhold the candidate."""
    return [i for i in rec.get("items") or [] if i["decision"] in BAD and not i.get("declared")]


def verdict_of(rec):
    """UNDECLARED when a listed test withholds the candidate, DECLARED when a listed test is declared, else CLEAN."""
    return ("UNDECLARED" if undeclared(rec) else
            "DECLARED" if any(i.get("declared") for i in rec.get("items") or []) else "CLEAN")


def record_lines(rec):
    """The headline and one line per listed test of an old-test record, as --suite prints them."""
    counts = rec.get("counts") or {}
    lines = [f"OLD TESTS: {rec['verdict']} (base {rec['base'][:8]}, {rec.get('total', 0)} old tests: "
             + ", ".join(f"{k} {counts[k]}" for k in ORDER if counts.get(k)) + ")"]
    for i in rec.get("items") or []:
        r = i.get("reports")
        if r:
            was = (f"passed {r['base'].get('pass', 0)} of {sum(r['base'].values())} reports on the base, "
                   f"{r['candidate'].get('pass', 0)} of {sum(r['candidate'].values())} on the candidate")
        elif i["decision"] == "fixed":
            was = "failed on the base, passes on the candidate"
        else:
            was = f"passed on the base, {SAID.get(i.get('candidate'), 'is missing')} on the candidate"
        if i["decision"] == "fixed":
            text = was
        elif i["decision"] == "flaky":
            text = f"{was}; a second run of both sides did not repeat it"
        elif i.get("declared"):
            d = i["declared"]
            text = f"{was}; declared by the Test plan ({d['action']}, Source: {d['source']})"
        elif i.get("unsourced"):
            u = i["unsourced"]
            text = (f"{was}; not declared: the Test plan row \"{u['behavior']}\" ({u['action']}) names it without "
                    "a Source")
        elif i.get("voided"):
            text = f"{was}; not declared: {i['voided']}"
        else:
            text = f"{was}; not declared"
        lines.append(f"  {i['decision'].upper()} {i['test']}: {text}")
    return lines


def suite_record(root, tree, base):
    """The old-test record of the candidate `tree` against the base commit `base`, or None."""
    return read_json(Path(root) / "suite" / f"{tree}-{base}.json")


def newest_rows(root, tid):
    """The Test plan rows of the ticket's newest approved revision, the one approved last (also when its text was
    approved before) and the one every checkout reads alike; [] when the ticket has none."""
    approved, rev = ticket_approved(root, tid, "")
    return plan_rows(approved) if rev else []


def gate_lines(root, rec, head, mb, suite, tickets):
    """(why the PR gate withholds REVIEWED, or "", the OLD TESTS lines it prints) for the old-test record of a PR head
    at its merge base `mb`; rec None: no check ran on that head and base. Only a record of this version of the check
    (SUITE_V) made under the repo notes' current Suite line (`suite`: command, globs) counts. A declaration counts only
    while the newest approved revision of the Test plan of a ticket whose runs produced the pull request (`tickets`)
    holds the row that made it, whichever checkout ran the check: a check in a new checkout of the head, whose ticket
    has no run, counts by that row; any other declared test counts as undeclared."""
    run = (f"in the ticket's checkout, with {head[:8]} checked out and no other change, run `concord.py --suite --base "
           f"{mb[:12]}`, with --plan when its approved Test plan declares changed tests")
    at = f"for head {head[:8]} at merge base {mb[:8]}"
    if rec is None:
        return "not run on this head", [f"OLD TESTS: NOT RUN {at}: {run}"]
    if rec.get("v") != SUITE_V:
        return "run by an earlier version of the check", [f"OLD TESTS: STALE {at}: the record was made by an earlier "
                                                          f"version of the check; {run}"]
    if (rec.get("command"), rec.get("tests")) != (suite[0], list(suite[1])):
        return "run under another Suite line", [f"OLD TESTS: STALE {at}: the check ran under another Suite line than "
                                                f"the repo notes' current one; {run}"]
    rows = [row for tid in tickets for row in newest_rows(root, tid)]
    void = ("the newest approved revision of its ticket's Test plan no longer holds the row that declared it"
            if rec.get("ticket") in tickets else "the plan that declared it belongs to a ticket with no run in this pull "
            "request, and no ticket with a run in it holds that row in the newest approved revision of its Test plan")
    items = [dict(i, declared=None, voided=void) if i.get("declared") and i["declared"].get("row") not in rows else i
             for i in rec.get("items") or []]
    now = dict(rec, items=items)
    lines = record_lines(dict(now, verdict=verdict_of(now)))
    bad = undeclared(now)
    if not bad:
        return "", lines
    if any(i.get("voided") for i in bad):
        lines.append(f"  To declare a test again: {run}")
    names = ", ".join(i["test"] for i in bad[:3]) + (f" and {len(bad) - 3} more" if len(bad) > 3 else "")
    return f"undeclared: {names}", lines


def report_section(root, tid):
    """The test report's `## Old tests` section: the ticket's newest old-test record."""
    recs = [r for r in (read_json(p) for p in sorted((Path(root) / "suite").glob("*.json"))) if r and r.get("ticket") == tid]
    lines = ["", "## Old tests", ""]
    if not recs:
        return lines + ["none recorded (`concord.py --suite --plan <plan>` runs the old-test check)"]
    head, *items = record_lines(max(recs, key=lambda r: r.get("at") or ""))
    return lines + [head, ""] + [f"- {i.strip()}" for i in items]


def cmd_suite(args):
    """--suite: the old-test check of the checkout against --base (default HEAD), recorded under
    <runs root>/suite/<candidate tree>-<base commit>.json. A suspect (a regression or a lost test) is cleared only by a
    second run of both sides that keeps it (flaky). A test the candidate fails that the base run did not report exits
    2: the base run may have stopped before it (the failure of a module or class that holds base tests, which no
    longer imports, say, is not such a test: its tests are lost). Exit 0 for CLEAN or DECLARED, 1 for UNDECLARED, 2 when the check
    cannot run."""
    repo = repo_root(args.repo or os.getcwd())
    suite = repo_suite(repo)
    if suite is None:
        die(f"no Suite: line in the repo notes ({NOTES_DIR / (repo_name(repo) + '.md')}): add one in the form "
            f"{SUITE_FORMAT}, a command that writes JUnit XML into $CONCORD_SUITE_RESULTS")
    command, globs = suite
    res = run_git(["rev-parse", "--verify", "--quiet", f"{args.base or 'HEAD'}^{{commit}}"], repo)
    if res.returncode != 0:
        die(f"--base {args.base or 'HEAD'} names no commit")
    base = res.stdout.strip()
    rows, plan_rel, tid, rev = [], None, None, None
    if args.plan_given:
        _plan, plan_rel, text = read_plan(repo, args.plan)
        tid = ticket_id(repo, plan_rel)[0]
        approved, rev = ticket_approved(runs_root(repo), tid, text)
        if rev is None:
            print(f"note: {plan_rel} has no approved revision in this checkout, so its Test plan declares nothing")
        else:
            rows = plan_rows(approved)
    try:
        candidate = capture_tree(repo)
    except TreeError as exc:
        die(f"SUITE ERROR: cannot read the checkout's tree: {exc}")
    base_tree = git(repo, "rev-parse", f"{base}^{{tree}}").strip()
    checked = checked_tree(repo, candidate, base_tree, globs)
    with tempfile.TemporaryDirectory(prefix="concord-suite-") as scratch:
        def results(tree, side):
            return keyed(run_suite(repo, tree, command, side, Path(scratch), globs), split)

        raw_base = run_suite(repo, base_tree, command, "base", Path(scratch), globs)   # first: it may stop the check
        split = {t for t, files in raw_base.items() if len(files) > 1}
        base_results, cand = keyed(raw_base, split), results(checked, "candidate")
        within = {t.replace("::", ".") for t in base_results}
        unseen = sorted(t for t, counts in cand.items() if t not in base_results and counts.get("fail")  # not a module
                        and not any(b.startswith(t.replace("::", ".") + ".") for b in within))      # of base tests
        if unseen:
            more = f" and {len(unseen) - 3} more" if len(unseen) > 3 else ""
            die(f"SUITE ERROR: the candidate fails tests that the base run did not report ({', '.join(unseen[:3])}"
                f"{more}): either the base run stopped before them (a step of the Suite command that crashed while a "
                "later one exited 0 or 1) or the candidate's code adds them (parameters taken from the code), and the "
                "check cannot tell which")
        decisions = decide(base_results, cand)
        suspects = [t for t, d in decisions.items() if d in BAD]
        if suspects:
            again = decide(results(base_tree, "base"), results(checked, "candidate"))
            for t in suspects:
                if again.get(t) == "kept":                 # only a second run that keeps a suspect clears it
                    decisions[t] = "flaky"
    counts = {k: sum(1 for d in decisions.values() if d == k) for k in ORDER}
    tests = list(decisions)
    items = [item(t, d, base_results[t], cand.get(t, {}), rows, tests)
             for t, d in sorted(decisions.items()) if d in LISTED]
    rec = {"v": SUITE_V, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "base": base,
           "candidate": candidate, "checked": checked, "command": command, "tests": globs, "plan": plan_rel,
           "ticket": tid, "revision": rev and rev["n"], "total": len(decisions), "counts": counts, "items": items}
    rec["verdict"] = verdict_of(rec)
    path = runs_root(repo) / "suite" / f"{candidate}-{base}.json"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_atomic(path, json.dumps(rec, indent=1) + "\n")
    for line in record_lines(rec):
        print(line)
    if rec["verdict"] == "UNDECLARED":
        print(DECLARE_HINT)
    print(f"record: {path}")
    return 1 if rec["verdict"] == "UNDECLARED" else 0
