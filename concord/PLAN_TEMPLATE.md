# Plan: <ticket title>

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
- <the parts, and where and how they meet, one line each>

## Conflicts between sources
- <spec, code, Figma or cases that disagree, or "none">

## Phase 1 - Expect
Executor: tester
Risk: low
Files: tests/test_feature.py, tests/test_parse_boundary.py
Baseline: skip
Purpose: end-to-end tests from the ticket and boundary tests from the parts' `Interfaces:`, each failing on the
current code.
Acceptance:
- `pytest tests/test_parse_boundary.py -q` (fails until Phase 2)
- `pytest tests/test_feature.py -q` (fails until Phase 4)

## Phase 2 - <part A>
Executor: free-deepseek-flash
Risk: medium
After: 1 (its boundary tests)
Files: path/to/parse.py, tests/test_parse.py
Purpose: <the observable behaviour this part delivers>
Interfaces:
- `def parse(raw: str) -> Result` (new; Phase 3 calls it): raises `ValueError` on empty input
Acceptance:
- `pytest tests/test_parse_boundary.py tests/test_parse.py -q`
Out of scope: <tempting edits>

## Phase 3 - <part B>
(as Phase 2)

## Phase 4 - Join
Executor: planner
After: 2, 3 (the parts it joins)
Purpose: the parts together pass the end-to-end tests.
Acceptance:
- `pytest tests/test_feature.py -q`

## Handoff
(if another session runs it)
- <settled decisions, what the investigation learned>

<!--
- Flow: the planner splits the work into parts and states only their boundaries and their order; the tester writes
  the tests; each executor builds one part with a free hand on the method; the join runs the end-to-end tests.
- The verifier's APPROVE binds the ticket record, the grading files and each phase's text but its `Executor:`,
  `Size:` and `After:`. Anything else may change after it (the design, the conflicts between sources, the open
  questions, the handoff, those fields, except an `Executor:` edit that moves a phase to or from the tester): the
  report lists each such edit as a diff against the approved text. An edit of what the APPROVE binds needs a new
  verdict.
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
- Expect: one phase with `Executor: tester`, run by the tester agent, which reads only the ticket record and the
  parts' `Interfaces:`. Its `Files:` are the grading files: every other executor phase that changes one is rejected
  and cannot pass (exit 7). End-to-end tests check what the ticket states; boundary tests check each `Interfaces:`
  entry. New cases per behaviour by the phase's Risk: low 1, medium 2, high 4 (the `concord:lean-testing` budget).
  A test that accepts any answer checks nothing: when two outputs are allowed, test the property both must have.
- Parts: one phase each, about 5 files and one purpose. `Interfaces:` names only the part's boundary: what its
  neighbours call or receive, exactly. Its internals, their unit tests (in its own `Files:`) and its method are the
  executor's. A part runs its boundary tests and its own tests, never the end-to-end tests.
- Join: a planner phase after the last part, with no `Files:`, whose acceptance is the end-to-end tests. A failure
  goes back to the part whose boundary test should have caught it, as a test defect to the tester, or to the planner
  when the split was wrong.
- A ticket with one part needs no join: its phase runs the end-to-end tests.
- `After:` names only a real wait, with its reason. `After:` and `Executor:` are scheduling advice: no run checks that
  the phases it waits for passed or that its executor is the one named.
- Risk (default medium) picks the review: low = approve-only flash, medium = the reviewer-opus55 agent, high = the
  reviewer-opus55 agent and a flash review from another model family, both of the same change. High: untrusted
  input, scores or thresholds, security, money, data deletion or concurrency.
- Files: every changed file with behavior, exact paths, comma-separated; a path in backticks is one path, spaces
  included; an entry ending in `/` covers a folder and what it will hold; a glob's `*` also crosses `/`; an absolute
  path or one with a `..` part refuses the run (exit 2). `Files:` is the planner's estimate, not an owner limit:
  an executor changes another file that the change needs and explains it (DEVIATIONS); the run's report lists it
  (OUT OF SCOPE) and the review reads it. A file the change must not touch belongs under `Out of scope:`. The run
  lock lets phases whose Files and Follow-through are disjoint run in one checkout at once. Only planner phases list the repo's `Cases:` file.
- Follow-through: patterns for the files that change only because the phase's change requires it and carry no
  behavior of their own: docs that describe the changed code, build source lists, generated notes. They join the
  write scope and the lock, and the run's report lists the ones changed (`follow-through:`). Never
  tests, fixtures, grading files or the `Cases:` file: a tester's file stays a grading file whatever a pattern
  covers.
- Split: a ticket whose parts can land and be reviewed apart gets a `## Split` table instead of phases,
  `| Child | Done when | Files | Interface it gives the others | After |`, one row per child ticket. It is verified
  and approved once; each child then gets its own plan and run (`/concord:run`, "A large ticket").
- Acceptance: one command per list line, or the inline value after `Acceptance:`; inline code on a continuation line
  or inside a parenthesised note is prose. Commands run under `/bin/sh -c` without pipefail. A command marked
  `(fails until …)` must fail as a test until then: a non-zero exit other than a timeout (124), a command that
  cannot run (126, 127) or a signal; an abort (134) counts as a failing test. Fast, deterministic offline commands
  that check behaviour, not wiring, tell right from plausible wrong code, and fail on the untouched code (red run) unless marked `(characterization)`.
  A command that selects tests fails when it selects none: name the test, or use a runner that fails on an empty
  selection (pytest exits 5; `go test -run X` and `cargo test X` pass when nothing matches). A
  behaviour-preserving phase sets `Baseline: pass`, optionally `Characterize: <command>` (output diffed before and
  after). Acceptance leaves the checkout as it found it: output goes to ignored paths or to
  cache output (built-in names and the `generated` setting). The ticket's changes stay uncommitted, so a check that
  needs paths unchanged (`git diff --quiet HEAD -- <paths>`) names only paths that no phase up to its own changes;
  one that covers a tracked file of such a phase's `Files:` fails on correct work: `--lint` prints an ACCEPTANCE
  CONFLICT line for it and `--plan-verdict` records no APPROVE.
- The old-test check (`concord.py --suite --base <start>`, `/concord:run` §8) lists each old test the change broke,
  and the reviewer checks each against the ticket.
- A heading or a `Field:` line inside a closed code fence is example text. A phase with two headings, or a field
  given twice: every command reads the first.
-->
