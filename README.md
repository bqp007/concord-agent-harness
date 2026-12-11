# concord-next

A workflow for coding agents in three skills. Terms are in [CONTEXT.md](CONTEXT.md).

- `skills/plan/` - divide a ticket into parts, agree the outcomes, run one agent for each part.
- `skills/lean-test/` - what a sufficient check is.
- `skills/lean-change/` - what a change that is cheap to maintain looks like.

## Rule for this repository

The text that a model reads (each `SKILL.md`, with its description) describes; it does not prescribe steps. Each `SKILL.md` body has at most 250 words. A change to that text is a change of its own and comes with a benchmark run.

## Install

In Claude Code:

```
/plugin marketplace add bqp007/concord-agent-harness
/plugin install concord@concord
```

An install from the old `install.sh` linked Concord's agent files in `~/.claude/agents/`, `~/.claude/commands/concord` and `~/.claude/skills/concord:*` into `adapters/claude-code/`, and copied the dispatcher to `~/.claude/concord/`. `adapters/claude-code/` no longer exists: remove only those links (`find ~/.claude -lname '*adapters/claude-code*'` lists them) and that copy, then install as above.
