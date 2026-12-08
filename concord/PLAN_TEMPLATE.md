# Plan: <ticket title>

Tier: <S|M|L>
Size: ~<N> lines
Tests: +<A>/−<D> lines
Done when: <the result and the command or number showing it>
Ship: <PR to <branch>, or no PR and why>

## Ticket
```text
<the ticket as the owner gave it, verbatim; a longer fence, such as ````text, when the ticket holds a fence>
```

## Settled
- <the question>: <the owner's answer, in the owner's words> (or "none")

## Defaults taken
- <the choice>: <the default>. Alternatives: <the other outcomes>. Evidence: <what supports each, with its
  citation>. Source: <owner | evidence <citation> | planner default> (or "none")

## Open questions
- Q1 <a question that no phase depends on, or "none">

## Design
- <the change by workflow stage, one line each>

## Test plan
| Behavior | Existing tests | Action | Home | Source |
|---|---|---|---|---|
| <one touched behavior> | <test names, or none> | <KEEP, EXTEND, MERGE, REPLACE, DELETE or ADD> | <test file> | <the ticket, an owner decision, a public interface, a real caller or an existing test; none for KEEP> |

## Conflicts between sources
- <spec, code, Figma or cases that disagree, or "none">

## Phase 1 - Failing tests for <behaviour>
Executor: planner
Risk: low
Size: ~<N> lines
Files: tests/test_module.py
Baseline: skip
Purpose: failing tests that tell the intended behaviour from the current one and the obvious wrong fix.
Acceptance:
- `pytest tests/test_module.py -q` (fails until Phase 2)

## Phase 2 - <short name>
Executor: free-deepseek-flash
Risk: medium
Size: ~<N> lines
After: 1 (<the reason it waits>)
Files: path/to/module.py
Follow-through: docs/module.md
Purpose: <the observable behaviour this phase delivers>
Steps:
1. <an operation that must happen, or must happen in this order, with the reason>
Notes:
- path/to/caller.py:main - the only caller
- path/to/module.py:40-60 - the old parser
Interfaces:
- `def parse(raw: str) -> Result` (new): raises `ValueError` on empty input
Decisions: <choices not to revisit>
Acceptance:
- `pytest tests/test_module.py -q`
- `pytest tests/test_existing.py -q` (characterization)
- `git diff --quiet HEAD -- include/` (characterization: no phase changes include/)
Out of scope: <tempting edits>

## Passes
<copied from `concord.py --estimate --plan PLAN_<ticket>.md` after the verifier's APPROVE>
```text
Phase 1 planner 4 min ──> Phase 2 free-deepseek-flash 20 min
CRITICAL PATH: 1 → 2 = 24 min; session lane 7 min; final revision 20 min
```
ETA: <N> min, lands at <hh:mm> local

## Handoff
(if another session runs it)
- <settled decisions, what the investigation learned>

<!--
- The ticket record (`## Ticket`, `## Settled`, `## Defaults taken`) is approved text: the executor, the verifier and
  the reviewers read it from the approved revision, whole. `## Ticket` holds the ticket verbatim in a code fence, so
  that its own headings stay in it: a ticket outside a fence ends at its first `## ` heading, which every plan reader
  then takes for part of the plan. `## Settled` holds the owner's answers, and `## Defaults taken` each consequential
  choice that no answer settles, with its alternatives, the evidence for each and its `Source:`. The ticket and the
  owner's answers bind first, then public interfaces, real callers and pre-change tests, then the plan, which sets the
  scope and the order; a planner default carries no owner authority, and a choice between materially different
  outcomes that no source settles is the owner's (NEEDS_DECISION, `/concord:run` §2). `## Open questions` is prose outside the approved
  text, which none of them reads: a choice that a phase depends on goes in `## Defaults taken`. `--lint` prints a
  PLAN LINT line for a plan with no `## Ticket`, for a ticket outside a fence and for a default with no `Source:`.
  No one after the planner sees the owner's original, so the planner's copy is the ticket that binds.
- The schedule (`## Passes`) and its diagram: `/concord:run` §4. The planner writes `Size:` and `After:`, never
  minutes; `--estimate` turns them and the run ledger into minutes. `After:` names only a real wait, with its reason. `After:` and `Executor:` are scheduling advice:
  no run checks that the phases it waits for passed or that its executor is the one named.
- Tier: the planner's judgment of the plan's size, which sets the estimate's final revision and turns on the drift clock;
  no line count decides it.
- Risk (default medium) picks the review: low = approve-only flash, medium = the reviewer-opus55 agent, high = the
  reviewer-opus55 agent and a flash review from another model family, both of the same change. High: untrusted
  input, scores or thresholds, security, money, data deletion or concurrency.
- Files: every changed file with behavior, exact paths, comma-separated; a path in backticks is one path, spaces
  included; an entry ending in `/` covers a folder and what it will hold; a glob's `*` also crosses `/`; an absolute
  path or one with a `..` part refuses the run (exit 2). Scope is enforced during the run only on
  OpenCode, and every run's report checks it (OUT OF SCOPE); the run lock lets phases whose Files and Follow-through
  are disjoint run in one checkout at once. Only planner phases list the repo's `Cases:` file.
- Follow-through: patterns for the files that change only because the phase's change requires it and carry no
  behavior of their own: docs that describe the changed code, build source lists, generated notes. They join the
  write scope, the lock and the drift check, and the run's report lists the ones changed (`follow-through:`). Never
  tests, fixtures, grading files or the `Cases:` file: a Test plan Home file stays a grading file whatever a pattern
  covers.
- `Purpose:` says the observable behaviour, `Interfaces:` and `Decisions:` the binding constraints, `Notes:` guidance.
  A Python signature in `Interfaces:` is checked only when one file of `Files:` defines its name (for a method, one
  class): list that file rather than its folder. The method is the executor's, whichever model runs the phase: a plan
  states the requirements, and the order work must take with its reason, never a method of its own. `Steps:` is
  optional and binds executor and reviewer: write it only for operations that must happen, or must happen in that
  order, each with its reason. The `Steps:` of an approved plan stay required, in their order. A `Decisions:` clause
  that fixes an internal method needs a cited source (the ticket, a public interface, a real caller or a pre-change
  test); a planner default goes in `Notes:` as a hint.
- Split: a ticket whose parts can land and be reviewed apart gets a `## Split` table instead of phases,
  `| Child | Done when | Files | Interface it gives the others | After |`, one row per child ticket. It is verified
  and approved once; each child then gets its own plan and run (`/concord:run`, "A large ticket").
- Notes: the dispatcher inlines each pointer's current code into the executor's task, resolving functions by name, as
  line numbers drift between runs. That code, the repository notes and any `--extra` feedback are read at each run
  and are not part of the approved plan's hash.
- Acceptance: one command per list line, or the inline value after `Acceptance:`; inline code on a continuation line
  or inside a parenthesised note is prose. Commands run under `/bin/sh -c` without pipefail. A command marked
  `(fails until …)` must fail as a test until then: a non-zero exit other than a timeout (124), a command that
  cannot run (126, 127) or a signal; an abort (134) counts as a failing test. A check where nothing ran (no test
  collected or run, or a test file Python cannot open) is not a failing test, and at exit 0 it is not a passing one
  (the last unittest or pytest summary in its output decides). Fast, deterministic offline commands
  that check behaviour, not wiring, tell right from plausible wrong code, and fail on the untouched code (red run) unless marked `(characterization)`. A
  behaviour-preserving phase sets `Baseline: pass`, optionally `Characterize: <command>` (output diffed before and
  after). Acceptance leaves the checkout as it found it (exit 7 otherwise): output goes to ignored paths or to
  cache output (built-in names and the `generated` setting). The ticket's changes stay uncommitted, so a check that
  needs paths unchanged (`git diff --quiet HEAD -- <paths>`) names only paths that no phase up to its own changes;
  one that covers a tracked file of such a phase's `Files:` fails on correct work: `--lint` prints an ACCEPTANCE
  CONFLICT line for it and `--plan-verdict` records no APPROVE.
- Test plan: the rows and actions follow the `concord:lean-testing` skill, within its budget of new cases per behaviour
  (low 1, medium 2, high 4 by the phase's Risk); `--lint` flags a `Tests:` estimate above half of `Size:`. `Tests:` is a planning estimate: the report
  prints it beside the actual test lines and it decides nothing. Home names the test file: an executor phase that changes a Home file its Files: does
  not list is rejected and cannot pass (exit 7). Source names the requirement a row's tests check: the ticket, an owner
  decision, a public interface, a real caller or an existing test; `--lint` prints a PLAN LINT line for a row that is
  not KEEP and names none. EXTEND keeps every old assertion of its tests; a row that changes an old expectation is
  REPLACE, and DELETE removes a test. The old-test check (`concord.py --suite --base <start> --plan <plan>`, `/concord:run` §8)
  counts an old test that now fails as declared only by such a row of the plan's newest approved revision, with its
  Source, whose Existing tests name it by its id as the check prints it (in backticks), by its test file (its path in
  the base, or a file name no other base file has), or by a name no other test has. A test that accepts any answer checks nothing: when two outputs are allowed, test the property both
  must have.
- A heading or a `Field:` line inside a closed code fence is example text. A phase with two headings, or a field
  given twice, draws a PLAN LINT line, and every command reads the first.
- One phase: about 5 files and one purpose; Steps, Notes, Interfaces, Decisions, Out of scope only when needed.
-->
