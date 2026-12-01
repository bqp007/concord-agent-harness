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

A suite runs on its own as `bash concord/tests/<name>_test.sh`; several suites can run at once. `prgate`, `papers`, `govern_live`, `govern_steer`, `worktree`, `delta` and `guards` also take section names as arguments to run a part (`--sections` lists them), the way `run_all.sh` splits them.

| The change touches | Run locally |
|---|---|
| Only docs, README, site/, examples/, assets/, CITATION, SECURITY or CONTRIBUTING | `bash tests/package_test.sh`, and `bash tests/demo_test.sh` when the README's demo, assets or examples changed |
| adapters/ (skills, agents, commands, hooks) or `install.sh` | package_test and harmony; pr_review too for skills |
| `govern.py` only | govern_view, govern_live, govern_steer, then package_test |
| one area of `concord.py` (below) | that area's suites, then package_test |
| shared machinery: `run_process`, the run state, meta and ledger formats, locks, the grading copy, `lib.sh`, `run_all.sh`, `wt.py`, or `concord/*.md` and `concord/*.conf` (read into prompts, packets and settings) | the full three checks |
| one suite file only | that suite, plus `bash tests/package_test.sh layout` when a suite is added or renamed |

Areas of `concord.py` and the suites that call them (from each suite's own commands; they overlap). 25 of the 27 suites approve plans (`approve` in `concord/tests/lib.sh`: `--lint`, `--plan-verdict`) and 24 start a run with `--via`, so a change to plan approval or to dispatch reaches most of them:

| Area | Suites |
|---|---|
| PR gate: `--review-pr`, `--pr-status`, PR packets and ledgers | delta, fixreview, handoff, lean, pr_review, prgate, protocol, review_coverage, reviewfocus, simplify |
| phase review: `--review`, packets, `--review-record` | acclint, delegate, delta, fixreview, gaps, guards, handoff, harmony, lean, papers, plan_dispatch, pr_review, prgate, protocol, review_coverage, reviewfocus, simplify |
| grading and verdicts: `--grade`, `--verdict`, acceptance | delegate, delta, gaps, govern_live, govern_steer, grading_state, guards, handoff, harmony, lean, papers, prgate, review_coverage, reviewfocus, run_lifecycle, sandbox, worktree |
| dispatch, executors, watchdog, sandbox | delegate, sandbox, plan_dispatch, run_lifecycle, papers, cpptools, and every suite that starts a run |
| plans: `--lint`, `--estimate`, plan parsing | acclint, cpptools, gaps, guards, harmony, plan_dispatch; `--estimate` also delegate, govern_steer, govern_view |
| mutation checks: `--mutate` | cpptools, harmony, lean, plan_dispatch, testquality |
| sessions and worktrees: `--begin`, `--end`, `wt.py`, locks | acclint, cpptools, delegate, gaps, govern_live, govern_steer, grading_state, guards, handoff, harmony, lean, papers, plan_dispatch, prgate, run_lifecycle, testquality, worktree, worktree_locks |
| governance: decisions, fences, `govern.py` | govern_live, govern_steer, govern_view |

## Rules

- No internal names. Keep your own private patterns in `~/.config/concord/scrub.txt` (one regular expression per line) and run `bash tests/package_test.sh scrub` before you push.
- Standard-library Python 3.9+ and bash 3.2+; no new dependencies.
- Concord never commits to a branch. Maintainers review the diff and commit.
- A release raises `version` in `adapters/claude-code/.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json` together (the layout check requires them to agree); installed plugins keep their cached copy until the version changes.
- Rule budgets: the weekly `/concord:rules-review` keeps the rule files within their line budgets and retires rules that produced no change in a month.

## License

Contributions are accepted under the [MIT License](LICENSE).
