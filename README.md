# concord-next

A workflow for coding agents in three skills. Terms are in [CONTEXT.md](CONTEXT.md).

- `skills/plan/` - divide a ticket into parts, agree the outcomes, run one agent for each part.
- `skills/lean-test/` - what a sufficient check is.
- `skills/lean-change/` - what a change that is cheap to maintain looks like.

## Rule for this repository

The text that a model reads (each `SKILL.md`, with its description) describes; it does not prescribe steps. Each `SKILL.md` body has at most 250 words. A change to that text is a change of its own and comes with a benchmark run.
