#!/usr/bin/env python3
"""Tables for the rules that are plain functions, in concordlib.plan and concordlib.rules. A row gives an input and the
answer the rule promises. One command-line check of each promise stays in the suites.

Run: python3 ~/.claude/concord/tests/layer1_test.py   (exit 0 = passed)
"""

import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from concordlib import plan, rules  # noqa: E402


def phase(text):
    return f"## Phase 1 - x\nExecutor: deepseek-flash\n{text}"


class PlanTest(unittest.TestCase):
    def test_phase_text(self):
        """A phase runs to the next phase heading or heading of its level; a heading in a code fence neither starts nor
        ends one, and 2.0 and 13b are no phase numbers."""
        text = ("# Plan\n```markdown\n## Phase 2 - example\nEXAMPLE\n```\n## Phase 2 - two\nTWO\n### Notes\nNOTE\n"
                "## Phase 2.1 - two one\nSUB\n## Phase 2.10 - two ten\nTEN\n## Phase 2.0 - none\nBOGUS\n"
                "## Phase 03 - three\n```python\n# helper\n```\nTHREE\n## Phase 13b - none\nBOGUS\n")
        want = {2: ["TWO", "### Notes", "NOTE"], "2.1": ["SUB"], "2.10": ["TEN"],
                "3": ["```python", "# helper", "```", "THREE"]}
        for nested in (text, text.replace("## Phase 2.1 ", "### Phase 2.1 ")):
            self.assertEqual({n: plan.extract_phase(nested, n).split("\n")[1:] for n in want}, want)
        with self.assertRaisesRegex(plan.PlanError, r"2, 2\.1, 2\.10, 3\b"):
            plan.extract_phase(text, 9)
        self.assertEqual([plan.phase_key(word) for word in (" 2.1 ", "02", "2.", "2.0", "2.01", "2.1.1", "x")],
                         ["2.1", 2, None, None, None, None, None])

    def test_fields(self):
        """A field runs to the next field, a heading, or a blank line after content; a line in a code fence is none of
        these; only Inputs: takes a qualifier; a backticked path is one path."""
        for name, text, want in (
                ("Inputs", "Inputs and failure classes:\n- n: int in [0, 9]\nAcceptance:\n- `true`\n",
                 ("", ["- n: int in [0, 9]"])),
                ("Inputs", "Inputs:\n- x\n", ("", ["- x"])),
                ("Steps", "Steps:\n- a\n- Files and docs: x\n- b\n", ("", ["- a", "- Files and docs: x", "- b"])),
                ("Steps", "Steps:\n1. a\n```python\n# helper\n```\n2. b\nFiles: a.py\n", ("", ["1. a", "2. b"])),
                ("Files", "Files: a.py\n\nThe reviewer checks b.py by hand.\n", ("a.py", [])),
                ("Acceptance", "Notes:\n```text\nAcceptance: `false`\n```\nAcceptance:\n- `true`\n", ("", ["- `true`"]))):
            with self.subTest(text):
                self.assertEqual(plan.field_block(phase(text), name), want)
        self.assertEqual(plan.parse_files(phase("Files: `folder with spaces/a.py`\n")), ["folder with spaces/a.py"])

    def test_acceptance(self):
        """The commands are the backticked spans of item lines outside a parenthesised note. (characterization...) after a
        command, also on its wrapped next line, marks it; the bare word, a longer word or a marker before it does not."""
        for text, want in (
                ("Acceptance: `true` (characterization)\n- `python3 -m pytest t.py::k`\n- `ls` (Characterization) note\n"
                 "Inputs:\n- n: `int` in `[0, 9]`\n", [("true", True), ("python3 -m pytest t.py::k", False), ("ls", True)]),
                ("Acceptance:\n- `pytest` # not a characterization, a real test\n- `ls` (characterization) ok\n",
                 [("pytest", False), ("ls", True)]),
                ("Acceptance:\n- `true` (characterization: the P4 list)\n- `ls`\n  (characterization)\n"
                 "- `pwd` characterization of x\n", [("true", True), ("ls", True), ("pwd", False)]),
                ("Acceptance:\n- `a`\n- (characterization) `b`\n- `c` (characterizations)\n",
                 [("a", False), ("b", False), ("c", False)]),
                ("Acceptance:\n- `true` (characterization: like `make check`)\n", [("true", True)]),
                ("Acceptance:\n- `true`\n  It needs `PYTHONPATH=src` set.\n"
                 "- `grep -q x a.py` (fails until `parse()` exists)\n", [("true", False), ("grep -q x a.py", False)])):
            with self.subTest(text):
                self.assertEqual(plan.parse_acceptance_marked(phase(text)), want)

    def test_approved_text(self):
        """An edit of the prose under Open questions, Handoff or Passes keeps the hash an APPROVE binds; any other edit
        changes it. A skipped section ends at the next level 1 or 2 heading or phase, a code fence hides no heading from
        the approval, and a skip heading inside a phase hides none of the phase."""
        ph = "Phase 2 - second\nExecutor: deepseek-flash\nFiles: b.py\n"
        acc = "Acceptance:\n- `grep -q MARK b.py`\n"
        for text, changes in (
                ("## Handoff\nnotes: MARK\n", False),
                (f"### {ph}{acc}", True),                                     # a phase inside ## Open questions
                ("## Handoff contract\nthe executor returns MARK\n", True),
                ("## Handoff\nnotes\n# Interfaces\nthe executor returns MARK\n", True),
                ("## Handoff\nnotes\n   ## Interfaces\nthe executor returns MARK\n", True),
                ("## Handoff\n```\nnotes\n## Design\nthe executor returns MARK\n```text\ndiagram\n```\n", True),
                (f"### {ph}Steps:\n```md\n## Handoff\n```\n{acc}", True),
                (f"# {ph}## Handoff\nnotes for the executor\n{acc}", True),
                (f"### {ph}   ## Handoff\nnotes for the executor\n{acc}", True)):
            text = f"# Plan\nTier: M\n\n## Open questions\n- Q1 none\n\n{text}{phase('Files: a.py')}"
            with self.subTest(text):
                self.assertEqual(plan.verified_hash(text) != plan.verified_hash(text.replace("MARK", "other")), changes)

    def test_waits(self):
        """After: takes the leading phase numbers of each item; the rest of the item, or its parentheses, is the reason."""
        for value, waits, lint in (
                ("1 waits for 2 files", [(1, "waits for 2 files")], 0),
                ("2 (shares a.py), 3", [(2, "shares a.py"), (3, "")], 0),
                ("Phase 1 and 2 (needs both)", [(1, "needs both"), (2, "needs both")], 0),
                ("none", [], 0),
                ("2 (needs the parser", [], 1)):                              # an unclosed reason is linted
            with self.subTest(value):
                got, bad = plan.est_after(phase(f"After: {value}\n"))
                self.assertEqual((got, len(bad)), (waits, lint))

    def test_requirements(self):
        """What a PASS stands for leaves out Executor:, Size:, After: and the Notes: list, and nothing else: not a line in a
        code fence, an indented line, the text below the list, or a field written as a list item."""
        for text, changes in (
                ("Size: MARK\nAfter: MARK\nNotes:\n- a.py:1-1 - MARK\nFiles: f.py\n", False),
                ("Steps:\n1. Write the settings:\n```yaml\nsize: MARK\n```\n", True),
                ("Steps:\n1. Write g.py.\n   - Size: under MARK lines\n", True),
                ("Notes:\n- a.py:1-1 - the style\nKeep h.py MARK.\n", True),
                ("Notes:\n- a.py:1-1 - the style\n- Decisions: MARK\n", True)):
            with self.subTest(text):
                was, now = (plan.phase_requirements(phase(t)) for t in (text, text.replace("MARK", "other")))
                self.assertEqual(was != now, changes)


class RulesTest(unittest.TestCase):
    def test_red(self):
        """A red result is a failing test that ran: no timeout, no command that cannot run, no signal but an abort (a failed
        C or C++ assertion), and no check where nothing ran."""
        for cmd, rc, out, red in (
                ("python3 tests/test_a.py", 1, "AssertionError", True),
                ("exit 134", 134, "", True), ("./check", -6, "", True),
                ("kill -TERM $$", -15, "", False), ("sh -c check", 143, "", False),
                ("sleep 900", 124, "", False), ("./notes.txt", 126, "", False), ("no-such-command", 127, "", False),
                ("pytest -q", 5, "", False), ("python3 -m unittest", 5, "", False),
                ("pytest -q t.py", 2, "collected 0 items / 1 error\nImportError: No module named new\n", True),
                ("make check", 1, "collected 0 items\n", False), ("make check", 1, "Ran 0 tests in 0.000s\n", False),
                ("python3 nope.py", 2, "python3: can't open file '/r/nope.py': [Errno 2] No such file\n", False)):
            with self.subTest(f"{cmd}: exit {rc} {out}"):
                self.assertEqual(rules.red_result(rc, rules.nothing_ran(cmd, rc, out)), red)

    def test_green(self):
        """Exit 0 counts unless the last summary of a recognized runner (unittest's whole footer, pytest's line of counts) says
        that nothing ran. No other text decides, and no summary before the last one."""
        def footer(ran, result):
            return f"{'-' * 70}\nRan {ran} in 0.000s\n\n{result}\n"
        real, empty = footer("1 test", "OK"), footer("0 tests", "OK")
        for name, out, green in (
                ("a shell assertion", "", True),
                ("unittest, a test", real, True),
                ("unittest, none, result OK", empty, False),
                ("unittest, none, result of Python 3.12", footer("0 tests", "NO TESTS RAN"), False),
                ("unittest, none, text behind the footer", empty + "Destroying test database\n", False),
                ("unittest, every test skipped", footer("1 test", "OK (skipped=1)"), True),
                ("a test that prints a whole empty footer", empty + real, True),
                ("none, behind positive-looking lines", "Ran 3 tests in 0.001s\n5 passed in 0.10s\n" + empty, False),
                ("none, behind a whole positive footer", real + empty, False),
                ("the words alone", "Ran 0 tests in 0.000s\nno tests ran in 5 minutes\n", True),
                ("pytest, tests", "===== 1 passed, 3 deselected, 1 warning in 65.00s (0:01:05) =====\n", True),
                ("pytest, every test skipped", "1 skipped in 0.02s\n", True),
                ("pytest, none", "===== no tests ran in 0.01s =====\n", False),
                ("pytest -q, none", "\nno tests ran in 0.00s\n", False),
                ("pytest, all deselected", "13 deselected, 1 warning in 0.02s\n", False),
                ("pytest, a test that prints an empty summary", "no tests ran in 0.00s\n2 passed in 0.10s\n", True),
                ("pytest, none, behind a positive-looking line", "5 passed in 0.10s\nno tests ran in 0.01s\n", False)):
            with self.subTest(name):
                flags = [rules.nothing_ran("check", 0, out)]
                self.assertEqual(rules.acceptance_tally({"acceptance": ["check"]}, [0], flags)[0] == 1, green)
                self.assertEqual(not rules.acceptance_problems({"acceptance": ["check"]}, [0], flags), green)


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=0).result
    wrong = {getattr(test, "test_case", test).id() for test, _ in result.failures + result.errors}
    print(f"passed {result.testsRun - len(wrong)}, failed {len(wrong)}")
    sys.exit(bool(wrong))
