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
RANK = {"skip": 0, "pass": 1, "fail": 2}               # a test reported twice keeps its worst result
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
    """{test id: pass | fail | skip} from the JUnit XML files a run wrote into `folder`. A test id is
    `<classname>::<name>`, with memory addresses blanked so that the name is the same in every run."""
    out = {}
    for path in sorted(Path(folder).rglob("*.xml")):
        try:
            root = ET.parse(path).getroot()
        except (ET.ParseError, OSError) as exc:
            die(f"SUITE ERROR: {path.name}, written by the Suite command, is no JUnit XML ({exc})")
        for case in root.iter("testcase"):
            cls, name = case.get("classname") or "", case.get("name") or ""
            if not name:
                continue
            test = ADDRESS.sub("0x?", f"{cls}::{name}" if cls else name)
            kinds = {child.tag for child in case}
            result = "fail" if kinds & {"failure", "error"} else "skip" if "skipped" in kinds else "pass"
            if RANK[result] >= RANK.get(out.get(test), -1):
                out[test] = result
    return out


def decide(base, cand):
    """{test: decision} for each test of the base run. Base pass: kept when the candidate passes, a regression when it
    fails, lost coverage when it is skipped or missing. Base fail: fixed when the candidate passes, else a pre-existing
    failure, which gives no evidence. A test skipped on the base gives none either (skipped)."""
    out = {}
    for test, b in base.items():
        c = cand.get(test)
        if b == "skip":
            out[test] = "skipped"
        elif b == "pass":
            out[test] = "kept" if c == "pass" else "regression" if c == "fail" else "lost"
        else:
            out[test] = "fixed" if c == "pass" else "pre-existing"
    return out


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
    """The results of one run of the Suite command in a grading copy whose files are `tree`. Every run of one check
    makes its copy at the same path (`scratch` names it), so a test named after the folder it runs in keeps its name.
    A run past the timeout, and a base run in which no test passes, exit 2; a candidate run that reports no test loses
    every test."""
    out = tempfile.mkdtemp(prefix="results-", dir=scratch)
    try:
        with grading_copy(repo, tree, scratch) as work:
            rc, output = run_check(f"export CONCORD_SUITE_RESULTS={shlex.quote(out)}; {command}", work, SUITE_TIMEOUT_S)
    except TreeError as exc:
        die(f"SUITE ERROR: cannot make the grading copy: {exc}")
    if rc == 124:
        die(f"SUITE ERROR: the Suite command ran past {SUITE_TIMEOUT_S} s on the {side}")
    results = results_of(out)
    tail = "\n".join(output.strip().splitlines()[-5:])
    if side == "base" and "pass" not in results.values():
        die(f"SUITE ERROR: no test passed on the base (exit {rc}, {len(results)} reported), so the check has nothing to "
            "compare: the Suite command runs every test file and writes JUnit XML into $CONCORD_SUITE_RESULTS (pytest "
            f"stops at a collection error unless --continue-on-collection-errors is given). Its last output:\n{tail}")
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


def item(test, decision, cand, rows, tests):
    """The record of one listed test: its decision, its candidate result and, for a regression or a lost test, the
    Test plan row that declares it."""
    it = {"test": test, "decision": decision, "candidate": cand, "declared": None, "unsourced": None}
    if decision in BAD:
        row, source = declaration(rows, test, tests)
        if source:
            it["declared"] = {"action": row_action(row), "source": source}
        elif row:
            it["unsourced"] = {"action": row_action(row), "behavior": row.get("behavior", "")}
    return it


def undeclared(rec):
    """The listed tests of an old-test record that withhold the candidate."""
    return [i for i in rec.get("items") or [] if i["decision"] in BAD and not i.get("declared")]


def record_lines(rec):
    """The headline and one line per listed test of an old-test record, as --suite prints them."""
    counts = rec.get("counts") or {}
    lines = [f"OLD TESTS: {rec['verdict']} (base {rec['base'][:8]}, {rec.get('total', 0)} old tests: "
             + ", ".join(f"{k} {counts[k]}" for k in ORDER if counts.get(k)) + ")"]
    for i in rec.get("items") or []:
        said = SAID.get(i.get("candidate"), "is missing")
        if i["decision"] == "fixed":
            text = "failed on the base, passes on the candidate"
        elif i["decision"] == "flaky":
            text = f"passed on the base, {said} on the candidate; a second run of both sides did not repeat it"
        elif i.get("declared"):
            d = i["declared"]
            text = f"passed on the base, {said} on the candidate; declared by the Test plan ({d['action']}, Source: {d['source']})"
        elif i.get("unsourced"):
            u = i["unsourced"]
            text = (f"passed on the base, {said} on the candidate; not declared: the Test plan row \"{u['behavior']}\" "
                    f"({u['action']}) names it without a Source")
        else:
            text = f"passed on the base, {said} on the candidate; not declared"
        lines.append(f"  {i['decision'].upper()} {i['test']}: {text}")
    return lines


def suite_record(root, tree, base):
    """The old-test record of the candidate `tree` against the base commit `base`, or None."""
    return read_json(Path(root) / "suite" / f"{tree}-{base}.json")


def gate_lines(rec, head, mb):
    """(why the PR gate withholds REVIEWED, or "", the OLD TESTS lines it prints) for the old-test record of a PR
    head at its merge base `mb`; rec None: no check ran on that head and base."""
    if rec is None:
        return "not run on this head", [f"OLD TESTS: NOT RUN for head {head[:8]} at merge base {mb[:8]}: in the "
                                        f"ticket's checkout, with {head[:8]} checked out and no other change, run "
                                        f"`concord.py --suite --base {mb[:12]}`, with --plan when its approved Test "
                                        "plan declares changed tests"]
    bad = undeclared(rec)
    if not bad:
        return "", record_lines(rec)
    names = ", ".join(i["test"] for i in bad[:3]) + (f" and {len(bad) - 3} more" if len(bad) > 3 else "")
    return f"undeclared: {names}", record_lines(rec)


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
    items = [item(t, d, cand.get(t), rows, tests) for t, d in sorted(decisions.items()) if d in LISTED]
    rec = {"v": 1, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "base": base, "candidate": candidate,
           "checked": checked, "command": command, "tests": globs, "plan": plan_rel, "ticket": tid,
           "revision": rev and rev["n"], "total": len(decisions), "counts": counts, "items": items}
    rec["verdict"] = ("UNDECLARED" if undeclared(rec) else
                      "DECLARED" if any(i.get("declared") for i in items) else "CLEAN")
    path = runs_root(repo) / "suite" / f"{candidate}-{base}.json"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_atomic(path, json.dumps(rec, indent=1) + "\n")
    for line in record_lines(rec):
        print(line)
    if rec["verdict"] == "UNDECLARED":
        print(DECLARE_HINT)
    print(f"record: {path}")
    return 1 if rec["verdict"] == "UNDECLARED" else 0
