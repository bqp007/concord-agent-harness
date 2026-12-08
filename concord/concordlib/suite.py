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
SUITE_V = 2                             # the record version; the PR gate counts no record of another version
SAID = {"pass": "passes", "fail": "fails", "skip": "is skipped", None: "is missing"}
ADDRESS = re.compile(r"0x[0-9a-fA-F]{6,}")            # a memory address in a test's name, different in every run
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
    """{test id: {result: count}} from the JUnit XML files a run wrote into `folder`, each result pass, fail or skip. A
    test id is `<classname>::<name>`, with memory addresses blanked so that the name is the same in every run. A test
    reported more than once in one file (parameters that differ only in an address, say) counts each report; a test
    the run reports from more than one file (the same tests run once per backend, say) is one test per file:
    `<id> [<file>]`."""
    reports = []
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
            reports.append((ADDRESS.sub("0x?", f"{cls}::{name}" if cls else name), where, result))
    files = {}
    for test, where, _result in reports:
        files.setdefault(test, set()).add(where)
    out = {}
    for test, where, result in reports:
        counts = out.setdefault(f"{test} [{where}]" if len(files[test]) > 1 else test, {})
        counts[result] = counts.get(result, 0) + 1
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


def checkout_imports(repo, tree, cache):
    """The files of `tree` that a run imported from the checkout rather than from its grading copy, read from the
    bytecode Python wrote into the run's own cache (`cache`, PYTHONPYCACHEPREFIX), which mirrors the path of each
    source file it compiled. An editable install or a PYTHONPATH that points at the checkout does this, and then both
    sides run the checkout's code."""
    top = Path(repo).resolve()
    files = set(git(repo, "ls-tree", "-r", "--name-only", "-z", tree).split("\0"))
    found = set()
    for pyc in Path(cache).rglob("*.pyc"):
        source = (Path("/") / pyc.relative_to(cache)).with_name(pyc.name.split(".", 1)[0] + ".py").resolve()
        if source.is_relative_to(top) and source.relative_to(top).as_posix() in files:
            found.add(source.relative_to(top).as_posix())
    return sorted(found)


def run_suite(repo, tree, command, side, scratch):
    """The results of one run of the Suite command in a grading copy whose files are `tree`. Every run of one check
    makes its copy at the same path (`scratch` names it), so a test named after the folder it runs in keeps its name;
    each run has a Python bytecode cache of its own (PYTHONPYCACHEPREFIX), since a cache keyed by that path would hand
    one side the bytecode compiled from the other side's files. Exit 2 for a run past the timeout, a run that imported
    files of the tree from the checkout (checkout_imports), a base run in which no test passes, and a base run that
    exits non-zero with no failing test (a crash, an interrupted run or a failed step: the base's results, which
    decide what the candidate must keep, may be partial). A candidate run's exit status proves nothing about the old
    tests: one it does not report is lost."""
    out = tempfile.mkdtemp(prefix="results-", dir=scratch)
    cache = tempfile.mkdtemp(prefix="pycache-", dir=scratch)
    env = (f"export CONCORD_SUITE_RESULTS={shlex.quote(out)} PYTHONPYCACHEPREFIX={shlex.quote(cache)}; "
           "unset PYTHONDONTWRITEBYTECODE")
    try:
        with grading_copy(repo, tree, scratch) as work:
            rc, output = run_check(f"{env}; {command}", work, SUITE_TIMEOUT_S)
    except TreeError as exc:
        die(f"SUITE ERROR: cannot make the grading copy: {exc}")
    if rc == 124:
        die(f"SUITE ERROR: the Suite command ran past {SUITE_TIMEOUT_S} s on the {side}")
    leaked = checkout_imports(repo, tree, cache)
    if leaked:
        more = " and more" if len(leaked) > 3 else ""
        die(f"SUITE ERROR: the {side} run imported files of the checkout instead of its grading copy's "
            f"({', '.join(leaked[:3])}{more}), so both sides would run the checkout's code: make the Suite command "
            "import the code under test from its working folder (pytest's `pythonpath` setting, or PYTHONPATH=src), "
            "not through an editable install or a PYTHONPATH that points at the checkout")
    results = results_of(out)
    tail = "\n".join(output.strip().splitlines()[-5:])
    if side == "base" and not any(r.get("pass") for r in results.values()):
        die(f"SUITE ERROR: no test passed on the base (exit {rc}, {len(results)} reported), so the check has nothing to "
            "compare: the Suite command runs every test file and writes JUnit XML into $CONCORD_SUITE_RESULTS (pytest "
            f"stops at a collection error unless --continue-on-collection-errors is given). Its last output:\n{tail}")
    if side == "base" and rc != 0 and not any(r.get("fail") for r in results.values()):
        die(f"SUITE ERROR: the Suite command exited {rc} on the base but reported no failing test, so its results may "
            "be partial (a crash, an interrupted run, or a step that failed without a test result, such as a coverage "
            f"threshold) and cannot say what the candidate must keep. Its last output:\n{tail}")
    if not results:
        print(f"note: the candidate run reported no test (exit {rc}); its last output:\n{tail}")
    return results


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
    name that ends with the test's name (`test_add`, `TestAdd.test_add`). Parameters and argument lists are ignored, so
    a name covers every parameter of its test. A name that matches tests in two places (two files, or two tests of one
    name) names none of them, and a folder names no test."""
    cell = ADDRESS.sub("0x?", cell)
    if test in (span.strip() for span in re.findall(r"`([^`]+)`", cell)):
        return True
    parts = test_parts(test)
    for tok in re.findall(r"[A-Za-z_][\w./:]*", re.sub(r"\[[^\]]*\]|\([^)]*\)", "", cell)):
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
    """The Test plan rows of the ticket's newest approved revision, the one every checkout reads alike; [] when the
    ticket has none."""
    approved, rev = ticket_approved(root, tid, "")
    return plan_rows(approved) if rev else []


def gate_lines(root, rec, head, mb, suite, tickets):
    """(why the PR gate withholds REVIEWED, or "", the OLD TESTS lines it prints) for the old-test record of a PR head
    at its merge base `mb`; rec None: no check ran on that head and base. Only a record of this version of the check
    (SUITE_V) made under the repo notes' current Suite line (`suite`: command, globs) counts. A declaration counts only
    when the record's ticket is one whose runs produced the pull request (`tickets`) and the newest approved revision of
    that ticket's Test plan still holds the row that made it; any other declared test counts as undeclared."""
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
    ours = rec.get("ticket") in tickets
    rows = newest_rows(root, rec["ticket"]) if ours and rec.get("ticket") else []
    void = ("the newest approved revision of its ticket's Test plan no longer holds the row that declared it" if ours
            else "the plan that declared it belongs to a ticket with no run in this pull request")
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
    <runs root>/suite/<candidate tree>-<base commit>.json. A suspect (a regression or a lost test) counts only when a
    second run of both sides repeats it, or when the second base run does not report it. Exit 0 for CLEAN or DECLARED,
    1 for UNDECLARED, 2 when the check cannot run."""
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
            return run_suite(repo, tree, command, side, Path(scratch))

        base_results = results(base_tree, "base")          # first: a Suite command that reports nothing stops here
        cand = results(checked, "candidate")
        decisions = decide(base_results, cand)
        suspects = [t for t, d in decisions.items() if d in BAD]
        if suspects:
            again = decide(results(base_tree, "base"), results(checked, "candidate"))
            for t in suspects:
                if t in again and again[t] not in BAD:     # a test the second base run does not report stays a suspect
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
