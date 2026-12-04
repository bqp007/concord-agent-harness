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
5. Run the checks the change can break: `python3 scripts/ci_scope.py <changed path> ...` prints them, from the map at the top of that script (a module's suites, a suite file alone, package_test for docs and adapters). CI runs the same selection on every pull request, from the files it changes, and all three full checks on every push to main. Shared machinery (`base`, `records`, `store`, `tree`, `plan`, `gates`, `runs`, `lib.sh`, `run_all.sh`, `concord/*.md`, `concord/*.conf`), a suite that `run_all.sh` splits into parts, and any path the map does not name run all three. Run the full three yourself when the change crosses areas or you are unsure:

```bash
bash concord/tests/run_all.sh
bash tests/package_test.sh
bash tests/demo_test.sh
```

A suite runs on its own as `bash concord/tests/<name>_test.sh` (the tables of the plan and rule functions as `python3 concord/tests/layer1_test.py`); several can run at once. A suite with sections takes section names as arguments to run a part (`--sections` lists them), the way `run_all.sh` splits the longest ones.

## Rules

- No internal names. Keep your own private patterns in `~/.config/concord/scrub.txt` (one regular expression per line) and run `bash tests/package_test.sh scrub` before you push.
- Standard-library Python 3.9+ and bash 3.2+; no new dependencies.
- Concord never commits to a branch. Maintainers review the diff and commit.
- A release raises `version` in `adapters/claude-code/.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json` together (the package check `hygiene/versions` requires them to agree); installed plugins keep their cached copy until the version changes.
- Rule budgets: the weekly `/concord:rules-review` keeps the rule files within their line budgets and retires rules that produced no change in a month.

## License

Contributions are accepted under the [MIT License](LICENSE).
