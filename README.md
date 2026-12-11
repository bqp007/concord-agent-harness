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

Upgrading from an older Concord:

- A marketplace install: in a terminal, `claude plugin marketplace update concord`, then `claude plugin update concord@concord`.
- An install from the old `install.sh`: it linked Concord's agent files in `~/.claude/agents/`, `~/.claude/commands/concord` and `~/.claude/skills/concord:*` into `adapters/claude-code/` of this repository, which no longer exists. Remove those links (`find ~/.claude -lname '*adapters/claude-code*'` lists them; check that each points into this repository). `~/.claude/concord/` is no longer used, but it also holds your own files (`OWNER.md`, repository notes, run records, settings backups): move it aside rather than delete it. Then install as above.
