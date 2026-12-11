# concord-next

A workflow for coding agents in three skills. Terms are in [CONTEXT.md](CONTEXT.md).

- `skills/plan/` - divide a ticket into parts, agree the outcomes, run one agent for each part.
- `skills/lean-test/` - what a sufficient check is.
- `skills/lean-change/` - what a change that is cheap to maintain looks like.

## Rule for this repository

The text that a model reads (each `SKILL.md`, with its description) describes; it does not prescribe steps. Each `SKILL.md` body has at most 250 words. A change to that text is a change of its own and comes with a benchmark run.

## Executors on OpenCode models

An executor is a Claude Code subagent unless you say otherwise, so the cheapest model on the ladder is Haiku. To start parts on OpenCode's cheaper models, state the ladder, cheapest first, and the command for an OpenCode model, in the project's `CLAUDE.md` or in the request:

```
Concord model ladder: opencode-go/<model>, sonnet, opus.
Run an opencode-go executor in its part's worktree, with the brief in a file outside it:
opencode run -m opencode-go/<model> --auto --format json -f <brief file> "Do the part in the attached brief."
```

- Sign in once with `opencode auth login`; `opencode models` lists the model names.
- The brief goes in a file, not in the command line, so the shell does not run the commands it quotes. `--format json` prints events that include each step's token use.
- `--auto` approves every permission that is not denied, and `opencode run` has no sandbox of its own. Deny file access outside the working folder in your OpenCode config, `~/.config/opencode/opencode.json` for every project or the repository's `opencode.json`: `{"permission": {"external_directory": "deny"}}`. A shell command that the model runs can still reach other paths.
- Give every part its own worktree (`git worktree add`), whatever its model. Before the join, a change outside a part's boundary fails that part, as `skills/plan` says.

## Install

In Claude Code:

```
/plugin marketplace add bqp007/concord-agent-harness
/plugin install concord@concord
```

Upgrading from an older Concord:

- A marketplace install: in a terminal, `claude plugin marketplace update concord`, then `claude plugin update concord@concord`.
- An install from the old `install.sh`: it linked Concord's agent files in `~/.claude/agents/`, `~/.claude/commands/concord` and `~/.claude/skills/concord:*` into `adapters/claude-code/` of this repository, which no longer exists. Remove those links (`find ~/.claude -lname '*adapters/claude-code*'` lists them; check that each points into this repository). `~/.claude/concord/` is no longer used, but it also holds your own files (`OWNER.md`, repository notes, run records, settings backups): move it aside rather than delete it. Then install as above.
