#!/bin/bash
# concord.py plans, dispatch and executors: hard-denied credential names stay out of an executor's environment; one
# fence-aware reading of phases, fields and acceptance commands (its variants are tables in layer1_test.py); --lint; the
# plan read and the verdict file; one path grammar; OpenCode's edit rules follow the write policy; --estimate reports a
# cycle and a wait on no phase; --mutate grades the recorded candidate under the grading rules.
# No network: fake qwen and opencode executors.
# Run: bash ~/.claude/concord/tests/plan_dispatch_test.sh   (exit 0 = all passed).
. "$(dirname "$0")/lib.sh"; fixture
mkdir "$T/tmp"
printf '#!/bin/sh\nexit 0\n' > "$T/bin/opencode"; chmod +x "$T/bin/opencode"
export CONCORD_NO_SANDBOX=1
# newrepo PLAN_TEXT: a fresh repository with a.py, b.py and PLAN_T.md holding PLAN_TEXT (printf format). The committed
# repository is made on the first call and kept as $T/tpl before anything else touches it; later calls copy that to the
# same path.
newrepo(){ rm -rf "$R"
  if [ -d "$T/tpl" ]; then cp -Rp "$T/tpl" "$R" || setup_failed "copy of $T/tpl"
  else mkdir -p "$R"; ( cd "$R" && git init -q
    printf 'x = 1\n' > a.py; printf 'y = 2\n' > b.py; printf '.claude/\n' > .gitignore; git add -A && git commit -qm init ) \
    && cp -Rp "$R" "$T/tpl" || setup_failed "newrepo"; fi
  printf "$1" > "$R/PLAN_T.md"; }
dry(){ $DP "${@:2}" 1 --plan PLAN_T.md --dry-run --repo "$R" --via "$1" --model fake/m > "$T/out.txt" 2>&1; }
run(){ FAKE_ACTIONS="$1" $DP 1 --plan PLAN_T.md --via qwen --model fake/m --no-baseline --repo "$R" > "$T/out.txt" 2>&1; }
acc(){ sed -n 's/^acceptance: //p' "$T/out.txt"; }
lint(){ $DP --lint "$1" --plan "${2:-PLAN_T.md}" --repo "$R" > "$T/out.txt" 2>&1; }
alint(){ sed -n 's/^ACCEPTANCE LINT: //p' "$T/out.txt"; }

echo "== hard-denied credential names stay out of an executor's environment"
newrepo '# Plan\n## Phase 1 - a\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n'
printf 'qwen.env = ANTHROPIC_* CLAUDE_CODE_OAUTH_TOKEN CLAUDECODE ZZ_KEEP\n' >> "$T/concord/executors.conf"
ANTHROPIC_API_KEY=zz CLAUDE_CODE_OAUTH_TOKEN=zz CLAUDECODE=1 ZZ_KEEP=1 dry qwen
N=$(sed -n 's/^environment names passed to the executor: //p' "$T/out.txt")
case " ${N//,/ } " in *" ZZ_KEEP "*) case "$N" in *ANTHROPIC*|*CLAUDE*) bad "an allow-list entry forwarded an Anthropic or Claude name: $N";;
  *) ok "an executors.conf allow-list entry cannot forward ANTHROPIC_*, CLAUDE_* or CLAUDECODE; other listed names pass";; esac;;
  *) bad "the listed name ZZ_KEEP did not pass: $N";; esac
cp -p "$SRC/executors.conf" "$T/concord/executors.conf"; fake_env

echo "== one fence-aware reading of phases, fields and acceptance commands"
newrepo '# Plan\n## Design\nA phase looks like this:\n```markdown\n## Phase 1 - example\nAcceptance:\n- `false`\n```\n## Phase 1 - real\nFiles: a.py\nAcceptance:\n- `true`\n'
dry qwen
[ "$(acc)" = "['true']" ] && ok "a phase heading inside a code fence is no phase: the real Phase 1 and its command are read" \
  || bad "fenced example phase heading: acceptance $(acc)"
newrepo '# Plan\n## Design\nA phase looks like this:\n```markdown\n## Phase 1 - example\n```\nDESIGN-AFTER-FENCE\n## Phase 1 - real\nFiles: a.py\nAcceptance:\n- `grep -q z a.py`\n'
approve PLAN_T.md "$R"
run 'echo z >> a.py'; $DP --review "$(rid)" --packet --repo "$R" > "$T/out.txt" 2>&1
PK=$(pkt)
[ -f "$PK" ] && grep -qF "DESIGN-AFTER-FENCE" "$PK" && ok "a phase heading inside a code fence does not end the Design block of a review packet" \
  || { bad "the Design block stopped at a fenced phase heading ($PK)"; tail -2 "$T/out.txt"; }
newrepo '# Plan\n## Phase 1 - real\nFiles: a.py\nAcceptance:\n- `true`\n  It needs `PYTHONPATH=src` set.\n- `grep -q x a.py` (fails until `parse()` exists)\n'
lint 1
grep -q '^ACCEPTANCE LINT: not run.*PYTHONPATH=src' "$T/out.txt" && grep -q '^ACCEPTANCE LINT: not run.*parse()' "$T/out.txt" \
  && ok "--lint names each span that does not run (a continuation line, a parenthesised note)" \
  || { bad "lint of prose spans"; grep LINT "$T/out.txt"; }
newrepo '# Plan\n## Phase 1 - a\nFiles: a.py\nAcceptance:\n- `true`\nAcceptance:\n- `false`\n## Phase 2 - b\nFiles: b.py\nAcceptance:\n- `true`\n## Phase 2 - b again\nFiles: b.py\nAcceptance:\n- `true`\n'
lint 1
grep -q '^PLAN LINT: .*phase 2.*2 ' "$T/out.txt" && grep -q '^PLAN LINT: .*phase 1.*Acceptance' "$T/out.txt" \
  && ok "--lint reports a duplicate phase and a duplicate field" || { bad "duplicates not linted"; grep LINT "$T/out.txt"; }

echo "== --lint: acceptance commands that cannot tell, files nobody made, the Cases file"
newrepo ''; mkdir -p "$R/tests"; printf 'exit 0\n' > "$R/tests/exists.sh"
cat > "$R/PLAN_T.md" <<'P'
# Plan
## Phase 2 - dirty
Files: a.py, tests/new.sh
Acceptance:
- `grep -c x f | grep -qx 0`
- `grep -vc x f | grep -qx 0`
- `test "$(wc -l < f)" = 7`
- bash tests/x.sh
- `bash tests/nothere.sh`
- `grep -c x concord/nothere.md | grep -qx 0`
- `bash tests/nothere.sh` (again)
## Phase 3 - clean
Files: a.py, tests/missing_in_files.sh, tests/
Acceptance: all of these pass
- `pytest -q`
- `test "$(wc -l < f)" -eq 7`
- `bash tests/exists.sh`
- `bash ./tests/exists.sh`
- `python3 -B -I -c "print(1)"`
- `grep -c x f | wc -l | grep -qx 0`
- `ls tests/*.sh`
- `test -f /dev/null`
- `bash tests/missing_in_files.sh`
- `bash tests/new.sh`
- `bash tests/exists.sh >/dev/null 2>&1` `sed -n 's/^x//p' f`
- `VAR=docs/none bash tests/exists.sh` `pytest concord/x.py::test_y` `python3 -c "open('docs/none.md')"`
- `bash tests/exists.sh && true`
  continuation line without backticks, tests/zzz.sh
## Phase 4 - none
Files: a.py
Out of scope: nothing
## Phase 5 - inline
Files: a.py
Acceptance: `grep -c x f | grep -qx 0`
P
lint 5; I5=$(alint); C0=$(calls); lint 2; RC=$?; alint > "$T/got.txt"
printf '%s\n' 'vacuous on empty input: grep -c x f | grep -qx 0' 'vacuous on empty input: grep -vc x f | grep -qx 0' \
  'string compare of wc output: test "$(wc -l < f)" = 7' 'not run (no backticks): bash tests/x.sh' \
  'names a missing file outside Files: tests/nothere.sh' 'vacuous on empty input: grep -c x concord/nothere.md | grep -qx 0' \
  'names a missing file outside Files: concord/nothere.md' > "$T/want.txt"
[ $RC -eq 0 ] && [ "$(calls)" = "$C0" ] && diff -u "$T/want.txt" "$T/got.txt" > "$T/diff.txt" && line "PLAN LINT" 'Tests:' && [ "$I5" = "$(head -1 "$T/want.txt")" ] \
  && ok "--lint calls no model and prints seven acceptance lint lines (plan order, two rules per command, one line per missing path) and the missing Tests: line; an inline Acceptance: is linted too" \
  || { bad "lint lines rc=$RC, inline '$I5'"; cat "$T/diff.txt"; }
lint 3; RC=$?; N3=$(alint); lint 4; RC2=$?
[ $RC -eq 0 ] && [ $RC2 -eq 0 ] && [ -z "$N3" ] && [ -z "$(alint)" ] \
  && ok "no acceptance lint line for a clean block (Files entry/dir, ./ path, globs, redirections, VAR=, ::, sed, -c code, wc pipe, continuation) or a phase without Acceptance" \
  || { bad "clean block rc=$RC/$RC2"; printf '%s\n' "$N3"; alint; }
newrepo '# Plan: Porting the parser\n## Phase 1 - p1\nFiles: a.py\nAcceptance:\n- `grep -q 2 a.py`\n'; lint 1; P5=$(alint | grep -c "differential oracle")
newrepo '# Plan: Porting the parser\n### Phase 1 - p1\nFiles: a.py\nAcceptance:\n- `grep -qx "mismatches: 0" a.py`\n'; lint 1
[ "$P5" = 1 ] && ! alint | grep -q "differential oracle" && ok "a port plan is linted for a missing mismatch oracle; one that has it (### phases) is not" \
  || { bad "port lint: $P5 without the oracle"; alint; }
newrepo '# Plan\nTests: +1/-0 lines, net <= +1\n## Phase 1 - p1\nExecutor: deepseek-flash\nFiles: a.py, my cases.md\nAcceptance:\n- `grep -q 2 a.py`\n## Phase 2 - p2\nExecutor: planner\nFiles: my cases.md\nAcceptance:\n- `true`\n'
printf 'Cases: `my cases.md`\n' > "$T/concord/repo-notes/repo.md"; printf 'case 1\n' > "$R/my cases.md"
lint 2; cp "$T/out.txt" "$T/out2.txt"; lint 1
line "PLAN LINT: phase 1" "my cases.md" && ! line "PLAN LINT" 'Tests:' && ! line "PLAN LINT: phase 2" "my cases.md" "$T/out2.txt" \
  && ok "an executor phase that lists the Cases file (a backticked path with a space) is linted; a planner phase may list it" \
  || { bad "Cases lint"; grep LINT "$T/out.txt" "$T/out2.txt"; }
printf '# repo\n## Observations\n- Cases: `my cases.md` (source: an earlier ticket, at abc1234)\n' > "$T/concord/repo-notes/repo.md"; lint 1
! line "PLAN LINT: phase 1" "my cases.md" \
  && ok "the same Cases line under ## Observations names no Cases file: an observation sets no configuration" \
  || { bad "Cases line under Observations"; grep LINT "$T/out.txt"; }
rm -f "$T/concord/repo-notes/repo.md"
# the method is the executor's, cheap or not: no phase is asked for Steps:, and an older models.conf `frontier =` line
# is still read without a warning
cp "$T/concord/models.conf" "$T/models.keep"; printf 'frontier = opus\n' >> "$T/concord/models.conf"
newrepo '# Plan\n## Phase 1 - a\nExecutor: deepseek-flash\nFiles: a.py\nAcceptance:\n- `grep -q 2 a.py`\n## Phase 2 - b\nExecutor: opus\nFiles: a.py\nAcceptance:\n- `grep -q 2 a.py`\n'
lint 2; cp "$T/out.txt" "$T/out2.txt"; lint 1; $DP --models > "$T/models.txt" 2>&1
! grep -q "Steps" "$T/out.txt" "$T/out2.txt" && ! grep -q "malformed" "$T/models.txt" && grep -q "deepseek-flash" "$T/models.txt" \
  && ok "lint asks no phase for Steps:, whatever its executor, and a frontier = line draws no warning" \
  || { bad "Steps lint"; grep -e LINT -e malformed "$T/out.txt" "$T/out2.txt"; }
cp "$T/models.keep" "$T/concord/models.conf"
# the test budget: a Tests: estimate above half of Size: is linted
newrepo '# Plan\nSize: ~100 lines\nTests: +60/-0 lines\n## Phase 1 - a\nExecutor: planner\nFiles: a.py\nAcceptance:\n- `grep -q 2 a.py`\n'
lint 1; cp "$T/out.txt" "$T/out2.txt"
newrepo '# Plan\nSize: ~100 lines\nTests: +40/-0 lines\n## Phase 1 - a\nExecutor: planner\nFiles: a.py\nAcceptance:\n- `grep -q 2 a.py`\n'
lint 1
line "PLAN LINT: Tests: +60" "half of Size" "$T/out2.txt" && ! line "PLAN LINT: Tests: +" "half" \
  && ok "lint flags Tests: +60 against Size: ~100 and lets +40 pass" \
  || { bad "test budget lint"; grep LINT "$T/out.txt" "$T/out2.txt"; }

echo "== an acceptance check that requires an unchanged copy of a file a phase changes"
# conflicts FILES1 CHECK2 [PHASE] [CHECK1]: a fresh repository with a tracked tests/t.py and a two-phase plan (phase 1
# changes FILES1 and runs CHECK1, phase 2 changes a.py and runs CHECK2); --lint PHASE (default 2); its ACCEPTANCE
# CONFLICT lines. The ticket's changes stay uncommitted, so `git diff --quiet HEAD -- tests/` fails on correct work
# once phase 1 has changed the tracked tests/t.py (django-12708, django-12713, sphinx-7590 in the benchmark).
conflicts(){ newrepo ''
  mkdir -p "$R/tests" && printf 'pass\n' > "$R/tests/t.py" && git -C "$R" add -A && git -C "$R" commit -qm t || setup_failed "tests/t.py"
  printf '# Plan\n## Phase 1 - tests\nExecutor: planner\nFiles: %s\nAcceptance:\n- `%s`\n## Phase 2 - fix\nFiles: a.py\nAcceptance:\n- `%s` (characterization)\n' \
    "$1" "${4:-true}" "$2" > "$R/PLAN_T.md"
  lint "${3:-2}"; sed -n 's/^ACCEPTANCE CONFLICT: //p' "$T/out.txt"; }
C1=$(conflicts tests/t.py 'git diff --quiet HEAD -- tests/'); RC=$?
C2=$(conflicts 'tests/, tests/test_new.py' 'git diff --quiet HEAD -- tests/')
C3=$(conflicts tests/t.py 'git diff --quiet HEAD -- tests/other/ b.py')
[ "$(printf '%s\n' "$C1" | wc -l | tr -d ' ')" = 1 ] && case "$C1" in "phase 2: \`git diff --quiet HEAD -- tests/\`"*"tests/t.py (phase 1)"*) true;; *) false;; esac \
  && [ -z "$C2" ] && [ -z "$C3" ] \
  && ok "--lint names a check needing tests/ unchanged after phase 1 changes the tracked tests/t.py; not one where phase 1 only adds files or the check covers other paths" \
  || bad "conflict lines: tracked '$C1', new files only '$C2', other paths '$C3'"
C4=$(conflicts tests/test_new.py 'git diff --exit-code HEAD -- a.py')
C5=$(conflicts tests/test_new.py 'git diff --quiet HEAD')
C6=$(conflicts tests/t.py 'git diff --quiet -- tests')
C7=$(conflicts tests/t.py 'test -f a.py && git diff --quiet HEAD -- tests/ && echo same')
case "$C4|$C5|$C6|$C7" in *"a.py (phase 2)"*"|"*"a.py (phase 2)"*"|"*"tests/t.py (phase 1)"*"|"*"tests/t.py (phase 1)"*) ok "the phase's own Files count, a whole-tree check, a check against the index and a check inside an && chain too";;
  *) bad "own phase '$C4', whole tree '$C5', index '$C6', && chain '$C7'";; esac
N=""; for chk in '! git diff --quiet HEAD -- tests/' 'git diff --quiet HEAD~1 -- tests/' 'git diff --quiet HEAD -- tests/ || true' \
  'git diff --quiet HEAD -- tests/ && echo same || echo changed' \
  'git diff --cached --quiet -- tests/' 'git diff --quiet HEAD -- ":(exclude)tests/t.py"' 'git diff HEAD -- tests/'; do
  N="$N$(conflicts tests/t.py "$chk")"; done
L1=$(conflicts tests/test_new.py true 1 'git diff --quiet HEAD -- a.py')
[ -z "$N" ] && [ -z "$L1" ] \
  && ok "no conflict for a negated, guarded, index-only or other-revision check, pathspec magic, a plain git diff, or a file only a later phase changes" \
  || bad "false conflicts: '$N' (phase 1 before phase 2 changes a.py: '$L1')"
conflicts tests/t.py 'git diff --quiet HEAD -- tests/' > /dev/null; $DP --lint 1 --plan PLAN_T.md --repo "$R" > "$T/lint1.txt" 2>&1
printf 'VERDICT: APPROVE\nPLAN-HASH: %s\n' "$(vhash "$R/PLAN_T.md")" > "$T/v.txt"
$DP --plan-verdict "$T/v.txt" --plan PLAN_T.md --repo "$R" > "$T/out.txt" 2>&1; R1=$?
$DP --begin 1 --label planner --plan PLAN_T.md --repo "$R" > "$T/out2.txt" 2>&1; R2=$?
[ $R1 -eq 2 ] && has "tests/t.py (phase 1)" && [ $R2 -eq 11 ] \
  && ok "--plan-verdict records no APPROVE of a plan with an acceptance conflict (exit 2, naming it; --begin exit 11)" \
  || { bad "--plan-verdict of a conflicting plan: rc $R1, then --begin $R2"; tail -3 "$T/out.txt"; [ $R2 -eq 0 ] && $DP --abort last --repo "$R" > /dev/null 2>&1; }

echo "== the ticket record reaches the executor and the reviewer whole; --lint asks for it"
# The ticket stands in a fence, as the template asks, with a heading and a fence of its own, and is longer than a
# packet's code cap (60,000 characters): the record still carries the text under that heading and the owner's answers.
FILL=$(printf 'filler %.0s' $(seq 9000))
TICKET='# Plan\n## Ticket\n````text\nTICKET-WORDS: the header shows the current year.\n## Acceptance criteria\n- ACCEPT-WORDS: four digits.\n```\nyear()\n```\n'"$FILL"'\n````\n## Settled\n- Q1 which clock? Owner: UTC.\n## Defaults taken\n- Q2 cache the year? Alternatives: yes | no. Evidence: none. Default: no.\n  Source: planner default\n'
newrepo "$TICKET"'## Design\n- DESIGN-WORDS\n## Phase 1 - a\nFiles: a.py\nAcceptance:\n- `grep -q z a.py`\n'
lint 1; L1=$(grep -c '^PLAN LINT: .*Ticket\|^PLAN LINT: .*Source:' "$T/out.txt")
approve PLAN_T.md "$R"; dry qwen; PROMPT=$(sed -n 's/^prompt: //p' "$T/out.txt")
grep -q 'TICKET-WORDS' "$PROMPT" && grep -q 'ACCEPT-WORDS' "$PROMPT" && grep -q 'Owner: UTC' "$PROMPT" \
  && grep -q 'Source: planner default' "$PROMPT" && grep -q 'STATUS: BLOCKED' "$PROMPT" \
  && ok "the executor's task holds the approved ticket record (the fenced ticket with its own heading, owner answers, defaults with their source) and how to raise a conflict" \
  || bad "the executor's task lacks the ticket record ($PROMPT)"
run 'echo z >> a.py'; $DP --review "$(rid)" --packet --repo "$R" > "$T/out.txt" 2>&1; PK=$(pkt)
[ -f "$PK" ] && grep -q 'ACCEPT-WORDS' "$PK" && grep -q 'Owner: UTC' "$PK" && grep -q 'no owner authority' "$PK" \
  && grep -q 'DESIGN-WORDS' "$PK" && ! grep -q 'the change must follow it' "$PK" \
  && ok "the review packet holds the whole ticket record as the first authority, the owner's answers after a long ticket included, and the design no longer binds above it" \
  || { bad "review packet ticket record ($PK)"; tail -2 "$T/out.txt"; }
newrepo '# Plan\n## Ticket\nTICKET-WORDS\n## Acceptance criteria\n- ACCEPT-WORDS\n## Settled\n- none\n## Phase 1 - a\nFiles: a.py\nAcceptance:\n- `grep -q z a.py`\n'
lint 1; BARE=$(grep '^PLAN LINT: .*Ticket' "$T/out.txt")
newrepo '# Plan\n## Defaults taken\n- Q2 cache the year? Default: no.\n## Phase 1 - a\nFiles: a.py\nAcceptance:\n- `grep -q z a.py`\n'
lint 1
[ "$L1" = 0 ] && line "PLAN LINT" '## Ticket' && line "PLAN LINT" 'Q2 cache the year' \
  && grep -qF 'fence' <<< "$BARE" && grep -qF '## Acceptance criteria' <<< "$BARE" \
  && ok "--lint names a plan with no ## Ticket, a ticket outside a fence with the heading that ends its copy, and a default with no Source:; a fenced ticket and a full record draw none of these" \
  || { bad "ticket lint: $L1 lines for the full record; bare ticket: '$BARE'"; grep LINT "$T/out.txt"; }
unit "a fenced ticket's own headings are no plan sections: a Test plan table inside it names no grading file" <<'PY'
from concordlib.plan import test_plan_files
plan = ("# Plan\n## Ticket\n```text\n## Test plan\n| Case | Home |\n|---|---|\n| x | ticket.py |\n```\n"
        "## Test plan\n| Behavior | Existing tests | Action | Home |\n|---|---|---|---|\n| t | none | ADD | tests/test_a.py |\n")
assert test_plan_files(plan) == ["tests/test_a.py"], test_plan_files(plan)
PY
unit "a PR packet that cuts a long plan says where the whole text is" "$T" <<'PY'
from pathlib import Path
from concordlib.prgate import pr_plan_texts
root = Path(sys.argv[1]) / "pr-plan-root"
(root / "r1").mkdir(parents=True)
snap = root / "r1" / "plan.snapshot.md"
snap.write_text("# Plan\n## Ticket\n```text\n" + "filler " * 9000 + "\n```\n## Settled\n- Q1 which clock? Owner: UTC.\n")
out = pr_plan_texts(root, [{"plan": "PLAN_T.md", "run_id": "r1"}])
assert "Owner: UTC" not in out and f"the whole text: {snap}" in out, out[-400:]
PY

echo "== the plan read and the verdict file"
newrepo '# Plan\n## Phase 1 - a\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n'
approve PLAN_T.md "$R"; HV=$(vhash "$R/PLAN_T.md"); PR="$R/.git/concord/plan-reads/$HV.md"
I1=$(ls -i "$PR" | awk '{print $1}'); $DP --lint 1 --plan PLAN_T.md --repo "$R" > /dev/null 2>&1; I2=$(ls -i "$PR" | awk '{print $1}')
[ -n "$I1" ] && [ "$I1" != "$I2" ] && ok "--lint replaces the plan read whole (a new file renamed over it), never rewrites it in place" \
  || bad "plan read rewritten in place (inode $I1 -> $I2)"
rm -f "$PR"; $DP --begin 1 --label implementer --plan PLAN_T.md --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 11 ] && has "$HV" && ok "an approved revision whose plan read is gone opens nothing (--begin exit 11, naming the read)" \
  || { bad "missing plan read: --begin rc=$RC"; tail -2 "$T/out.txt"; [ $RC -eq 0 ] && $DP --abort last --repo "$R" > /dev/null 2>&1; }
newrepo '# Plan\n## Phase 1 - a\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n'
approve PLAN_T.md "$R"; HV=$(vhash "$R/PLAN_T.md")
printf '## Phase 3 - unapproved\nFiles: b.py\nAcceptance:\n- `true`\n' >> "$R/PLAN_T.md"; rm -f "$R/.git/concord/plan-reads/$HV.md"
$DP --phases --plan PLAN_T.md --repo "$R" > "$T/out.txt" 2>&1
! has "phase 3" && ok "a revision whose plan read is gone never takes the unapproved text on disk (--phases lists no phase 3)" \
  || { bad "--phases read the unapproved text"; cat "$T/out.txt"; }
newrepo '# Plan\n## Phase 1 - a\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n'
$DP --lint 1 --plan PLAN_T.md --repo "$R" > /dev/null 2>&1; HV=$(vhash "$R/PLAN_T.md")
printf 'VERDICT: APPROVE\nPLAN-HASH: %s\nquoted from an earlier answer:\nVERDICT: REVISE\n' "$HV" > "$T/v.txt"
$DP --plan-verdict "$T/v.txt" --plan PLAN_T.md --repo "$R" > "$T/out.txt" 2>&1; R1=$?
printf 'VERDICT: APPROVE\nPLAN-HASH: %s\nPLAN-HASH: 0123456789abcdef\n' "$HV" > "$T/v.txt"
$DP --plan-verdict "$T/v.txt" --plan PLAN_T.md --repo "$R" > "$T/out.txt" 2>&1; R2=$?
$DP --begin 1 --label implementer --plan PLAN_T.md --repo "$R" > "$T/out.txt" 2>&1; R3=$?
[ $R1 -eq 2 ] && [ $R2 -eq 2 ] && [ $R3 -eq 11 ] && ok "a verdict file with two VERDICT lines or two PLAN-HASH lines records nothing (exit 2; --begin exit 11)" \
  || { bad "verdict file lines: rc $R1 $R2, then --begin $R3"; [ $R3 -eq 0 ] && $DP --abort last --repo "$R" > /dev/null 2>&1; }

echo "== one path grammar"
newrepo '# Plan\n## Phase 1 - a\nFiles: a/*.py\nAcceptance:\n- `grep -q y a/sub/b.py`\n'
mkdir -p "$R/a/sub" && printf 'b = 1\n' > "$R/a/sub/b.py" && git -C "$R" add -A && git -C "$R" commit -qm sub
approve PLAN_T.md "$R"
run 'echo y >> a/sub/b.py'; RUN="$R/.git/concord/$(rid)"
$DP --restore "$(rid)" --repo "$R" > "$T/rs.txt" 2>&1
! grep -q '^REJECTED' "$T/out.txt" && [ "$(mj "$RUN/meta.json" 'm.get("backed_up")')" = "['a/sub/b.py']" ] && [ "$(cat "$R/a/sub/b.py")" = "b = 1" ] \
  && ok "a file that Files: a/*.py scopes (a/sub/b.py) is backed up and --restore puts it back" \
  || { bad "a/*.py backup: backed_up $(mj "$RUN/meta.json" 'm.get("backed_up")')"; cat "$T/rs.txt"; }
newrepo '# Plan\n## Test plan\n| Behavior | Existing tests | Action | Home |\n|---|---|---|---|\n| t | none | ADD | tests/test_a.py |\n\n## Phase 1 - a\nExecutor: planner\nFiles: tests/*.txt\nAcceptance:\n- `true`\n'
mkdir -p "$R/tests" && printf 'pass\n' > "$R/tests/test_a.py" && git -C "$R" add -A && git -C "$R" commit -qm t
approve PLAN_T.md "$R"
$DP --begin 1 --label planner --plan PLAN_T.md --no-baseline --repo "$R" > "$T/out.txt" 2>&1; B=$(bid)
echo 'assert True' >> "$R/tests/test_a.py"; $DP --end "$B" --repo "$R" > "$T/out.txt" 2>&1
[ -n "$B" ] && ! grep -q '^REJECTED' "$T/out.txt" && [ "$(mj "$R/.git/concord/$B/meta.json" 'm.get("grading_files")')" = "['tests/test_a.py']" ] \
  && ok "a Test plan Home outside Files: tests/*.txt stays a grading file (membership, not lock overlap), so the planner may write it" \
  || { bad "grading file dropped by overlap"; grep -E '^(REJECTED|OUT OF)' "$T/out.txt"; }

echo "== OpenCode's edit rules follow the write policy"
perm(){ sed -n 's/^opencode permission: //p' "$T/out.txt" | python3 -I -c "import json,sys; e=json.load(sys.stdin)['permission'].get('edit'); print(eval(sys.argv[1], {'e': e}))" "$1" 2>&1; }
newrepo '# Plan\n## Phase 1 - a\nAcceptance:\n- `true`\n'
dry opencode
[ "$(perm 'isinstance(e, dict) and e.get("*") == "deny" and set(e.values()) == {"deny"}')" = "True" ] \
  && ok "a phase with no Files: denies every edit explicitly" || bad "empty scope edit rule: $(perm 'e')"
newrepo '# Plan\n## Test plan\n| Behavior | Existing tests | Action | Home |\n|---|---|---|---|\n| t | none | ADD | tests/test_a.py |\n\n## Phase 1 - a\nFiles: a.py, newdir/\nFollow-through: *.md, tests/**\nAcceptance:\n- `true`\n'
dry opencode
[ "$(perm '(e.get("PLAN_T.md"), e.get("tests/test_a.py"), list(e)[-1] in ("PLAN_T.md", "tests/test_a.py") or str(list(e)[-1]).endswith(("PLAN_T.md", "tests/test_a.py")))')" = "('deny', 'deny', True)" ] \
  && ok "the plan and the grading files are denied after the allowed patterns that cover them" || bad "plan/grader edit rules: $(perm 'e')"
[ "$(perm '"newdir/*" in e and e["newdir/*"] == "allow"')" = "True" ] && ok "a declared directory that does not exist yet gets its child pattern" \
  || bad "declared directory children: $(perm 'e')"

echo "== --estimate reports a cycle and a wait on no phase"
newrepo '# Plan\nTier: S\n## Phase 1 - a\nExecutor: deepseek-flash\nSize: ~100 lines\nAfter: 2 (needs b)\nFiles: a.py\nAcceptance:\n- `true`\n## Phase 2 - b\nExecutor: deepseek-flash\nSize: ~100 lines\nAfter: 1 (needs a), 7 (needs g)\nFiles: b.py\nAcceptance:\n- `true`\n'
$DP --estimate --plan PLAN_T.md --repo "$R" > "$T/out.txt" 2>&1
grep -q '^ESTIMATE LINT: .*cycle' "$T/out.txt" && grep -q '^ESTIMATE LINT: .*Phase 7' "$T/out.txt" \
  && ok "--estimate names an After: cycle and a wait on a phase the plan does not have" || { bad "estimate lint"; grep LINT "$T/out.txt"; }

echo "== --mutate grades the recorded candidate under the grading rules"
newrepo '# Plan\n## Phase 1 - a\nExecutor: deepseek-flash\nFiles: lib.py\nAcceptance:\n- `python3 -c "import lib; assert lib.f(1) == 2"`\n'
approve PLAN_T.md "$R"
run 'printf "def f(x):\n    return x + 1\n" > lib.py'; MR=$(rid)
printf 'raise SystemExit(3)\n' > "$R/lib.py"
TMPDIR="$T/tmp" $DP --mutate "$MR" --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && has "MUTATION $MR:" && [ "$(cat "$R/lib.py")" = "raise SystemExit(3)" ] && [ -z "$(ls -A "$T/tmp" | grep -v '^xcrun_db')" ] \
  && ok "the mutants come from the graded candidate, not from the checkout's later edit; the live file is untouched" \
  || { bad "mutate after a later edit rc=$RC"; head -4 "$T/out.txt"; }
newrepo '# Plan\n## Phase 1 - a\nExecutor: deepseek-flash\nFiles: lib.py\nAcceptance:\n- `python3 -c "import lib; assert lib.f(1) == 99"` (fails until Phase 2)\n'
approve PLAN_T.md "$R"
run 'printf "def f(x):\n    return x + 1\n" > lib.py'; MR=$(rid)
TMPDIR="$T/tmp" $DP --mutate "$MR" --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && has "MUTATION $MR:" && ! has "unmutated copy" && ok "an expected-red command that fails on the candidate is its expected result, not a setup failure" \
  || { bad "expected-red setup rc=$RC"; head -4 "$T/out.txt"; }
# g's mutants (line 4) meet a check that exits 127, f's (line 2) one that ends by a signal, as a crash would
newrepo '# Plan\n## Phase 1 - a\nExecutor: deepseek-flash\nFiles: lib.py\nAcceptance:\n- `python3 -c "import lib, sys; sys.exit(0 if lib.g(1) == 3 else 127)"`\n- `python3 -c "import lib, os, signal; lib.f(1) == 2 or os.kill(os.getpid(), signal.SIGTERM)"`\n'
approve PLAN_T.md "$R"
run 'printf "def f(x):\n    return x + 1\ndef g(x):\n    return x + 2\n" > lib.py'; MR=$(rid)
TMPDIR="$T/tmp" $DP --mutate "$MR" --repo "$R" > "$T/out.txt" 2>&1; RC=$?
G=$(mj "$R/.git/concord/$MR/meta.json" '[sorted({r["result"] for r in m["mutation"]["sampled"] if r["line"] == n} - {"survived"}) for n in (2, 4)]')
[ $RC -eq 0 ] && [ "$G" = "[['killed'], ['invalid']]" ] && ok "a mutant whose green check exits 127 is invalid; one whose green check ends by a signal is killed" \
  || { bad "tool error or signal: rc=$RC results by line (2, 4) = $G"; head -4 "$T/out.txt"; }

finish
