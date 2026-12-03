# Contributing to Concord

Changes to Concord do not run through Concord itself: a process under repair should not grade its own repair. Every change has a short plain plan, tests written before the code, an independent review of the whole diff and a maintainer's acceptance.

## Before you start

- Open an issue for anything larger than a small fix, so the design can be agreed before work starts.
- Read [docs/WORKFLOW.md](docs/WORKFLOW.md) for the loop and `concord/PLAN_TEMPLATE.md` for the plan format.

## Making a change

1. Write a short plain plan: the decisions, what each change does, and the scenarios that must fail before the change and pass after it.
2. Add or extend a suite under `concord/tests/` that fails before the change (bash, a fake HOME, no network). Tests are written before the implementation and are not edited by whoever implements it.
3. Implement the change by hand or with an agent, without `concord.py` runs on this repository.
4. Get an independent review: someone or something that did not write the change.
5. Run the checks the change can break, by the table below. CI runs all three full checks on every pull request and every push to main, and a merge into main needs its required jobs green, so the full matrix still runs before anything lands. Run the full three yourself when the change crosses areas, touches shared machinery, or you are unsure:

```bash
bash concord/tests/run_all.sh
bash tests/package_test.sh
bash tests/demo_test.sh
```

A suite runs on its own as `bash concord/tests/<name>_test.sh` (the tables of the plan and rule functions as `python3 concord/tests/layer1_test.py`); several can run at once. A suite with sections takes section names as arguments to run a part (`--sections` lists them), the way `run_all.sh` splits the longest ones.

| The change touches | Run locally |
|---|---|
| Only docs, README, site/, examples/, assets/, CITATION, SECURITY or CONTRIBUTING | `bash tests/package_test.sh`, and `bash tests/demo_test.sh` when the README's demo, assets or examples changed |
| adapters/ (skills, agents, commands, hooks) or `install.sh` | package_test |
| one module of `concord/concordlib/`, or `wt.py` | its suites (below), then package_test |
| shared machinery: `base`, `records`, `store` or `tree`, the run state, meta and ledger formats, `lib.sh`, `run_all.sh`, or `concord/*.md` and `concord/*.conf` (read into prompts, packets and settings) | the full three checks |
| one suite file only | that suite |

Each module of `concord/concordlib/` and the suites that hold its promises. Nearly every suite also approves a plan and starts a run, so a change to `plan`, `gates` or `runs` shows in most of them:

| Module | Suites |
|---|---|
| `plan`, `rules` | layer1, plan_dispatch, gaps |
| `gates` | guards, plan_dispatch, handoff |
| `executors` | delegate, sandbox |
| `checks` | testquality, papers, run_lifecycle |
| `runs` | run_lifecycle, guards, delegate, gaps |
| `verdicts` | papers, grading_state, run_lifecycle; worktree for `wt.py join` |
| `restore` | restore, cpptools |
| `mutation` | testquality, cpptools |
| `review`, `schema`, `tiers` | protocol, reviewfocus, review_coverage, simplify |
| `prgate`, `prreview`, `diffs` | prgate, pr_review, delta |
| `report` | handoff, review_coverage; delegate for `--estimate` |
| `decisions`, and the refusals for a held or superseded assignment in `runs`, `verdicts`, `report` and `wt.py join` | govern_steer |
| `view/` and `govern.py` | govern_view, govern_flow, govern_live, govern_steer |
| `wt.py` | worktree |

## Rules

- No internal names. Keep your own private patterns in `~/.config/concord/scrub.txt` (one regular expression per line) and run `bash tests/package_test.sh scrub` before you push.
- Standard-library Python 3.9+ and bash 3.2+; no new dependencies.
- Concord never commits to a branch. Maintainers review the diff and commit.
- A release raises `version` in `adapters/claude-code/.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json` together (the package check `hygiene/versions` requires them to agree); installed plugins keep their cached copy until the version changes.
- Rule budgets: the weekly `/concord:rules-review` keeps the rule files within their line budgets and retires rules that produced no change in a month.

## License

Contributions are accepted under the [MIT License](LICENSE).
