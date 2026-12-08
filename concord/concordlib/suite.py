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
from .plan import plan_rows, row_action, row_source, verified_hash
from .records import read_json
from .tree import TreeError, capture_tree, grading_copy, head_tree, path_matches, temporary_index

SUITE_TIMEOUT_S = 3600                  # one run of the Suite command on one side
SUITE_FORMAT = "Suite: `<command>` (tests: <globs>)"
BAD = ("regression", "lost")            # the decisions that withhold the candidate unless the Test plan declares them
ORDER = ("regression", "lost", "flaky", "pre-existing", "fixed", "skipped", "kept")
LISTED = ("regression", "lost", "flaky", "fixed")      # the decisions a report lists by name; the others it counts
SUITE_V = 4                             # the record version; the PR gate counts no record of another version
SAID = {"pass": "passes", "fail": "fails", "skip": "is skipped", None: "is missing"}
PAST = {"pass": "passed", "fail": "failed", "skip": "was skipped", None: "was missing"}
AUTHOR = {"GIT_AUTHOR_NAME": "Concord", "GIT_AUTHOR_EMAIL": "concord@localhost",
          "GIT_COMMITTER_NAME": "Concord", "GIT_COMMITTER_EMAIL": "concord@localhost"}   # of a commit the check makes
ADDRESS = re.compile(r"(?<= at )0x[0-9a-fA-F]+")     # a memory address in an object's repr, different in every run
# The import probe, put first on each run's PYTHONPATH as sitecustomize.py: every Python process of the run marks that
# it ran, records each module of the tree's own code (CONCORD_SUITE_NAMES) that it imports from outside the grading
# copy, from an installed copy, an editable install or any other folder alike, but not the standard library's module of
# that name, and records each file it writes under $CONCORD_SUITE_RESULTS (an audit hook, Python 3.8 or later), so that
# a result file is tied to a process the probe watched. It needs no bytecode. It then runs the sitecustomize it
# shadows, if there is one.
PROBE = r'''import _thread, os, sys, sysconfig


def _concord_probe():
    out, copy = os.environ.get("CONCORD_SUITE_PROBE"), os.environ.get("CONCORD_SUITE_COPY")
    if not out or not copy or not os.path.isdir(out):
        return
    names = set(filter(None, os.environ.get("CONCORD_SUITE_NAMES", "").split(",")))
    copy = os.path.realpath(copy)
    results = os.environ.get("CONCORD_SUITE_RESULTS")
    top = os.path.realpath(results) + os.sep if results else None
    std = tuple(os.path.realpath(sysconfig.get_paths()[k]) + os.sep for k in ("stdlib", "platstdlib"))
    log = os.path.join(out, "imports-%d.txt" % os.getpid())
    wrote = os.path.join(out, "writes-%d.txt" % os.getpid())
    open(log, "a").close()
    busy = set()                        # the threads inside the audit hook, whose own open() must not recurse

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

    def written(event, args):           # an audit hook: it must never raise
        if event not in ("open", "os.rename") or _thread.get_ident() in busy:   # os.replace raises os.rename too
            return
        me = _thread.get_ident()
        busy.add(me)
        try:
            if event == "open":
                path, mode, flags = args
                writes = (any(c in mode for c in "wax+") if isinstance(mode, str)
                          else bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)))
            else:
                path, writes = args[1], True
            if writes and not isinstance(path, int):
                real = os.path.realpath(os.fsdecode(os.fspath(path)))
                if real.startswith(top):
                    with open(wrote, "a") as fh:
                        fh.write(real + "\n")
        except Exception:
            pass
        finally:
            busy.discard(me)

    sys.meta_path.insert(0, Watch)
    for name, module in list(sys.modules.items()):
        check(name, getattr(module, "__file__", None))
    if top and hasattr(sys, "addaudithook"):
        sys.addaudithook(written)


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
DECLARE_HINT = ("  A REPLACE or DELETE row with a Source, in the newest approved revision of the Test plan (the one "
                "approved last), declares a test by its id as shown here (in backticks), by its test file (its path in "
                "the base, or a file name that no other base file has), or by a name that no other old test has.")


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


def local(tag):
    """An XML element's tag without its namespace (`{urn:x}testcase` -> `testcase`)."""
    return tag.rpartition("}")[2] if isinstance(tag, str) else ""


def results_of(folder):
    """{test id: {result file: {result: count}}} from the JUnit XML files a run wrote into `folder`, each result pass,
    fail or skip. Elements count by their local name, so a report in an XML namespace counts like any other. A test id
    is `<classname>::<name>`, with memory addresses blanked so that the name is the same in every run. A test reported
    more than once in one file (parameters that differ only in an address, say) counts each report. A file whose
    results the check cannot account for exits 2: one that is no XML, one whose root is neither <testsuites> nor
    <testsuite>, and one that says it holds tests while none of its test cases can be read."""
    out = {}
    for path in sorted(Path(folder).rglob("*.xml")):
        where = path.relative_to(folder).as_posix()
        try:
            root = ET.parse(path).getroot()
        except (ET.ParseError, OSError) as exc:
            die(f"SUITE ERROR: {where}, written by the Suite command, is no JUnit XML ({exc})")
        kind = local(root.tag)
        if kind not in ("testsuites", "testsuite"):
            die(f"SUITE ERROR: {where}, written by the Suite command, is no JUnit XML report (its root element is "
                f"<{kind}>), so its results cannot be accounted for: write only JUnit XML into $CONCORD_SUITE_RESULTS")
        cases = [e for e in root.iter() if local(e.tag) == "testcase"]
        suites = [root] if kind == "testsuite" else [e for e in root if local(e.tag) == "testsuite"]
        if not cases and any((s.get("tests") or "0").strip() != "0" for s in suites):
            die(f"SUITE ERROR: {where}, written by the Suite command, says it holds tests, but the check reads no "
                "<testcase> element in it, so its results cannot be accounted for: write JUnit XML")
        for case in cases:
            cls, name = case.get("classname") or "", case.get("name") or ""
            if not name:
                continue
            kinds = {local(child.tag) for child in case}
            result = "fail" if kinds & {"failure", "error"} else "skip" if "skipped" in kinds else "pass"
            test = ADDRESS.sub("0x?", f"{cls}::{name}" if cls else name)
            counts = out.setdefault(test, {}).setdefault(where, {})
            counts[result] = counts.get(result, 0) + 1
    return out


def names_of(raw):
    """{(test id, result file): name}: the name --suite gives each test of a base run (results_of) for each result
    file that reported it: the test's id when the base run reported it from one file, else `<id> [<file>]`, one test
    per file (the same tests run once per backend, say)."""
    return {(test, where): test if len(files) == 1 else f"{test} [{where}]" for test, files in raw.items() for where in files}


def keyed(raw, names):
    """{name: {result: count}} of one run's results (results_of) for each test and result file of the base run
    (`names`, names_of): each result file keeps its own results, so that a backend the candidate skips or no longer
    runs shows as lost also when a backend it adds passes the same test, and a backend it adds changes nothing."""
    return {names[(test, where)]: counts for test, files in raw.items() for where, counts in files.items()
            if (test, where) in names}


def unseen_failures(raw, names):
    """The tests that a candidate run (results_of) fails in a result file from which the base run (`names`, names_of)
    did not report them, as `<id>`, or `<id> [<file>]` when the base run reported the test from another file. The
    failure of a module or class that holds base tests (one that no longer imports) is not such a test: its tests are
    lost."""
    seen = {test for test, _where in names}
    within = {test.replace("::", ".") for test in seen}
    return sorted({f"{test} [{where}]" if test in seen else test
                   for test, files in raw.items() for where, counts in files.items()
                   if counts.get("fail") and (test, where) not in names
                   and not any(b.startswith(test.replace("::", ".") + ".") for b in within)})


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


def settle(first, second):
    """{test: decision} from the decisions of the first and the second run of both sides (decide): a regression or a
    lost test in either run stands unless the other run kept the test, which makes it flaky; when both runs withhold
    it, the worse decision stands. So a failure first seen on the second run counts as well, and a second run that
    skips a test or does not report it clears nothing."""
    out = {}
    for test, d1 in first.items():
        both = (d1, second.get(test))
        bad = [d for d in both if d in BAD]
        out[test] = (d1 if not bad else min(bad, key=ORDER.index) if len(bad) == 2 else
                     "flaky" if "kept" in both else bad[0])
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


def test_modules(paths, globs):
    """Every dotted tail of the module path of each Python test file of the tree (its files `paths`, the test globs):
    tests.test_calc and test_calc for tests/test_calc.py, so that a test id shows its file also when the run's root is a
    folder of the tree."""
    out = set()
    for path in paths:
        if path.endswith(".py") and path_matches(path, globs):
            parts = path[:-3].split("/")
            out.update(".".join(parts[k:]) for k in range(len(parts)))
    return out


def python_reports(raw, modules):
    """The result files of a run (results_of) that report a test of a Python test file (`modules`, test_modules): one
    whose id begins with the file's module path."""
    files = set()
    for test, reports in raw.items():
        parts = test_parts(test)
        if any(".".join(parts[:k]) in modules for k in range(1, len(parts) + 1)):
            files.update(reports)
    return files


def probe_findings(out):
    """(whether a Python process of the run ran the import probe, the `module from file` imports from outside the
    grading copy that it recorded, the real paths of the files under $CONCORD_SUITE_RESULTS that such a process wrote)
    from the probe's folder `out`."""
    logs = list(Path(out).glob("imports-*.txt"))
    found = sorted({" from ".join(line.split("\t", 1)) for log in logs
                    for line in log.read_text(errors="replace").splitlines() if "\t" in line})
    written = {line for log in Path(out).glob("writes-*.txt") for line in log.read_text(errors="replace").splitlines()}
    return bool(logs), found, written


def make_commit(repo, tree, parent):
    """A commit of `tree` on top of `parent`, on no branch, made the same way each time (Concord as its author and
    committer, at the parent's commit time, unsigned), so that the same files on the same parent give the same commit."""
    when = git(repo, "show", "-s", "--format=%ct %cz", parent).strip()
    res = run_git(["commit-tree", "--no-gpg-sign", "-p", parent, "-m", "concord: the files the old-test check ran", tree],
                  repo, env={**os.environ, **AUTHOR, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})
    if res.returncode != 0:
        die(f"SUITE ERROR: cannot make a commit of the files the check runs: {res.stderr.strip()}")
    return res.stdout.strip()


def run_suite(repo, tree, commit, command, side, scratch, names, modules):
    """The results (results_of) of one run of the Suite command in a grading copy whose files are `tree`, detached at
    `commit` with its index, so that a test that reads Git metadata (git show HEAD:VERSION) sees the side's own commit.
    Every run of one check makes its copy at the same path (`scratch` names it), so a test named after the folder it
    runs in keeps its name; each run has a Python bytecode cache of its own (PYTHONPYCACHEPREFIX), since a cache keyed by
    that path would hand one side the bytecode compiled from the other side's files, and the import probe (PROBE) first
    on its PYTHONPATH, watching the top-level modules `names` (the tree's own code). Exit 2 for a run past
    the timeout; a run that imported the tree's code from outside its grading copy; a run with a result file of Python
    tests (`modules`, test_modules) that no process which ran the probe wrote, since the process that ran those tests may
    have imported the code from anywhere; a base run in which no test passes; and a base run whose exit status does not
    match its results. The check reads 0 as every test passed and 1 as a test failed: any other status is a crash or an
    interrupted run, and 0 with a failing test or 1 with none hides one, so the base's results, which decide what the
    candidate must keep, may be partial. A candidate run's exit status proves nothing about the old tests: one it does
    not report is lost."""
    out, cache, probe, seen = (tempfile.mkdtemp(prefix=f"{kind}-", dir=scratch)
                               for kind in ("results", "pycache", "probe", "imports"))
    (Path(probe) / "sitecustomize.py").write_text(PROBE)
    try:
        with grading_copy(repo, tree, scratch, commit=commit) as work:
            env = " ".join(f"{k}={shlex.quote(str(v))}" for k, v in (
                ("CONCORD_SUITE_RESULTS", out), ("PYTHONPYCACHEPREFIX", cache), ("CONCORD_SUITE_PROBE", seen),
                ("CONCORD_SUITE_COPY", work), ("CONCORD_SUITE_NAMES", ",".join(sorted(names)))))
            rc, output = run_check(f'export {env} PYTHONPATH={shlex.quote(probe)}"${{PYTHONPATH:+:$PYTHONPATH}}"; '
                                   f"unset PYTHONDONTWRITEBYTECODE; {command}", work, SUITE_TIMEOUT_S)
    except TreeError as exc:
        die(f"SUITE ERROR: cannot make the grading copy: {exc}")
    if rc == 124:
        die(f"SUITE ERROR: the Suite command ran past {SUITE_TIMEOUT_S} s on the {side}")
    ran, leaked, written = probe_findings(seen)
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
    python = python_reports(raw, modules)
    if python and not ran:
        die(f"SUITE ERROR: the {side} run reported test results, but no Python process of it ran the check's import "
            "probe, so the check cannot see whether it imported the tree's code from its grading copy: let the Suite "
            "command keep the PYTHONPATH it is given (PYTHONPATH=src:$PYTHONPATH, not PYTHONPATH=src) and run Python "
            "on this machine, without -I, -E or -S and not through a runner that clears the environment (tox, a "
            f"container). Its last output:\n{tail}")
    unwatched = sorted(w for w in python if os.path.realpath(Path(out) / w) not in written)
    if unwatched:
        die(f"SUITE ERROR: the {side} run's result file {', '.join(unwatched[:3])} came from a process that did not run "
            "the check's import probe (a worker started with python -I, -E or -S, a runner that clears the environment, "
            "or Python older than 3.8), so the check cannot see whether the tests it reports imported the tree's code "
            "from the grading copy: let every Python process of the Suite command keep the PYTHONPATH it is given. Its "
            f"last output:\n{tail}")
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


def anchor(got, parts):
    """The parts of a test (`parts`) when the name parts `got` match at their end, else None."""
    n = len(got)
    return parts if n <= len(parts) and parts[len(parts) - n:] == got else None


def test_file(parts, files):
    """(file, the parts after it) for a test of `parts` (test_parts): the base file that its id's module path names,
    the longest run of its leading parts, its own name left out, whose `<parts joined by />.py` is a file of the base
    (`files`, the paths of the base tree). So tests.test_api.test_admin::test_x is in tests/test_api/test_admin.py, not
    in tests/test_api.py. None when no run is one (a runner that names tests from a folder other than the repository's
    root, or a language other than Python)."""
    for n in range(len(parts) - 1, 0, -1):
        path = "/".join(parts[:n]) + ".py"
        if path in files:
            return path, parts[n:]
    return None


def names_file(name, path, files):
    """Whether the file name `name` that a Test plan cell gives names the base file `path`: a name with a `/` must be
    that path, and a bare file name must be its file name, which no other file of the base (`files`) has."""
    if "/" in name:
        return name == path
    return path.rpartition("/")[2] == name and sum(f.rpartition("/")[2] == name for f in files) == 1


def names_test(cell, test, tests, files):
    """Whether a Test plan cell names `test`, one of the base's tests (`tests`): by its id as --suite prints it, in
    backticks; by its test file, which names every test whose id's module path is that one file of the base (test_file;
    `files`: the paths of the base tree), given by its path (`tests/test_calc.py`) or by a file name that no other base
    file has (`test_calc.py`), and with `::` the tests of that file under a class or name (`test_calc.py::TestAdd`); or
    by a name that ends with the test's name (`test_add`, `TestAdd.test_add`). A name without parameters covers every
    parameter of its test; an id in backticks with parameters names only that test. A file name that fits no base file,
    or several, names no test, and no file name names a test whose id maps to no base file; a name that matches two
    tests (two files, or two tests of one name) names neither, and a folder names no test."""
    cell = ADDRESS.sub("0x?", cell)
    if test in (span.strip() for span in re.findall(r"`([^`]+)`", cell)):
        return True
    loose = re.sub(r"`[^`]*\[[^`]*`", " ", cell)          # an id with parameters names only its own test
    parts = test_parts(test)
    path, rest = test_file(parts, files) or (None, ())
    for tok in re.findall(r"[A-Za-z_][\w./:]*", re.sub(r"\[[^\]]*\]|\([^)]*\)", "", loose)):
        tok = tok.rstrip(".:/")
        file = re.fullmatch(r"(.+\.py)(::.*)?", tok)       # a test file, with a class or name after `::` or not
        if file:
            under = test_parts(file.group(2) or "")
            if path and rest[:len(under)] == under and names_file(file.group(1), path, files):
                return True
        elif ".py" not in tok:                             # a token with `.py` in another place names no test
            got = test_parts(tok)
            if got and anchor(got, parts) is not None \
                    and len({anchor(got, test_parts(t)) for t in tests} - {None}) == 1:
                return True
    return False


def declaration(rows, test, tests, files):
    """(row, source) of the approved Test plan row that declares a change to `test`: a REPLACE or DELETE row whose
    Existing tests cell names it among the base's `tests` (`files`: the paths of the base tree). A row with a Source
    wins; source '' when only rows without one name it, and row None when none does."""
    named = [r for r in rows if row_action(r) in ("REPLACE", "DELETE")
             and names_test(r.get("existing tests", ""), test, tests, files)]
    sourced = [r for r in named if row_source(r)]
    row = (sourced or named or [None])[0]
    return row, row_source(row) if row else ""


def item(test, decision, base, cand, rows, tests, files):
    """The record of one listed test: its decision, its result on the candidate (`base` and `cand` are its {result:
    count} on each side, kept as `reports` when either side reported it more than once) and, for a regression or a lost
    test, the Test plan row that declares it (declaration), the row included: the PR gate and the test report look for
    it in the ticket's newest approved Test plan."""
    it = {"test": test, "decision": decision, "candidate": shown(cand), "declared": None, "unsourced": None}
    if max(sum(base.values()), sum(cand.values())) > 1:
        it["reports"] = {"base": base, "candidate": cand}
    if decision in BAD:
        row, source = declaration(rows, test, tests, files)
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


def pair_text(base, cand):
    """How a test did on each side of one run ({result: count} each): `passed on the base, fails on the candidate`, or
    `passed 1 of 2 reports on the base, 0 of 2 on the candidate` when a side reported it more than once."""
    if max(sum(base.values()), sum(cand.values())) > 1:
        return (f"passed {base.get('pass', 0)} of {sum(base.values())} reports on the base, "
                f"{cand.get('pass', 0)} of {sum(cand.values())} on the candidate")
    return f"{PAST[shown(base)]} on the base, {SAID[shown(cand)]} on the candidate"


def record_lines(rec):
    """The headline and one line per listed test of an old-test record, as --suite prints them."""
    counts = rec.get("counts") or {}
    lines = [f"OLD TESTS: {rec['verdict']} (base {rec['base'][:8]}, {rec.get('total', 0)} old tests: "
             + ", ".join(f"{k} {counts[k]}" for k in ORDER if counts.get(k)) + ")"]
    for i in rec.get("items") or []:
        r = i.get("reports") or {"base": {"fail" if i["decision"] == "fixed" else "pass": 1},
                                 "candidate": {i["candidate"]: 1} if i.get("candidate") else {}}
        was = pair_text(r["base"], r["candidate"])
        again = i.get("again")
        if i["decision"] == "fixed":
            text = was
        elif i["decision"] == "flaky" and again:
            text = f"{was}; a second run of both sides: {pair_text(again['base'], again['candidate'])}"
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


def suite_record(root, commit, base):
    """The old-test record of the candidate commit `commit` against the base commit `base`, or None."""
    return read_json(Path(root) / "suite" / f"{commit}-{base}.json")


def newest_approved(root, tid):
    """(revision, Test plan rows) of the ticket's newest approved revision, the one approved last (also when its text
    was approved before) and the one every checkout reads alike, whatever the plan file holds; the revision is
    ticket_approved's {"n", "hash", "path"}. (None, []) when the ticket has none."""
    approved, rev = ticket_approved(root, tid, "")
    return rev, plan_rows(approved) if rev else []


def unheld(rev):
    """Why a declaration of a ticket's record no longer counts when `rev`, the ticket's newest approved revision (None:
    it has none), lacks the row that made it."""
    return (f"the newest approved revision {rev['n']} no longer holds the row" if rev else
            "the ticket has no approved revision")


def record_now(rec, rows, why):
    """The old-test record `rec` as the current approvals read it, the one rule of the PR gate and the test report: a
    declaration counts only while `rows`, the Test plan rows of the newest approved revision (the one approved last),
    hold the row that made it. Every other declaration is voided, naming the revision that made it and `why` its row no
    longer counts, and the verdict is recomputed."""
    void = f"revision {rec.get('revision')} of {rec.get('plan')} declared it, but {why}"
    items = [dict(i, declared=None, voided=void) if i.get("declared") and i["declared"].get("row") not in rows else i
             for i in rec.get("items") or []]
    now = dict(rec, items=items)
    return dict(now, verdict=verdict_of(now))


def gate_lines(root, rec, head, mb, suite, tickets):
    """(why the PR gate withholds REVIEWED, or "", the OLD TESTS lines it prints) for the old-test record of a PR head
    at its merge base `mb`; rec None: no check ran on that head and base. Only a record of this version of the check
    (SUITE_V) made under the repo notes' current Suite line (`suite`: command, globs) counts. A declaration counts only
    while the newest approved revision of the Test plan of a ticket whose runs produced the pull request (`tickets`)
    holds the row that made it (record_now), whichever checkout ran the check: a check in a new checkout of the head,
    whose ticket has no run, counts by that row; any other declared test counts as undeclared."""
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
    newest = {tid: newest_approved(root, tid) for tid in tickets}
    rows = [row for _rev, held in newest.values() for row in held]
    if rec.get("ticket") in newest:
        why = unheld(newest[rec["ticket"]][0])
    else:
        why = ("that plan belongs to a ticket with no run in this pull request, and no ticket with a run in it holds "
               "the row in the newest approved revision of its Test plan")
    now = record_now(rec, rows, why)
    lines = record_lines(now)
    bad = undeclared(now)
    if not bad:
        return "", lines
    if any(i.get("voided") for i in bad):
        lines.append(f"  To declare a test again: {run}")
    names = ", ".join(i["test"] for i in bad[:3]) + (f" and {len(bad) - 3} more" if len(bad) > 3 else "")
    return f"undeclared: {names}", lines


def report_section(root, tid):
    """The test report's `## Old tests` section: the ticket's newest old-test record as its newest approved revision
    reads it now (record_now), so a declaration that a later approval withdrew shows as undeclared."""
    recs = [r for r in (read_json(p) for p in sorted((Path(root) / "suite").glob("*.json"))) if r and r.get("ticket") == tid]
    lines = ["", "## Old tests", ""]
    if not recs:
        return lines + ["none recorded (`concord.py --suite --base <start> --plan <plan>` runs the old-test check)"]
    rev, rows = newest_approved(root, tid)
    head, *items = record_lines(record_now(max(recs, key=lambda r: r.get("at") or ""), rows, unheld(rev)))
    return lines + [head, ""] + [f"- {i.strip()}" for i in items]


def cmd_suite(args):
    """--suite: the old-test check of the checkout against --base, the commit the ticket started from, recorded under
    <runs root>/suite/<candidate commit>-<base commit>.json. The candidate commit is HEAD when the checkout holds HEAD's
    files, else a commit of the checkout's files on top of HEAD that is on no branch, so that only a check of a
    committed head counts for its pull request. The base runs at the base commit, the candidate at a commit of the files
    it runs. When a run finds a suspect (a regression or a lost test), both sides run again and settle decides each test
    from both runs. A test the candidate fails that the base run did not report exits 2: the base run may have stopped
    before it. Exit 0 for CLEAN or DECLARED, 1 for UNDECLARED, 2 when the check cannot run."""
    repo = repo_root(args.repo or os.getcwd())
    suite = repo_suite(repo)
    if suite is None:
        die(f"no Suite: line in the repo notes ({NOTES_DIR / (repo_name(repo) + '.md')}): add one in the form "
            f"{SUITE_FORMAT}, a command that writes JUnit XML into $CONCORD_SUITE_RESULTS")
    command, globs = suite
    if not args.base:
        die("--suite needs --base <commit>: the commit the ticket started from (HEAD before its first edit; in a "
            "ticket's worktree, `git merge-base HEAD <default branch>`). The check compares the checkout with it, so "
            "work committed since keeps its comparison")
    res = run_git(["rev-parse", "--verify", "--quiet", f"{args.base}^{{commit}}"], repo)
    if res.returncode != 0:
        die(f"--base {args.base} names no commit")
    base = res.stdout.strip()
    rows, plan_rel, tid, rev = [], None, None, None
    if args.plan_given:
        _plan, plan_rel, text = read_plan(repo, args.plan)
        tid = ticket_id(repo, plan_rel)[0]
        rev, rows = newest_approved(runs_root(repo), tid)
        if rev is None:
            print(f"note: {plan_rel} has no approved revision in this checkout, so its Test plan declares nothing")
        elif verified_hash(text) != rev["hash"]:
            print(f"note: the check reads revision {rev['n']} of {plan_rel}, the newest approved one; the plan on disk "
                  "differs from it, and its changes declare nothing until they are approved")
    try:
        candidate = capture_tree(repo)
    except TreeError as exc:
        die(f"SUITE ERROR: cannot read the checkout's tree: {exc}")
    head = git(repo, "rev-parse", "HEAD").strip()
    commit = head if head_tree(repo, head) == candidate else make_commit(repo, candidate, head)
    base_tree = git(repo, "rev-parse", f"{base}^{{tree}}").strip()
    checked = checked_tree(repo, candidate, base_tree, globs)
    at = commit if git(repo, "rev-parse", f"{commit}^{{tree}}").strip() == checked else make_commit(repo, checked, commit)
    paths = {t: [p for p in git(repo, "ls-tree", "-r", "--name-only", "-z", t).split("\0") if p]
             for t in (base_tree, checked)}
    # The base's code on the base; on the candidate also each module it removed, which an installed copy could supply
    names = {"base": tree_modules(paths[base_tree], globs)}
    names["candidate"] = names["base"] | tree_modules(paths[checked], globs)
    modules = test_modules(paths[base_tree], globs)
    with tempfile.TemporaryDirectory(prefix="concord-suite-") as scratch:
        def run(side, base_names=None):
            """One run of `side`; a candidate run, checked against the base run of the same round (`base_names`)."""
            raw = run_suite(repo, *((base_tree, base) if side == "base" else (checked, at)), command, side,
                            Path(scratch), names[side], modules)
            unseen = unseen_failures(raw, base_names) if side == "candidate" else []
            if unseen:
                more = f" and {len(unseen) - 3} more" if len(unseen) > 3 else ""
                die(f"SUITE ERROR: the candidate fails tests that the base run did not report ({', '.join(unseen[:3])}"
                    f"{more}): either the base run stopped before them (a step of the Suite command that crashed while "
                    "a later one exited 0 or 1) or the candidate's code adds them (parameters taken from the code), and "
                    "the check cannot tell which")
            return raw

        raw_base = run("base")                                     # first: it may stop the check
        ids = names_of(raw_base)
        base_results, cand = keyed(raw_base, ids), keyed(run("candidate", ids), ids)
        decisions, again = decide(base_results, cand), None
        if any(d in BAD for d in decisions.values()):              # a suspect: both sides run again
            raw_base = run("base")
            again = keyed(raw_base, ids), keyed(run("candidate", names_of(raw_base)), ids)
            decisions = settle(decisions, decide(*again))
    counts = {k: sum(1 for d in decisions.values() if d == k) for k in ORDER}
    tests = list(decisions)
    base_files = set(paths[base_tree])
    items = []
    for t, d in sorted(decisions.items()):
        if d in LISTED:
            items.append(item(t, d, base_results[t], cand.get(t, {}), rows, tests, base_files))
            if d == "flaky":
                items[-1]["again"] = {"base": again[0].get(t, {}), "candidate": again[1].get(t, {})}
    rec = {"v": SUITE_V, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "base": base,
           "commit": commit, "candidate": candidate, "checked": checked, "command": command, "tests": globs,
           "plan": plan_rel, "ticket": tid, "revision": rev and rev["n"], "total": len(decisions), "counts": counts,
           "items": items}
    rec["verdict"] = verdict_of(rec)
    path = runs_root(repo) / "suite" / f"{commit}-{base}.json"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_atomic(path, json.dumps(rec, indent=1) + "\n")
    for line in record_lines(rec):
        print(line)
    if rec["verdict"] == "UNDECLARED":
        print(DECLARE_HINT)
    if commit != head:
        print("note: the checkout holds changes that are not committed, so this record stands for no commit of a pull "
              "request; check again once the change is committed")
    print(f"record: {path}")
    return 1 if rec["verdict"] == "UNDECLARED" else 0
