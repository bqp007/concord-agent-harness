"""Rules derived from Concord's records: the expected-red rule, run states, supersession and verdict words.

The module reads records and derives state only. It uses the standard library only, calls no `die`, keeps no module
state, writes nothing and runs no git.
"""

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


def acceptance_expect(rec):
    """The expected result of each acceptance command of a run (`rec`, its state or meta): green, or red for a command
    marked `(fails until`."""
    cmds = rec.get("acceptance") or []
    expect = list(rec.get("acceptance_expect") or [])
    return expect + ["green"] * (len(cmds) - len(expect))


def acceptance_problems(rec, after):
    """The acceptance results (`after`: exit codes in command order) that are not the expected ones for the run
    (`rec`, its state or meta): exit 0 for a green command; for a command marked `(fails until`, a failing test
    (failing_test)."""
    cmds, expect = rec.get("acceptance") or [], acceptance_expect(rec)
    out = []
    for k, cmd in enumerate(cmds):
        if k >= len(after):
            out.append(f"no result from after the run: {cmd}")
        elif expect[k] == "green" and after[k] != 0:
            out.append(f"exit {after[k]}, expected green: {cmd}")
        elif expect[k] == "red" and not failing_test(after[k]):
            out.append(f"exit {after[k]}, not red as expected: the command is marked `(fails until …)`, so it must "
                       f"still end as a failing test, and a timeout, a command that cannot run or a signal other than "
                       f"an abort is not one: {cmd}")
    return out


def baseline_all_green(st):
    """Whether the red run of a `Baseline: fail` phase found every acceptance command already passing: tests that do
    not test the phase."""
    baseline = st.get("baseline") or []
    return st.get("baseline_mode") == "fail" and bool(baseline) and all(b["rc"] == 0 for b in baseline)


def baseline_failing(st):
    """How many red-run commands failed before the change: failing tests under `Baseline: fail` (a timeout, a command
    that cannot run or a signal other than an abort is no red result), whatever is not exit 0 under `Baseline: pass`."""
    return sum(failing_test(b["rc"]) if st.get("baseline_mode") == "fail" else b["rc"] != 0
               for b in st.get("baseline") or [])


def acceptance_tally(rec, after):
    """(n, text): how many acceptance results `after` are the expected ones, `n/m pass`, or `n/m as expected` when the
    run has an expected-red command (a failing test counts, not exit 0)."""
    expect = acceptance_expect(rec)
    n = sum(failing_test(rc) if k < len(expect) and expect[k] == "red" else rc == 0 for k, rc in enumerate(after))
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
