"""Rules derived from Concord's records: the expected-red rule, run states, supersession and verdict words.

The module reads records and derives state only. It uses the standard library only, calls no `die`, keeps no module
state, writes nothing and runs no git.
"""

import re
import signal
from pathlib import Path

from . import plan


def failing_test(rc):
    """Whether a non-zero exit code is a failing test (a red result): not a timeout (124), a command that cannot run
    (126, 127) or one a signal other than an abort ended (a negative code, or 128 + N, the status a shell gives a child
    signal N ended). An abort (SIGABRT) is how a failed C or C++ assertion ends, so it is a failing test. Commands run
    under /bin/sh -c without pipefail: a pipeline's status is its last command's."""
    if rc in (-signal.SIGABRT, 128 + signal.SIGABRT):
        return True
    return rc > 0 and rc not in (124, 126, 127) and not 128 < rc <= 128 + 64


# A result where nothing ran: pytest's and unittest's own words, and Python's message for a script it cannot open.
NOTHING_RAN_RE = re.compile(
    r"(?i:no tests ran)|Ran 0 tests|collected 0 items(?! / )|: can't open file '[^\n]*': \[Errno")

# A recognized runner's own summary: unittest's whole footer, or pytest's line of counts.
PYTEST_COUNT = r"\d+ (?:passed|failed|errors?|skipped|deselected|xfailed|xpassed|warnings?|rerun|subtests passed)"
SUMMARY_RE = re.compile(r"^-{70}\nRan (\d+) tests? in [\d.]+s\n\n(.*)$"
                        rf"|^[= ]*(no tests ran|{PYTEST_COUNT}(?:, {PYTEST_COUNT})*) in [\d.]+s\b", re.M)


def empty_summary(out):
    """Whether the last summary of a recognized runner in the output says that nothing ran: unittest counts no test and
    ends with `OK` or `NO TESTS RAN`, or pytest says so or counts only deselected tests and warnings."""
    last = None
    for last in SUMMARY_RE.finditer(out):
        pass
    if last is None:
        return False
    ran, result, counts = last.groups()
    if ran is not None:
        return ran == "0" and result in ("OK", "NO TESTS RAN")
    return not re.search(r"\d+ (?!deselected|warning)", counts)


def nothing_ran(cmd, rc, out):
    """Whether a result shows that nothing ran (no test collected or run, or a test file Python cannot open). At exit 0
    only the last summary of a recognized runner shows it (empty_summary), because a test may print what it likes. A
    non-zero result shows it by pytest's exit 3, 4 or 5, unittest's exit 5, or the output `out`. A red result needs a
    test that ran and failed."""
    if not rc:
        return empty_summary(out or "")
    if rc in (3, 4, 5) and re.search(r"\b(?:pytest|py\.test)\b", cmd):
        return True
    if rc == 5 and re.search(r"\bunittest\b", cmd):
        return True
    return bool(NOTHING_RAN_RE.search(out or ""))


def red_result(rc, nothing):
    """Whether a result is a failing test that ran: a failing_test whose command did not show that nothing ran."""
    return failing_test(rc) and not nothing


def green_result(rc, nothing):
    """Whether a result is a passing check: exit 0 of a command that did not show that nothing ran."""
    return rc == 0 and not nothing


def nothing_flags(results):
    """The `nothing_ran` flag of each (command, exit code, output) result."""
    return [nothing_ran(c, r, out) for c, r, out in results]


def acceptance_expect(rec):
    """The expected result of each acceptance command of a run (`rec`, its state or meta): green, or red for a command
    marked `(fails until`."""
    cmds = rec.get("acceptance") or []
    expect = list(rec.get("acceptance_expect") or [])
    return expect + ["green"] * (len(cmds) - len(expect))


def acceptance_problems(rec, after, nothing=None):
    """The acceptance results (`after`: exit codes in command order) that are not the expected ones for the run
    (`rec`, its state or meta): exit 0 for a green command, unless nothing ran (`nothing`); for a command marked
    `(fails until`, a failing test (failing_test) that ran. `nothing` defaults to the run's acceptance_after_nothing_ran
    list, and an index beyond it reads False (a record written before that list existed)."""
    if nothing is None:
        nothing = rec.get("acceptance_after_nothing_ran") or []
    cmds, expect = rec.get("acceptance") or [], acceptance_expect(rec)
    out = []
    for k, cmd in enumerate(cmds):
        empty = k < len(nothing) and nothing[k]
        if k >= len(after):
            out.append(f"no result from after the run: {cmd}")
        elif expect[k] == "green" and not green_result(after[k], empty):
            out.append(f"exit {after[k]}{' but no test ran' if after[k] == 0 else ''}, expected green: {cmd}")
        elif expect[k] == "red" and not red_result(after[k], empty):
            out.append(f"exit {after[k]}, not red as expected: the command is marked `(fails until …)`, so it must "
                       f"still end as a failing test, and a timeout, a command that cannot run, a signal other than "
                       f"an abort or a check where nothing ran is not one: {cmd}")
    return out


def baseline_all_green(st):
    """Whether the red run of a `Baseline: fail` phase found every acceptance command already passing: tests that do
    not test the phase."""
    baseline = st.get("baseline") or []
    return (st.get("baseline_mode") == "fail" and bool(baseline)
            and all(green_result(b["rc"], b.get("nothing_ran")) for b in baseline))


def baseline_failing(st):
    """How many red-run commands failed before the change: failing tests under `Baseline: fail` (a timeout, a command
    that cannot run, a signal other than an abort or a check where nothing ran is no red result), whatever is no green
    result under `Baseline: pass`."""
    return sum(red_result(b["rc"], b.get("nothing_ran")) if st.get("baseline_mode") == "fail"
               else not green_result(b["rc"], b.get("nothing_ran")) for b in st.get("baseline") or [])


def acceptance_tally(rec, after, nothing=None):
    """(n, text): how many acceptance results `after` are the expected ones, `n/m pass`, or `n/m as expected` when the
    run has an expected-red command (a red result that ran counts, not exit 0). Exit 0 of a check where nothing ran
    counts as neither. `nothing` defaults to the run's acceptance_after_nothing_ran list; an index beyond it reads
    False."""
    if nothing is None:
        nothing = rec.get("acceptance_after_nothing_ran") or []
    expect = acceptance_expect(rec)
    n = 0
    for k, rc in enumerate(after):
        as_expected = red_result if k < len(expect) and expect[k] == "red" else green_result
        n += as_expected(rc, k < len(nothing) and nothing[k])
    return n, f"{n}/{len(after)} " + ("as expected" if "red" in expect[:len(after)] else "pass")


RESOURCE_RC = 125              # run_process: the watchdog stopped the run, or free disk was too low to start it


def phase_run_folder(name):
    """Whether a run folder holds a phase run: not a dry run, a lint or a review."""
    return not name.split("-", 2)[-1].startswith(("dry-", "lint-", "review-"))


def counted_run(root, state, meta):
    """Whether a run of the plan is one of its phase runs: not aborted, not refused for lack of free disk (exit code 125
    after no time at all: the executor never started), and no dry run, lint or review."""
    rid = meta.get("run_id") or state.get("run_id") or "?"
    refused = meta.get("rc") == RESOURCE_RC and not meta.get("seconds")
    return phase_run_folder(rid) and not (refused or (root / rid / "aborted").exists())


def run_open(run_dir):
    """Whether the run is open: it has a start state, no aborted marker, and not both its meta.json and its report.md
    (a close cut between them leaves it open)."""
    run_dir = Path(run_dir)
    return ((run_dir / "state.json").exists() and not (run_dir / "aborted").exists()
            and not ((run_dir / "meta.json").exists() and (run_dir / "report.md").exists()))


def phase_states(root, approved, rev_n, runs):
    """{phase: (state, detail)} for each phase of the approved text `approved` (revision `rev_n`), from the last of its
    counted runs among `runs` [(state, meta)], oldest first. PASS: that run passed the requirements this text holds
    for the phase (phase_requirements of the phase.md it ran). CHANGED: it passed requirements that a later revision
    changed. Else FAIL, OPEN, NO VERDICT or NOT RUN. A CHANGED, FAIL or NOT RUN phase needs a run; an OPEN run needs
    --end and a verdict, a NO VERDICT run a verdict."""
    last, out = {}, {}
    for state, meta in runs:
        if counted_run(root, state, meta):
            last[state.get("phase")] = (state, meta)
    for number in dict.fromkeys(key for key, _, _ in plan.phase_spans(approved)):
        if number not in last:
            out[number] = ("NOT RUN", "")
            continue
        state, meta = last[number]
        rid = meta.get("run_id") or state.get("run_id")
        if not meta or not meta.get("verdict"):
            if run_open(Path(root) / rid if rid else Path(root)):
                out[number] = ("OPEN", f"run {rid}")
            else:
                out[number] = ("NO VERDICT", f"run {rid}")
        elif meta["verdict"] != "PASS":
            out[number] = ("FAIL", f"run {rid}, cause {meta.get('cause') or '-'}")
        elif plan.phase_requirements((Path(root) / rid / "phase.md").read_text()) != plan.phase_requirements(
                plan.extract_phase(approved, number)):
            out[number] = ("CHANGED", f"run {rid} passed revision {state.get('revision') or '?'}; revision {rev_n or '?'} "
                                      "changed the phase")
        else:
            out[number] = ("PASS", f"run {rid}, revision {state.get('revision') or '?'}")
    return out


def _coerce_str(value):
    return value if isinstance(value, str) else ("" if value is None else str(value))


_FLAT_MAP = {ord(c): " " for c in "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029\t"}


def _flat(text):
    """Neutralise an untrusted free-text field for the rendered report or the ledger section: brackets to
    parentheses, and every character str.splitlines treats as a line break (plus tabs) to one space (R2)."""
    return _coerce_str(text).replace("[", "(").replace("]", ")").translate(_FLAT_MAP)


def verdict_word(entry):
    """A verdict as the report writes it: the verdict, then ` (forced)` and ` [<cause>]` when the entry has them."""
    word = _flat(entry.get("verdict") or "")
    if entry.get("forced"):
        word += " (forced)"
    if entry.get("cause"):
        word += f" [{_flat(entry.get('cause'))}]"
    return word
