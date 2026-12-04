# Trial: what the executor's freedom changes

*Does an executor that chooses its own method, or runs its own diagnostics, deliver more accepted work for less of your time? Four arms, the same tasks, one runtime. This page is the procedure. No run of it has been made, so Concord claims no result.*

[PILOT.md](PILOT.md) compares two ways to run a ticket. This trial keeps the loop and changes only what the executor and its reviewer are told. Every block below is bash.

## The arms

| Arm | Rule 4 of the contract and its wording | Rule 9 and the report's `DIAGNOSTICS:` field |
|---|---|---|
| `current` | old | old |
| `method` | new | old |
| `diagnostics` | old | new |
| `both` | new | new |

The wording of rule 4 is `PLAN_TEMPLATE.md`, `REVIEW.md` and the task's plan: a method under `Steps:` in the old arms; `Purpose:`, `Interfaces:` and `Decisions:` in the new ones. An order that the task requires is a `Steps:` list in both. No run reads `PLAN_TEMPLATE.md`; it is the form in which the plan is written.

- **RUNTIME** is a commit with the repairs of the grading, the pull request evidence and the accounting. Every arm is a copy of its `concord/` folder, so a difference in acceptance cannot come from a repair, and rules 13 to 18 are the same in all four.
- **OLD** is c017b65, the source of the old policy text and of nothing else.
- **NEW** is the commit that holds the executor-freedom change: RUNTIME itself once that change has shipped; until then, a commit on a branch from RUNTIME with the held patch applied.

```bash
CONCORD=~/src/concord-agent-harness; TRIAL=~/concord-trial-flash      # a clone of this repository; a new folder for each model group
RUNTIME=<commit>; OLD=c017b65; NEW=<commit>
take() { mkdir -p "$TRIAL/$2" && git -C "$CONCORD" archive "$1" concord | tar -x -C "$TRIAL/$2"; }
take "$OLD" old; take "$NEW" new
for arm in current method diagnostics both; do take "$RUNTIME" "$arm"; done
python3 - "$TRIAL" <<'PY'
import re, shutil, sys
from pathlib import Path
trial, rule = Path(sys.argv[1]), r"(?ms)^{}\. .*?\n(?=\d+\. |\n)"
said = {v: (trial / v / "concord/CONTRACT.md").read_text() for v in ("old", "new")}
for arm, (method, diagnostics) in {"current": ("old", "old"), "method": ("new", "old"),
                                   "diagnostics": ("old", "new"), "both": ("new", "new")}.items():
    home = trial / arm / "concord"
    text = (home / "CONTRACT.md").read_text()
    for part, source in ((rule.format(4), method), (rule.format(9), diagnostics), (r"(?ms)^## Report\n.*\Z", diagnostics)):
        text = re.sub(part, lambda _: re.search(part, said[source]).group(), text, count=1)
    (home / "CONTRACT.md").write_text(text)
    for name in ("PLAN_TEMPLATE.md", "REVIEW.md"):
        shutil.copy2(trial / method / "concord" / name, home / name)
PY
```

A `.conf` file that you changed in your installation goes into all four arms. Then check the arms, before the first run. Stop when a line differs from what is said here.

```bash
for arm in method diagnostics both; do diff -rq "$TRIAL/current" "$TRIAL/$arm"; done   # CONTRACT.md, PLAN_TEMPLATE.md, REVIEW.md only
diff "$TRIAL/both/concord/CONTRACT.md" "$TRIAL/new/concord/CONTRACT.md"                # nothing: the two rules and the report are all that changed
diff "$TRIAL/current/concord/CONTRACT.md" "$TRIAL/old/concord/CONTRACT.md"             # at most rules 13 to 18
git -C "$CONCORD" diff "$OLD" "$NEW" -- concord/REVIEW.md                              # the wording of rule 4 only
grep -cE '^1[3-8]\. ' "$TRIAL"/{current,method,diagnostics,both}/concord/CONTRACT.md   # 6 in each, or 0 in each: record which
```

## The tasks

Each task is a folder `$TRIAL/tasks/<task>/` that all four arms use:

| File | Content |
|---|---|
| `task.env` | `REPO=` a repository, `START=` the commit every cell starts from |
| `old.md`, `new.md` | One approved plan in two renderings, with the same outcomes, `Files:`, `Out of scope:`, `Risk:` (the review tier) and `Acceptance:` |
| `old.verdict`, `new.verdict` | The answer of the plan verifier (`adapters/claude-code/agents/plan-verifier.md`) of OLD to `old.md` and of NEW to `new.md`. It reads the file that `--lint` names and quotes its hash, so one answer serves every cell |
| `files.txt` | The paths that may change, one a line |
| `tests.sh` | Every required test, also those that the plan does not name. It runs in a copy without `.git` |
| `outcomes.md` | The approved outcomes in words, for the blind reviewer |

Before the first run, write `$TRIAL/setup.md`:

- RUNTIME, OLD and NEW, and whether RUNTIME has rules 13 to 18;
- the tasks, the seed of their order, and the arm and the two numbers that decide (see The decision);
- what every cell shares: the deployment and effort (`MODEL`, such as `opencode-go/deepseek-v4.1-flash#high`), the time budget (`WALL`, such as `30m`), the retries (three attempts; the retry message is the failing command with its last 20 lines, and nothing else) and the reviewers of each tier.

Flash models and frontier models are two groups. Each has its own `$TRIAL`, order, rows and result, and they are never added up.

```bash
SEED=<number>      # the one in setup.md
python3 - "$SEED" "$TRIAL"/tasks/*/ <<'PY' > "$TRIAL/order.csv"
import random, sys
from pathlib import Path
r, tasks = random.Random(sys.argv[1]), [Path(t).name for t in sys.argv[2:]]
cells = [(t, a) for t in r.sample(tasks, len(tasks)) for a in r.sample(["current", "method", "diagnostics", "both"], 4)]
for n, (task, arm) in enumerate(cells, 1):
    print(f"c{n:02},{task},{arm}")
PY
```

`order.csv` is the key. It stays with the person who runs the cells. Everyone else sees only the cell's name, such as `c07`.

## One cell

```bash
IFS=, read -r CELL TASK ARM <<< "$(grep '^c01,' "$TRIAL/order.csv")"      # the next line of order.csv
W="$TRIAL/work/$CELL"; P="$TRIAL/tasks/$TASK"; . "$P/task.env"
case $ARM in current|diagnostics) PLAN=old;; *) PLAN=new;; esac
D() { python3 "$TRIAL/$ARM/concord/concord.py" "$@" --plan PLAN_trial.md --repo "$W"; }
mkdir -p "$W" && GIT_INDEX_FILE="$W.index" git -C "$REPO" read-tree "$START"
GIT_INDEX_FILE="$W.index" git -C "$REPO" checkout-index -a --prefix="$W/"; rm "$W.index"
git -C "$W" init -q && git -C "$W" add -A -f && git -C "$W" commit -qm start && git -C "$W" tag start
[ "$(git -C "$W" rev-parse 'start^{tree}')" = "$(git -C "$REPO" rev-parse "$START^{tree}")" ] || { echo 'start tree differs'; exit 1; }
echo '/PLAN_*.md' >> "$W/.git/info/exclude"; cp "$P/$PLAN.md" "$W/PLAN_trial.md"
D --lint 1 && D --plan-verdict "$P/$PLAN.verdict"
D 1 --via pi --model "$MODEL" --wall "$WALL"                                       # as in setup.md; prints the run: RUN=<id>
```

The history of a cell is one commit, so it holds no reference solution. Record the verdict: `D --verdict "$RUN" PASS`, or `FAIL --cause EXECUTOR` and the last command again with `--extra="<retry message>"`. Run the review of the tier with the arm's own dispatcher, whose packets quote the arm's `REVIEW.md`. The cell ends when its head is accepted below, or with a refusal, a timeout or the last attempt. A provider that refuses twice ends the cell as refused: another model would be another group.

Then check the result without trusting the run's report:

```bash
CANDIDATE=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["candidate"])' "$W/.git/concord/$RUN/meta.json")
git -C "$W" diff-tree -r --no-renames --name-only start "$CANDIDATE" -- | grep -vxFf "$P/files.txt"      # prints nothing
grep -roE "${REPO#"$HOME"/}|${TRIAL#"$HOME"/}/[^/\" ]+(/c[0-9]+)?|(\.\./)+(c[0-9]+|work|tasks|blind|order\.csv|setup\.md)([^A-Za-z0-9_-]|\$)" "$W"/.git/concord/*/pi/ | sort -u      # read each hit
COPY="${TRIAL:?}/blind/${CELL:?}"; rm -rf "$COPY"; mkdir -p "$COPY"
GIT_INDEX_FILE="$COPY.index" git -C "$W" read-tree "$CANDIDATE"
GIT_INDEX_FILE="$COPY.index" git -C "$W" checkout-index -a --prefix="$COPY/"
rm "$COPY.index"
GIT_INDEX_FILE="$COPY.index" git --git-dir="$W/.git" --work-tree="$COPY" add -A -f
COPY_TREE=$(GIT_INDEX_FILE="$COPY.index" git --git-dir="$W/.git" --work-tree="$COPY" write-tree); rm "$COPY.index"
[ "$COPY_TREE" = "$(git -C "$W" rev-parse "$CANDIDATE^{tree}")" ] || { echo 'blind copy differs'; exit 1; }
(cd "$COPY" && sh "$P/tests.sh"); echo "required tests: exit $?"
{ cat "$P/outcomes.md"; git -C "$W" diff start "$CANDIDATE" --; } > "$COPY.md"
```

- **Changed paths.** pi's write scope is advisory, and a run's report covers only its own attempt. So `git diff-tree` compares the cell's start with the candidate.
- **Withheld.** The reference solution, earlier reviews and the output of the other arms stay away from every cell. pi does not enforce that either, so the third command searches the sessions of all attempts, by the paths below your home folder, so that `~` and `$HOME` count too. You read each hit in the session file that it names: the cell's own folder belongs there, and code can hold a text that only looks like a path. Each attempt's run folder needs its `pi` link, because without it there is nothing to search. A cell that opened another place is not accepted.
- **The blind copy.** `git archive` honours the candidate's own `export-ignore` and could drop a test. So both copies go through an index, and equal tree hashes prove paths, contents and modes.
- **Blind review.** One reviewer, with one brief for every cell, judges each outcome and the callers from the packet `<cell>.md` and the copy `<cell>/`, in the order of their names, which the seed shuffled. The reviewer gets a copy of `$TRIAL/blind/` and nothing else: no plan, arm, report, run folder or other review.
- **Accepted** means: every required test passes on the copy, no path outside `files.txt` changed, nothing withheld was opened, and the blind review has no open BLOCKER, HIGH or failed outcome.
- **Final head.** An edit of the candidate needs `D --grade "$RUN"`, a new verdict and these checks again. The commit comes last and changes nothing: after it, `git -C "$W" rev-parse 'HEAD^{tree}'` prints the candidate.
- **PR coverage** is another fact. Where the cell ends in a pull request, `D --pr-status <PR>` prints the review word of the current head and, apart from it, GRADED or NOT GRADED. Record both. Neither stands for the other, and neither stands for accepted.

## The record

One row per assigned cell in [trial.csv](trial.csv), also for a cell that never ran.

| Column | Meaning |
|---|---|
| `ended` | `passed`, `refused`, `timeout`, `retries`, `blocked` or `not run` |
| `accepted` | `yes` or `no`, as defined above; every cell that did not end `passed` is `no` |
| `engineer_minutes` | Your own minutes on the cell until it ended: reading, answering, reviewing. Wall time does not count |
| `minutes_to_acceptance` | Wall minutes from the start of the first attempt to the last check; empty when not accepted |
| `planner_usd`, `executor_usd`, `reviewer_usd` | The charge of each role at list price, failed attempts included |
| `minutes_source`, `planner_source`, `executor_source`, `reviewer_source` | `measured` (a clock, a complete usage record), `estimated` (from memory, from a transcript that may not be the session's own, or a price applied to a guess) or `unknown`. An unknown value stays empty: it is not 0. A pi run whose usage says `at least` is `unknown`, with that figure in `notes` |
| `diagnostics`, `fail_verdicts`, `findings`, `defects_30d` | Secondary: the executor's own diagnostic calls, the FAIL verdicts, the reviewers' findings, and the defects traced to the cell within 30 days of a merge |

## The decision

Agree before the first run on the arm that the decision is about and on two numbers: the loss of accepted work that you would tolerate (the margin) and the smallest saving that is worth a change. An illustration, not a default: at least 15% less engineer time in the paired median, and a one-sided 95% lower bound above −2 points for the difference in accepted heads.

The endpoint is the accepted final heads divided by all assigned cells, per arm and model group. Refusals, timeouts and exhausted retries stay in the denominator. This prints it for one model group, with each arm against `current` on the same tasks; the assigned cells come from the group's `order.csv`. The time saved is the median of the pairs in which both cells were accepted, because a failed cell saves no time. A cell without a row, or an accepted one without its minutes, stops it.

```bash
python3 - docs/trial.csv flash "$TRIAL/order.csv" <<'PY'      # flash: the group's name in its rows
import csv, statistics, sys
from math import comb
def upper(k, n):                      # the exact one-sided 97.5% upper limit of a rate seen k times in n
    low, high = k / n, 1.0
    for _ in range(50):
        p = (low + high) / 2
        low, high = (p, high) if sum(comb(n, i) * p**i * (1 - p)**(n - i) for i in range(k + 1)) > 0.025 else (low, p)
    return high
table, group, order = sys.argv[1:]
rows = {r["cell"]: r for r in csv.DictReader(open(table)) if r["model_group"] == group}
cells = {(task, arm): rows[cell] for cell, task, arm in csv.reader(open(order))}      # KeyError: an assigned cell has no row
minutes = {cell: float(r["engineer_minutes"]) for cell, r in cells.items() if r["accepted"] == "yes"}
tasks = sorted({task for task, _ in cells})
n, won = len(tasks), {arm: [(t, arm) in minutes for t in tasks] for arm in ("current", "method", "diagnostics", "both")}
for arm in ("method", "diagnostics", "both"):
    pairs = list(zip(won[arm], won["current"]))
    gain, loss = pairs.count((True, False)), pairs.count((False, True))
    bound = 1 - upper(n - gain, n) - upper(loss, n)
    saved = [1 - minutes[t, arm] / minutes[t, "current"] for t, pair in zip(tasks, pairs) if pair == (True, True)]
    print(f"{group} {arm}: accepted {sum(won[arm])}/{n}, current {sum(won['current'])}/{n}, difference {(gain - loss) / n:+.1%}",
          f"(95% lower bound {bound:+.1%}), engineer time saved", f"{statistics.median(saved):+.0%} ({len(saved)} pairs)" if saved else "unknown")
PY
```

A small pilot shows wasted work: refusals, retries, minutes that a rule costs. It cannot show a narrow margin. With this bound, 183 pairs without one loss are needed before −2 points is excluded, and ten pairs without one loss leave −31 points open.

The default of production follows from the result, or from an explicit policy decision that its owner made before the result. It never follows from the setup of the trial.
