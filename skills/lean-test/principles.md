# Lean test: principles

Reference for [SKILL.md](SKILL.md). Read the section that fits the unclear case.

## The expected value must outrank the code

A failing test shows a mismatch between the code and an expectation. It helps only when a source independent of the code can say which side is wrong.

Sources that outrank the code:
- the spec, the outcomes, a documented requirement;
- a contract that another module or team consumes: an API, a schema, a wire or file format;
- a reference implementation that the code must match;
- a law: round trip, idempotence, ordering, monotonicity;
- a golden file that the spec owner approved.

When the expected result comes from a law or a reference implementation, test it with generated inputs instead of a list of examples.

Sources with the same authority as the code:
- config values: thresholds, lists, prompts, version pins, flags;
- the code's own output, recorded without review (a snapshot);
- constants copied from the code;
- the algorithm written again inside the test.

When a same-authority test fails, nobody can tell which side is wrong, so the fix is to make the two agree again. Such a test catches nothing and fails on every allowed change. A golden file can be stale too: on a failure, go back to the source.

## The test set is a filter on changes

It rejects each change that breaks a promise. It accepts each change the spec allows: a refactor, a config retune, performance work, a rename, log text. A test that rejects an allowed change is a defect, as much as a test that accepts a broken one.

## Config is not behaviour

A value is config when the spec names the parameter but not its value. A test that asserts it only repeats the config file. A value is a contract when the spec fixes it, such as a legal retention period; a test may assert that.

Test the logic around a config value with values that the test selects. For "flag a score at or above the threshold", inject a threshold `T`: a score just below `T` is not flagged, `T` is flagged, a score above `T` is flagged. The case at `T` catches `>` written for `>=`. The case above catches `==`. The case below catches a rule that flags everything. The test survives every retune.

Config still needs checks, and none of them asserts a tuned value:
- Shipped files obey rules that outrank their values: required keys, types, ranges, references between files. Enforce these in the production loader, and run it on the shipped files.
- Which profile loads and which override wins is behaviour. Test it with fixture values you can tell apart.
- A result that needs production data or models belongs in an evaluation, with a threshold the owner sets.

## Test through contracts

Test behaviour through an interface that real callers use and that a refactor leaves alone. A test that reaches a private symbol, calls a helper extracted for the test, or mocks one of your own modules is tied to how the code is built. It breaks on a refactor that keeps behaviour.

Each case pays for its level. Test the variants of one rule where the rule is decided, as rows of one direct test. Keep one end-to-end case for each path that connects the rule to its callers. A new variant is a new row, not a new scenario.

## Guards belong at trust boundaries

A routine does not check its own preconditions again; its callers own them. Validate input once, where it enters the system. Each guard adds a branch, and each branch needs a test or a reason. Where possible, select a type that cannot hold the bad state.

State that something else can change between the check and the use is input too: a balance that two requests spend at the same time, a row, a file. Enforce that invariant where the state changes, in one atomic step.

## The suite outlives the task

Each test is a standing claim: this behaviour, this expected result, from this source. A new case earns its place only by a failure that the existing tests miss. Equal line coverage does not make a test redundant; only an argument about the failures each test catches does.

A red test is evidence first. The requirement changed, the old expectation was wrong, or the new code is wrong: the source decides. When two sources of equal rank disagree, ask the owner. Do not edit an expectation until it passes.

An expectation for removed behaviour can continue to pass, so nothing flags it. Remove it in the same change. Leave the tests of behaviour that the task did not touch.

A test protects only when a script or a CI job runs it. Add a test that nothing runs to one of them, or delete it.

Name each test for its behaviour, not for a ticket. A test of unknown origin is a change detector until someone establishes what it must show.

## A finding on a test needs evidence

- a wrong implementation that the test accepts;
- an allowed change that the test rejects;
- a required case that is skipped, never collected or not deterministic.

Without evidence, it is a question, not a defect.

## Limits

- Completeness holds only for the behaviours you listed. The spec owner decides whether they match the real requirement.
- Coverage shows that a branch ran, not that a test checked its result.
