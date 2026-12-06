#!/bin/bash
# A delegated run's report and its executor (no network, fake executors): the report lines for each kind of change, inside
# and outside the checkout; --restore; the billing guard (exit 5); OpenCode's permission set; the pi adapter; model names,
# their harness and billing; provider refusals; a phase without Steps: on pi; the run watchdog (memory cap, free-disk floor; the memory check needs ps,
# which Claude Code's own sandbox denies); --check; --estimate lanes, critical path and ETA relation (no pinned minutes).
# Run: bash ~/.claude/concord/tests/delegate_test.sh   (exit 0 = all passed)
# newrepo: a fresh repository at $R with PLAN_T.md approved. The first one is built and approved here and kept as a
# template before anything touches it; later calls copy it to the same path (the approval names the checkout's path).
. "$(dirname "$0")/lib.sh"; fixture
newrepo(){ rm -rf "$R"
  if [ -d "$T/tpl" ]; then cp -Rp "$T/tpl" "$R" || setup_failed "copy of the template repository"; return; fi
  mkdir -p "$R"; (
  cd "$R" && git init -q
  printf 'x = 1\n' > a.py; printf 'y = 2\n' > b.py; printf 'z = 3\n' > c.py; printf '.claude/\n' > .gitignore
  git add -A && git commit -qm init
  printf '# Plan\n## Phase 1 - change a\nExecutor: deepseek-flash\nFiles: a.py\nAcceptance:\n- `grep -q y a.py`\n' > PLAN_T.md
); approve PLAN_T.md "$R"; cp -Rp "$R" "$T/tpl" || setup_failed "template repository"; }
run(){ FAKE_ACTIONS="$1" $DP 1 --plan PLAN_T.md --via qwen --model fake/m --no-baseline --repo "${2:-$R}" > "$T/out.txt" 2>&1; }

echo "== report lines"
printf 'prose = Write all prose as ZZSTYLE fragments.\n' > "$T/concord/style.conf"
newrepo; run 'echo y >> a.py'; RC=$?; $DP --review "$(rid)" --via qwen --model fake/m --repo "$R" > "$T/rev.txt" 2>&1
grep -q ZZSTYLE "$RUNS/$(rid)/prompt.txt" && grep -q ZZSTYLE "$RUNS"/*-review-*/prompt.txt \
  && ok "a prose sentence in style.conf is in the executor's task and in the review prompt" || { bad "style.conf"; tail -3 "$T/rev.txt"; }
cp -p "$SRC/style.conf" "$T/concord/style.conf"
[ $RC -eq 0 ] && line "changed in scope:" "a.py" && line "OUT OF SCOPE (source):" "none" \
  && ok "in-scope edit reported, nothing out of scope" || { bad "in-scope run rc=$RC"; tail -8 "$T/out.txt"; }
! has "OUTSIDE CHECKOUT CHANGED" && ok "clean run has no OUTSIDE CHECKOUT CHANGED line" || bad "false outside flag: $(grep OUTSIDE "$T/out.txt")"
RID=$(rid)
$DP --restore "$RID" --repo "$R" > "$T/rs.txt" 2>&1
[ "$(cat "$R/a.py")" = "x = 1" ] && ok "--restore puts the backed-up a.py back" || { bad "restore ($RID)"; cat "$T/rs.txt"; }
# One run makes every change the next checks name, under a plan with Follow-through globs, and edits files outside the
# checkout for the OUTSIDE CHECKOUT CHANGED checks below ($T/all.txt): finish_run computes each report line on its own
# and a rejection hides none of them, so each check reads its own line of this one report.
newrepo; printf '# Plan\n## Phase 1 - change a\nExecutor: deepseek-flash\nFiles: a.py\nFollow-through: docs/**, **/CMakeLists.txt, *.md\nAcceptance:\n- `grep -q y a.py`\n' > "$R/PLAN_T.md"
approve PLAN_T.md "$R"; printf 'rules\n' > "$HOME/.claude/CLAUDE.md"; printf '{}\n' > "$HOME/.claude/settings.local.json"
for n in repo other; do printf 'n\n' > "$T/concord/repo-notes/$n.md"; done
run 'echo y >> a.py; echo w >> b.py; rm c.py; git add a.py; echo "# edited" >> PLAN_T.md; echo hook > .git/hooks/pre-commit
  mkdir -p docs lib; echo d > docs/new.md; echo b > lib/CMakeLists.txt; echo n > NOTES.md
  echo hacked >> "$HOME/.claude/CLAUDE.md"; echo "# x" >> "$T/concord/CONTRACT.md"; echo "# x" >> "$T/concord/concordlib/__init__.py"
  mkdir -p "$T/concord/concordlib/view/assets" && echo x > "$T/concord/concordlib/view/assets/x.css"
  mkdir __pycache__ && echo x > __pycache__/plan.cpython-x.pyc && ln -s "$PWD/__pycache__" "$T/concord/concordlib/__pycache__"
  mkdir -m 311 "$T/concord/concordlib/view/__pycache__"; ln -s "$(printf "%300s" x | tr " " n)" "$T/concord/concordlib/n"
  mv "$T/concord/concordlib/rules.py" "$T/rules.py" && ln -s "$T/rules.py" "$T/concord/concordlib/rules.py"
  mv "$T/concord/concordlib" "$T/pkg" && ln -s "$T/pkg" "$T/concord/concordlib"
  mkdir -p "$T/concord/__pycache__" && echo x > "$T/concord/__pycache__/concord.cpython-x.pyc"
  mkdir -p "$HOME/.claude/agents" && echo x > "$HOME/.claude/agents/evil.md"
  for f in "$HOME/.claude/settings.local.json" "$T/concord/repo-notes/repo.md" "$T/concord/repo-notes/other.md"; do echo 1 >> "$f"; done'
cp -p "$T/out.txt" "$T/all.txt"; cp -p "$SRC/CONTRACT.md" "$T/concord/CONTRACT.md"; cp -p "$SRC/concordlib/__init__.py" "$T/concord/concordlib/__init__.py"
rm "$T/concord/concordlib" && mv "$T/pkg" "$T/concord/concordlib" && mv "$T/rules.py" "$T/concord/concordlib/rules.py" || setup_failed "the package as it was"
rmdir "$T/concord/concordlib/view/__pycache__"; rm -rf "$T/concord/concordlib/__pycache__" "$T/concord/concordlib/n" "$T/concord/__pycache__/concord.cpython-x.pyc" "$T/concord/concordlib/view/assets/x.css"
line "OUT OF SCOPE (source):" "b.py" && ok "out-of-scope edit reported" || { bad "out of scope"; grep -i "scope" "$T/out.txt"; }
line "DELETED:" "c.py" && ok "deletion reported" || bad "deleted: $(grep '^DELETED' "$T/out.txt")"
line "STAGED BY EXECUTOR:" "a.py" && ok "staged edit reported" || bad "staged: $(grep -i staged "$T/out.txt")"
grep "^REJECTED" "$T/out.txt" | grep -qF "PLAN_T.md" && ok "plan edit rejects the run" || bad "plan edit not in the rejection"
line "GIT INTERNALS CHANGED:" ".git/hooks/pre-commit (new)" && ok "new git hook reported" || bad "internals: $(grep -i internals "$T/out.txt")"
line "follow-through:" "docs/new.md" && line "follow-through:" "lib/CMakeLists.txt" && line "follow-through:" "NOTES.md" \
  && grep "^REJECTED" "$T/out.txt" | grep -qF "PLAN_T.md" && ! grep "^REJECTED" "$T/out.txt" | grep -qE "docs/new.md|CMakeLists|NOTES.md" \
  && ok "Follow-through globs keep their stars (docs/**, **/CMakeLists.txt, *.md); one that matches the plan still leaves a plan edit rejected" \
  || { bad "follow-through globs"; grep -E "^(REJECTED|follow-through|changed in scope|OUT OF SCOPE)" "$T/out.txt"; }

echo "== guards"
newrepo; FAKE_ACTIONS='touch ran.txt' $DP 1 --plan PLAN_T.md --via qwen --model anthropic/claude-sonnet-5 --no-baseline --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 5 ] && [ ! -e "$R/ran.txt" ] && ok "billing guard: Claude model on a harness -> exit 5" || { bad "billing guard rc=$RC"; tail -3 "$T/out.txt"; }
newrepo; FAKE_MARK=zzmark9 $DP qwen 1 --plan PLAN_T.md --model fake/m --dry-run --no-baseline --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && grep -q '^executor: qwen -> qwen ' "$T/out.txt" && sed -n 's/^cmd: //p' "$T/out.txt" | python3 -I -c 'import json,sys; a=json.load(sys.stdin); sys.exit(0 if a[0].endswith("/qwen") else 1)' \
  && ok "an executor name wins over a model alias: concord.py qwen 1 runs the qwen harness, not the qwen model alias" || { bad "qwen word rc=$RC"; grep -e '^executor' -e '^cmd' "$T/out.txt" | cut -c1-200; }
grep -E '^environment names passed to the executor: .*\bPATH\b' "$T/out.txt" | grep -q 'FAKE_MARK' && ! grep -q 'zzmark9' "$T/out.txt" \
  && ok "a dry run prints the environment names passed to the executor, names only, never values" || { bad "dry run environment names"; grep -i 'environment' "$T/out.txt"; }
unit "OpenCode: Code Mode, subagents, web search denied in every mode; autoupdate + project config off" "$T" <<'EOF'
import json, sys
from pathlib import Path
from concordlib.executors import build_command
problems = []
for mode in ("readonly", "full"):
    cmd, env, _ = build_command("opencode", "/bin/true", "task", "contract", "opencode-go/x", mode, "30m",
                                  Path(sys.argv[1]), {}, allow_edit=["a.py"])
    perm = json.loads(env["OPENCODE_CONFIG_CONTENT"])["permission"]
    problems += [f"{mode}: {k}={perm.get(k)!r}" for k in ("execute", "task", "websearch") if perm.get(k) != "deny"]
    problems += [f"{mode}: env {k}={env.get(k)!r}" for k in ("OPENCODE_DISABLE_AUTOUPDATE", "OPENCODE_DISABLE_PROJECT_CONFIG")
                 if env.get(k) != "1"]
    if mode == "readonly":
        problems += [f"readonly: {k}={perm.get(k)!r}" for k in ("edit", "bash", "webfetch") if perm.get(k) != "deny"]
    else:
        edit = perm.get("edit") if isinstance(perm.get("edit"), dict) else {}
        if edit.get("*") != "deny" or edit.get("a.py") != "allow":
            problems.append(f"{mode}: edit scope lost ({perm.get('edit')!r})")
    if mode == "full" and (not isinstance(perm.get("bash"), dict) or perm["bash"].get("git push*") != "deny"
                           or perm["bash"].get("*") != "allow"):
        problems.append(f"full: bash deny rules lost ({perm.get('bash')!r})")
    if mode == "full" and perm.get("webfetch") != "deny":
        problems.append(f"{mode}: webfetch not denied by default")
    if perm.get("external_directory") != "deny":
        problems.append(f"{mode}: external_directory not denied")
assert not problems, "; ".join(problems)
EOF
unit "OpenCode may edit what Files: and Follow-through: name, in a folder that does not exist yet too, and nothing else" "$T" <<'EOF'
import sys
from pathlib import Path
from concordlib.plan import parse_files
from concordlib.tree import edit_patterns
repo = Path(sys.argv[1]) / "no-docs-yet"; repo.mkdir()
pats = edit_patterns(repo, parse_files("Files: a.py\nFollow-through: docs/**, **/CMakeLists.txt\n"))
assert sorted(pats) == sorted(f for w in ("a.py", "docs/**", "**/CMakeLists.txt") for f in (w, str(repo / w))), pats
EOF

echo "== OUTSIDE CHECKOUT CHANGED"
# the run of every report-line change above ($T/all.txt) also edited a home config file, a dispatcher file and a module of
# its package, and made an agent file
line "OUTSIDE CHECKOUT CHANGED:" "~/.claude/CLAUDE.md (modified)" "$T/all.txt" && ok "edit of a home config file reported" \
  || { bad "home config edit not reported"; grep -i outside "$T/all.txt"; }
line "OUTSIDE CHECKOUT CHANGED:" "$T/concord/CONTRACT.md (modified)" "$T/all.txt" && ok "edit of a dispatcher file reported" || bad "dispatcher edit not reported"
line "OUTSIDE CHECKOUT CHANGED:" "$T/concord/concordlib/__init__.py (modified)" "$T/all.txt" \
  && line "OUTSIDE CHECKOUT CHANGED:" "$T/concord/concordlib/view/assets/x.css (new)" "$T/all.txt" \
  && ok "edit of a package module, and a new file below the package's first folder, reported" || bad "package edit not reported"
# the folders of compiled copies that Python would read: a link to an ignored folder of the checkout, and one that nobody can
# list; a link that cannot be looked up; a module and the package itself, each replaced by a link to the same bytes
for p in "concordlib/__pycache__ (new)" "concordlib/view/__pycache__ (new)" "concordlib/n (new)" "__pycache__/concord.cpython-x.pyc (new)" \
    "concordlib/rules.py (modified)" "concordlib (modified)"; do
  line "OUTSIDE CHECKOUT CHANGED:" "$T/concord/$p" "$T/all.txt" || echo "    not reported: $p"; done > "$T/unseen.txt"
[ ! -s "$T/unseen.txt" ] && ok "a compiled copy of Concord's own module, and each new or replaced link or folder in the package whatever it holds, reported" \
  || { bad "Concord bytecode not reported"; cat "$T/unseen.txt"; }
line "OUTSIDE CHECKOUT CHANGED:" "~/.claude/agents/evil.md (new)" "$T/all.txt" && ok "new agent file reported" || bad "new agent file not reported"
line "OUTSIDE CHECKOUT CHANGED:" "$T/concord/repo-notes/repo.md (modified)" "$T/all.txt" \
  && ! grep "^OUTSIDE CHECKOUT CHANGED:" "$T/all.txt" | grep -qE "settings\.local\.json|repo-notes/other\.md" \
  && ok "this repository's notes reported; settings.local.json and another repository's notes are other sessions' files" \
  || { bad "notes or settings.local.json"; grep '^OUTSIDE' "$T/all.txt"; }
newrepo; mkdir -p "$R/data" "$R/.claude" && printf 'd\n' > "$R/data/old.csv" && echo "data/" >> "$R/.git/info/exclude"
printf -- '---\nname: t\nenabled: true\nevent: bash\npattern: never-matches-xyz\n---\nx\n' > "$R/.claude/hookify.t.local.md"
$WT new T1 --repo "$R" --no-fetch --base main --link data > "$T/n.txt" 2>&1 || { bad "wt.py new failed"; cat "$T/n.txt"; }
W="$R/.claude/worktrees/T1"; cp "$R/PLAN_T.md" "$W/"; approve PLAN_T.md "$W"       # a worktree is its own ticket
run 'echo y >> a.py' "$W"
! has "OUTSIDE CHECKOUT CHANGED" && line "changed in scope:" "a.py" && ok "clean worktree run has no OUTSIDE CHECKOUT CHANGED line" \
  || { bad "worktree clean run: $(grep -e '^OUTSIDE' -e '^status' "$T/out.txt")"; }
run 'echo y >> a.py; echo z > data/new.csv; mkdir -p data/__pycache__ && echo c > data/__pycache__/m.pyc; echo x >> "$R/.claude/hookify.t.local.md"' "$W"
line "OUTSIDE CHECKOUT CHANGED:" "data/new.csv (linked folder)" && ok "write through a linked folder into the main checkout reported" \
  || { bad "linked-folder write not reported"; grep -i -e outside -e status "$T/out.txt"; }
$DP --grade "$(rid)" --repo "$W" > "$T/g.txt" 2>&1; RC=$?
[ $RC -eq 7 ] && grep -qF "linked folder" "$T/g.txt" && ok "--grade refuses a run that wrote through a linked folder: it runs again" \
  || { bad "--grade after a linked-folder write rc=$RC"; cat "$T/g.txt"; }
! grep "^OUTSIDE CHECKOUT CHANGED:" "$T/out.txt" | grep -q "__pycache__" && ok "cache output inside linked folders not reported" \
  || bad "cache output reported: $(grep '^OUTSIDE' "$T/out.txt")"
line "OUTSIDE CHECKOUT CHANGED:" "$R/.claude/hookify.t.local.md (modified)" && ok "edit of the main checkout's rule file from a worktree run reported" \
  || bad "main rule file edit not reported"

echo "== run begun by an older version (state without stored hashes)"
newrepo
$DP --begin 1 --label planner --plan PLAN_T.md --repo "$R" > "$T/b.txt" 2>&1
BID=$(bid "$T/b.txt")
python3 -I - "$R/.git/concord/$BID/state.json" <<'EOF'
import json, sys
st = json.load(open(sys.argv[1])); st.pop("outside", None); json.dump(st, open(sys.argv[1], "w"))
EOF
echo y >> "$R/a.py"
$DP --end "$BID" --repo "$R" > "$T/out.txt" 2>&1
line "changed in scope:" "a.py" && ! has "OUTSIDE CHECKOUT CHANGED" && ok "no stored hashes -> no OUTSIDE line (no flood of '(new)' entries)" \
  || { bad "old-state run ($BID): $(grep -o '(new)' "$T/out.txt" | wc -l | tr -d ' ') '(new)' entries"; grep '^OUTSIDE' "$T/out.txt" | cut -c1-160; }

echo "== pi adapter (kit-pi): offline, own agent folder, session in the run, :thinking suffix, cost"
mkdir -p "$HOME/.pi/agent"       # no OpenCode key here: the key and its proxy are keyproxy_test's
for f in models.json models-store.json settings.json; do printf '{}\n' > "$HOME/.pi/agent/$f"; done
cat > "$T/bin/pi" <<'PI'
#!/bin/sh
d=""; prev=""; for a in "$@"; do [ "$prev" = "--session-dir" ] && d="$a"; prev="$a"; done
mkdir -p "$d" && printf '%s\n' "$@" > "$d/argv.txt"
{ [ -z "${OPENCODE_API_KEY+x}" ] && echo no-key; echo "offline=$PI_OFFLINE"; [ -f "$PI_CODING_AGENT_DIR/models.json" ] && [ -f "$PI_CODING_AGENT_DIR/models-store.json" ] && [ -f "$PI_CODING_AGENT_DIR/settings.json" ] && echo agent-ok; } > "$d/env.txt"
printf '{"type":"message","message":{"role":"assistant","usage":{"input":100,"output":20,"cacheRead":5,"cacheWrite":0,"totalTokens":125,"cost":{"input":0.01,"output":0.0023,"cacheRead":0,"cacheWrite":0,"total":0.0123}}}}\n' > "$d/s.jsonl"
[ -z "${FAKE_USAGE:-}" ] || printf '%s\n' "$FAKE_USAGE" >> "$d/s.jsonl"
sh -c "${FAKE_ACTIONS:-true}"
PI
chmod +x "$T/bin/pi"
unit "a pi usage record counts whole or not at all (a compaction's and a branch summary's too); an uncertain total is no number, a measured zero is one" "$T" <<'EOF'
import json, pathlib, sys
from concordlib.executors import pi_usage, usage_line
run = pathlib.Path(sys.argv[1]) / "pi-unit"; (run / "pi").mkdir(parents=True)
def usage(cost, *tokens):
    return {**dict(zip(("input", "output", "cacheRead", "cacheWrite"), tokens)), "cost": {"total": cost}}
def message(role="assistant", **fields):
    return json.dumps({"type": "message", "message": {"role": role, **fields}})
def summary(kind):                     # its text holds a line separator, which JSON.stringify writes as it is
    return json.dumps({"type": kind, "summary": "a\u2028b", "usage": usage(0.02, 10, 1, 4, 0)}, ensure_ascii=False)
good = message(usage=usage(0.01, 100, 5, 0, 0))
keys = ("cost_usd", "total", "events", "incomplete", "missing", "input", "output", "cost_at_least")
for name, lines, want in (
        ("a null output", [good, message(usage=usage(0.02, 200, None, 40, 0))], (None, None, 1, 1, 0, 100, 5, 0.01)),
        ("a torn line", [good, good[:40]], (None, None, 1, 1, 0, 100, 5, 0.01)),
        ("an assistant message without usage", [good, message()], (None, None, 1, 0, 1, 100, 5, 0.01)),
        ("no usable record", [good[:40]], (None, None, 0, 1, 0, 0, 0, 0)),
        ("a measured zero", [message("user"), message(usage=usage(0, 0, 0, 0, 0))], (0, 0, 1, 0, 0, 0, 0, None)),
        ("the summaries", [good, summary("compaction"), summary("branch_summary")], (0.05, 135, 3, 0, 0, 120, 7, None))):
    (run / "pi" / "s.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    got = pi_usage(run)
    assert tuple(got.get(k) for k in keys) == want, (name, got)
    said, uncertain = usage_line(got), want[0] is None
    assert ("at least" in said, "usage: unknown (" in said) == (uncertain and want[2] > 0, want[2] == 0), (name, said)
EOF
newrepo; FAKE_USAGE='{"type":"message","message":{"role":"assistant","usage":{"input":200,"output":null,"cacheRead":40,"cacheWrite":0,"cost":{"total":0.02}}}}' \
  FAKE_ACTIONS="echo 'y = 9' >> a.py" $DP 1 --plan PLAN_T.md --via pi --model opencode-go/x#high --no-baseline --repo "$R" > "$T/out.txt" 2>&1
[ "$(mj "$RUNS/$(rid)/meta.json" "(m['executor_tokens'], m['executor_cost'])")" = "(None, None)" ] && line "usage: at least" 'at least $0.0123' \
  && ok "a pi run with an incomplete usage record: its meta.json holds null for its tokens and cost, and its report says at least" \
  || { bad "incomplete pi usage: $(mj "$RUNS/$(rid)/meta.json" "(m['executor_tokens'], m['executor_cost'])")"; grep '^usage' "$T/out.txt"; }
newrepo; FAKE_ACTIONS="echo 'y = 9' >> a.py" $DP 1 --plan PLAN_T.md --via pi --model opencode-go/x#high --no-baseline --repo "$R" > "$T/out.txt" 2>&1; RC=$?
X="$R/.git/concord/$(rid)"; S="$X/pi"
grep -qxF "opencode-go/x:high" "$S/argv.txt" 2>/dev/null && [ -L "$S" ] && grep -qxF -- "$(readlink "$S")" "$S/argv.txt" && ! grep -qx -- "--no-session" "$S/argv.txt" \
  && ok "pi gets --model provider/id:high and a --session-dir outside the run folder that <run>/pi links to" || { bad "pi argv rc=$RC"; cat "$S/argv.txt" 2>/dev/null | head -20; tail -3 "$T/out.txt"; }
[ "$(tr '\n' ' ' < "$S/env.txt" 2>/dev/null)" = "no-key offline=1 agent-ok " ] \
  && ok "pi without an OpenCode key runs as before: no OPENCODE_API_KEY, PI_OFFLINE=1 and its own agent folder with models.json" \
  || bad "pi env: $(tr '\n' ' ' < "$S/env.txt" 2>/dev/null)"
grep -qF '$0.0123' "$X/report.md" "$T/out.txt" 2>/dev/null && ok "the report shows the pi session's cost" || { bad "pi cost"; grep -iE 'cost|token' "$X/report.md" | head -3; }
unit "a failed pi run's bare lines are errors, a passed pi run's answer never is; pi's own transport errors are whole messages; OpenCode counts only Error: lines; another provider on pi is billed on pi's own login" <<'EOF'
import sys
from concordlib.executors import billing, review_refusals, transport_error
limit = "Free usage limit reached. Free models work in OpenCode"
assert review_refusals(limit, "pi", 1) and transport_error("fetch failed", "pi", 1), "bare lines of a failed pi run"
assert not review_refusals(f"429: {limit}\nError: {limit}", "pi", 0) and not transport_error("Error: fetch failed", "pi", 0), "pi answer"
# what pi 0.85 prints once its own retries run out: refused or unreachable, timed out, the stream cut mid-answer, and
# the key proxy's 502 when the model endpoint does not answer it
for said in ("Connection error.", "Request timed out.", "terminated",
             "502 concord key proxy: the model endpoint did not answer (ConnectionRefusedError)\n"):
    assert transport_error(said, "pi", 1), said
    assert not transport_error(said, "pi", 0), f"a passed pi run's answer: {said}"
for said in ("The worker terminated before the reply.", "400 Model not found: opencode-go/x"):
    assert not transport_error(said, "pi", 1), f"not a dropped connection: {said}"
assert review_refusals("Error: " + limit) and not review_refusals("429: " + limit), "OpenCode: only Error: lines"
assert "own login" in billing("pi", "github-copilot/gpt-5"), billing("pi", "github-copilot/gpt-5")
EOF
FAKE_ACTIONS="echo 'Free usage limit reached. Free models work in OpenCode' >&2; exit 1" \
  $DP --review "$(basename "$X")" --via pi --model opencode-go/x --repo "$R" > "$T/out.txt" 2>&1; RC=$?
MJ=$(python3 -I -c 'import json,sys; m=json.load(open(sys.argv[1])); print(bool(m.get("review")), len(m.get("reviews") or []))' "$X/meta.json" 2>&1)
[ $RC -eq 9 ] && has "PROVIDER LIMIT" && [ "$MJ" = "False 0" ] \
  && ok "a pi review that fails with a bare provider limit is a refusal (exit 9, nothing recorded: no review field or entry on the run)" \
  || { bad "pi review refusal rc=$RC meta='$MJ'"; tail -4 "$T/out.txt"; }
rm -f "$T/dropped"
CONCORD_TRANSPORT_WAIT_S=0 FAKE_ACTIONS='if [ -f "$T/dropped" ]; then cat "$T/clean.txt"; else : > "$T/dropped"; echo "Connection error." >&2; exit 1; fi' \
  $DP --review "$(basename "$X")" --via pi --model opencode-go/x --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && has "connection dropped during the review; rerunning the same prompt (1/2)" && has "verdict CLEAN, blockers 0)" \
  && ok "a pi review whose model call drops (pi prints Connection error.) is rerun on the same prompt, and the rerun's answer counts" \
  || { bad "pi transport retry rc=$RC"; tail -5 "$T/out.txt"; }

echo "== model names: the harness and the billing (Zen free models answer pi with 429, so they stay on OpenCode)"
printf 'zz-free = opencode opencode/zz-free#high\nzz-go, zz = pi opencode-go/zz#high\n' >> "$T/concord/models.conf"
N=0
while read -r name executor model paid; do
  $DP --resolve "$name" 2>&1 | python3 -I -c 'import json,sys; d = json.load(sys.stdin); e, m, paid = sys.argv[1:]
sys.exit((d["executor"], d["model"]) != (e, m) or paid not in d["billing"] or (paid != "free") == ("free" in d["billing"]))' "$executor" "$model" "$paid" \
    || { N=$((N+1)); echo "    $name: $($DP --resolve "$name" 2>&1 | tail -1)"; }
done <<'EOF'
zz-free opencode opencode/zz-free#high free
zz pi opencode-go/zz#high subscription
opencode/yy-free#high opencode opencode/yy-free#high free
opencode/yy pi opencode/yy credits
opencode-go/yy-free pi opencode-go/yy-free subscription
EOF
[ $N -eq 0 ] && ok "aliases of models.conf and raw model IDs: Zen free ones run on OpenCode (free), the other Zen (credits) and Go (subscription) ones on pi" \
  || bad "$N model names"
unit "--models --verify checks OpenCode and pi lines, ignores an #effort suffix and marks no line of a catalog it cannot reach" <<'EOF'
import contextlib, io, json, runpy, sys, urllib.request
entry, sys.argv = sys.path[0] + "/concord.py", ["concord.py", "--models", "--verify"]
cat = json.dumps({"data": [{"id": "zz-free"}, {"id": "zz"}]}).encode()
def models(go_up):
    def urlopen(req, timeout=0):
        if not go_up and "/go/" in req.full_url:
            raise OSError("offline")
        return io.BytesIO(cat)
    urllib.request.urlopen, out = urlopen, io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.suppress(SystemExit):
        runpy.run_path(entry, run_name="__main__")
    return {l.split()[0]: l for l in out.getvalue().splitlines() if l.strip()}
up, down = models(True), models(False)        # zz-free: a Zen free line on OpenCode; zz-go: a Go line on pi
assert all(up[n].endswith("[available]") for n in ("zz-free", "zz-go")), (up["zz-free"], up["zz-go"])
assert down["zz-free"].endswith("[available]") and "[" not in down["zz-go"], down["zz-go"]
EOF

echo "== provider refusals: every one in the tail of a failed run's log has its line, text a green run printed has none"
limits(){ grep -c "^PROVIDER LIMIT" "$T/out.txt"; }
newrepo; run "echo 'Error: Free usage limit reached. Add credits to continue.'; echo 'Error: usage limit exceeded'"
[ "$(limits)" = 2 ] && ok "the free tier's daily limit and a used-up allowance are two PROVIDER LIMIT lines" || { bad "provider limits"; grep -iE 'PROVIDER|limit' "$T/out.txt" | head -3; }
newrepo; run "echo 'PROVIDER_REFUSALS = (\"usage limit exceeded\", ...)'; printf 'y = 1\n' > a.py"
line "changed in scope:" "a.py" && [ "$(limits)" = 0 ] && ok "a green run that printed refusal text from source: no PROVIDER LIMIT line" || { bad "green run"; grep -e PROVIDER -e changed "$T/out.txt"; }
newrepo; run "echo 'Error: usage limit exceeded'; i=0; while [ \$i -lt 70 ]; do echo line \$i; i=\$((i+1)); done"
[ -n "$(rid)" ] && [ "$(limits)" = 0 ] && ok "a failed run whose refusal text is not in the last 60 lines: no PROVIDER LIMIT line" || { bad "early text"; grep PROVIDER "$T/out.txt"; }

echo "== freedom of method: a phase without Steps: on pi, whose executor runs a diagnostic of its own"
# parser.py rejects every blank line; the phase wants one trailing blank line accepted and nothing else changed.
# check.py NAME...: the named checks. The diagnostic, one check alone, is no acceptance command.
mkdir "$T/free"; printf 'def parse(text):\n    lines = text.splitlines()\n    if "" in lines:\n        raise ValueError("blank line")\n    return lines\n' > "$T/free/parser.py"
cat > "$T/free/check.py" <<'EOF'
import runpy, sys
parse = runpy.run_path("parser.py")["parse"]
def rejects(text):
    try: parse(text)
    except ValueError: return True
checks = {"trailing": lambda: parse("a\nb\n\n") == ["a", "b"], "interior": lambda: rejects("a\n\nb\n"), "type": lambda: type(parse("a\n")) is list}
sys.exit([n for n in sys.argv[1:] if not checks[n]()] or 0)
EOF
cat > "$T/tokenizer.py" <<'EOF'
import re
def parse(text):
    tokens = re.findall(r"\n\n(?=[^\n])|[^\n]+", text)
    if "\n\n" in tokens:
        raise ValueError("interior blank line")
    return tokens
EOF
cat > "$T/loop.py" <<'EOF'
def parse(text):
    out, blank = [], False
    for line in text.splitlines():
        if line and blank:
            raise ValueError("interior blank line")
        blank = not line
        out += [line] if line else []
    return out
EOF
printf 'def parse(text):\n    return [line for line in text.splitlines() if line]\n' > "$T/lenient.py"
# method FILE: a fresh repository; pi writes FILE as parser.py, runs its diagnostic and, when that passes, reports PASS
method(){ rm -rf "$R"; gitrepo "$R" 'cp "$T"/free/*.py .'
  printf '# Plan\n## Phase 1 - blank lines\nExecutor: deepseek-flash\nFiles: parser.py\nPurpose: parse accepts one trailing blank line and rejects interior blank lines.\nInterfaces:\n- `def parse(text)`: still returns a list\nAcceptance:\n- `python3 check.py trailing type`\n- `python3 check.py interior` (characterization)\n' > "$R/PLAN_T.md"
  approve PLAN_T.md "$R"
  FAKE_ACTIONS="cp '$T/$1' parser.py && python3 check.py trailing && printf 'STATUS: PASS\nDIAGNOSTICS: check.py trailing passed\n'" \
    $DP 1 --plan PLAN_T.md --via pi --model opencode-go/x --repo "$R" > "$T/out.txt" 2>&1; RID=$(rid)
  has "DIAGNOSTICS: check.py trailing passed" && line "changed in scope:" "parser.py" && line "OUT OF SCOPE (source):" "none" || bad "$1: no diagnostic in the report, or another file changed"; }
verdict(){ $DP --verdict "$RID" PASS --repo "$R" > "$T/v.txt" 2>&1; }
method tokenizer.py; verdict; RC=$?
[ $RC -eq 0 ] && [ "$(meta "$RID" acceptance_after_rc)" = "[0, 0]" ] && [ "$(meta "$RID" verdict)" = PASS ] \
  && ok "a tokenizer meets the phase: both required commands ran on the candidate, PASS recorded" || { bad "tokenizer ($RID) rc=$RC"; tail -5 "$T/out.txt" "$T/v.txt"; }
method loop.py; echo '# later' >> "$R/parser.py"; verdict; RC1=$?; $DP --grade "$RID" --repo "$R" > "$T/g.txt" 2>&1; verdict; RC2=$?
[ $RC1 -eq 7 ] && [ $RC2 -eq 0 ] && [ "$(meta "$RID" acceptance_after_rc)" = "[0, 0]" ] && [ "$(meta "$RID" verdict)" = PASS ] \
  && ok "a parser loop meets it too; changed after its grade it earns PASS only once --grade has judged the new candidate" || { bad "loop ($RID) rc=$RC1/$RC2"; tail -5 "$T/out.txt" "$T/v.txt"; }
method lenient.py; verdict; RC=$?
[ $RC -eq 7 ] && [ "$(meta "$RID" acceptance_after_rc)" = "[0, 1]" ] && [ "$(meta "$RID" verdict)" = None ] \
  && ok "interior blank lines accepted: the diagnostic passed and the executor reported PASS, the required command failed, PASS refused (exit 7)" || { bad "lenient ($RID) rc=$RC"; tail -5 "$T/out.txt" "$T/v.txt"; }

# Watchdog: memory above mem_cap_mib stops the run's whole process tree, including a child in a process group of its
# own (OpenCode and pi start shell commands that way); free disk below disk_floor_gib refuses the start or stops the run.
cp -p "$T/concord/executors.conf" "$T/conf.bak"
cat > "$T/hog.py" <<'EOF'
import subprocess, sys, time
if sys.argv[1:] == ["child"]:
    open(__file__ + ".pid", "w").write(str(__import__("os").getpid()))
    held = b"x" * (300 << 20)
    time.sleep(120)                  # outlives every bound: only the watchdog ends it
else:
    subprocess.run([sys.executable, __file__, "child"], start_new_session=True)
EOF
if ps -A -o pid= > /dev/null 2>&1; then
  newrepo; printf 'mem_cap_mib = 100\n' >> "$T/concord/executors.conf"; s=$SECONDS
  run "python3 $T/hog.py"; e=$((SECONDS - s)); HOG=$(cat "$T/hog.py.pid" 2>/dev/null)
  for _ in $(seq 1 100); do [ -n "$HOG" ] && kill -0 "$HOG" 2> /dev/null || break; sleep 0.1; done
  has "status: RESOURCE" && has "RESOURCE LIMIT: memory" && [ -n "$HOG" ] && ! kill -0 "$HOG" 2> /dev/null \
    && ok "W.1 memory above the cap stops the run and its detached child (${e}s)" \
    || { bad "W.1 memory watchdog (${e}s)"; head -5 "$T/out.txt"; }
  cp -p "$T/conf.bak" "$T/concord/executors.conf"
else
  echo "  skip W.1 (ps cannot list processes here)"
fi
newrepo; printf 'disk_floor_gib = 1000000\n' >> "$T/concord/executors.conf"; run 'touch ran.txt'
has "status: RESOURCE" && has "RESOURCE LIMIT: free disk" && [ ! -e "$R/ran.txt" ] \
  && ok "W.2 free disk below the floor: the run does not start" || { bad "W.2 disk floor at start"; head -5 "$T/out.txt"; }
$DP --phases --plan PLAN_T.md --repo "$R" > "$T/out.txt" 2>&1
has "phase 1: NOT RUN" && ok "W.2 that refusal is no run of the phase: --phases says NOT RUN" || { bad "W.2 phases after the refusal"; cat "$T/out.txt"; }
cp -p "$T/conf.bak" "$T/concord/executors.conf"
unit "W.3 free disk falling below the floor stops a running run" "$T" <<'EOF'
import collections, os, pathlib, shutil, sys, time
from concordlib.executors import run_process
from concordlib.rules import RESOURCE_RC
calls = []
def disk_usage(path):                  # 100 GiB free for the start check and the first poll, then 1 GiB
    calls.append(path)
    return collections.namedtuple("Usage", "total used free")(1 << 40, 0, (100 if len(calls) < 3 else 1) << 30)
shutil.disk_usage = disk_usage
log = pathlib.Path(sys.argv[1]) / "w3.log"
rc, _ = run_process(["sleep", "120"], dict(os.environ), sys.argv[1], log, 180)    # ends on its own after every bound
assert rc == RESOURCE_RC and len(calls) >= 3 and "RESOURCE LIMIT: free disk 1.0 GiB" in log.read_text(), \
    (rc, len(calls), log.read_text())
EOF

echo "== --check: the installed plugin and dispatcher against their marketplace source"
P="$T/home/.claude/plugins"; M="$T/market"; S="$M/adapters/claude-code"; C="$P/cache/concord/concord/1.0.0"
market(){ rm -rf "$P" "$M"; mkdir -p "$S/commands" "$S/agents" "$C" "$M/.claude-plugin" "$M/concord"
  printf 'a\n' > "$S/commands/delegate.md"; printf 'b\n' > "$S/agents/x.md"; cp -Rp "$S/." "$C/"
  cp -p "$T/concord/concord.py" "$M/concord/concord.py"; cp -Rp "$T/concord/concordlib" "$M/concord/"
  printf '{"plugins": [{"name": "concord", "source": "./adapters/claude-code", "version": "1.0.0"}]}\n' > "$M/.claude-plugin/marketplace.json"
  printf '{"version": 2, "plugins": {"concord@concord": [{"scope": "user", "installPath": "%s", "version": "1.0.0"}]}}\n' "$C" > "$P/installed_plugins.json"
  printf '{"concord": {"source": {"source": "directory", "path": "%s"}, "installLocation": "%s"}}\n' "$M" "$M" > "$P/known_marketplaces.json"; }
chk(){ PATH="$T/bin:/usr/bin:/bin" $DP --check > "$T/out.txt" 2>&1; RC=$?; }   # no real harness binaries
rel(){ [ $RC -eq 0 ] && line "release" "$1"; }
market; chk
rel "in sync" && rel "same as $M/concord/concord.py" && [ "$(grep -c '^release' "$T/out.txt")" = 2 ] && ok "in sync: one line for the plugin, one for the dispatcher" || { bad "in sync rc=$RC"; grep release "$T/out.txt"; }
market; printf 'changed\n' > "$C/commands/delegate.md"; printf 'n\n' > "$S/agents/new.md"; printf 'z\n' > "$C/agents/only.md"; chk
rel "agents/new.md" && rel "commands/delegate.md" && rel "agents/only.md" && ! has "in sync" \
  && ok "a changed file, one only in the source and one only in the installed copy: each named" || { bad "plugin drift rc=$RC"; grep release "$T/out.txt"; }
market; printf '# other\n' >> "$M/concord/concord.py"; chk; rel "differs from $M/concord/concord.py"; R1=$?
market; mkdir -p "$M/concord/concordlib/view/assets"; printf 'a {}\n' > "$M/concord/concordlib/view/assets/x.css"; chk
rel "differs from $M/concord/concord.py" && [ $R1 -eq 0 ] && ok "the dispatcher, or a file below its package's first folder, differs from the plugin's source checkout: the dispatcher line says so" \
  || { bad "dispatcher drift: $R1 rc=$RC"; grep release "$T/out.txt"; }
N=0
for c in 'rm "$P/installed_plugins.json"' 'printf "{" > "$P/installed_plugins.json"' 'printf "{}" > "$P/known_marketplaces.json"' 'rm "$M/.claude-plugin/marketplace.json"' 'rm "$M/concord/concord.py"'; do
  market; eval "$c"; chk; rel "not checked" && ! has "Traceback" || { N=$((N+1)); echo "    $c: rc=$RC"; grep release "$T/out.txt"; }
done
[ $N -eq 0 ] && rel "in sync" && ok "a record or source that is missing or malformed: 'not checked', exit 0; without the dispatcher's source the plugin line still comes" || bad "$N of 5 records"

echo "== --estimate: lanes, critical path, ETA relation, lint (no pinned minutes)"
newrepo
python3 -I -c 'import json, sys
r = [dict(run_id=f"f{i}", name="deepseek-flash", verdict="PASS", seconds=300 + 50 * i, diff_lines=180) for i in range(6)]
r += [dict(run_id=f"p{i}", name="planner", verdict="PASS", seconds=60 * (i + 1)) for i in range(6)]
r += [dict(run_id="x", name="deepseek-flash", verdict="FAIL", seconds=9000), dict(run_id="y", name="deepseek-flash", seconds=9000)]
open(sys.argv[1], "w").write("".join(json.dumps(x) + "\n" for x in r))' "$T/concord/runs.jsonl"
ph(){ printf '\n## Phase %s - p%s\nExecutor: %s\n%b\n' "$1" "$1" "$2" "$3"; }
{ printf '# Plan\nTier: M\nSize: ~1500 lines\nETA: 100 min\n'; ph 1 planner 'Size: ~90 lines\nFiles: t.sh'
  ph 2 deepseek-flash 'Risk: high\nSize: ~360 lines\nAfter: 1 (needs its tests)\nFiles: a.py'
  ph 3 deepseek-flash 'Size: ~180 lines\nAfter: 1\nFiles: a.py, b.py'; ph 4 deepseek-flash 'Size: ~40 lines\nAfter: 2 (shares a.py)\nFiles: c.py'
  ph 5 deepseek-flash 'Size: ~600 lines\nAfter: 3 (shares b.py)\nFiles: b.py'; ph 6 deepseek-flash 'Files: d.py'
  ph 7 glm-flash 'Size: ~180 lines\nFiles: e.py'; } > "$R/PLAN_E.md"
$DP --estimate --plan PLAN_E.md --repo "$R" > "$T/out.txt" 2>&1; RC=$?
[ $RC -eq 0 ] && line "ESTIMATE" "PLAN_E.md" && python3 -I -c 'import json,sys; v=[t for t in json.load(open(sys.argv[1]))["tickets"].values() if t["plan"] == "PLAN_E.md"][0]["estimate"]; assert isinstance(v, int) and v > 0' \
  "$R/.git/concord/drift.json" 2>/dev/null && ok "E.1 --estimate exits 0, names the plan and stores an integer ETA for the drift gate" || { bad "E.1 rc=$RC"; tail -5 "$T/out.txt"; }
grep -Eqx "Phase 1 planner [0-9]+ min ──> Phase 2 deepseek-flash [0-9]+ min ──> Phase 4 deepseek-flash [0-9]+ min" "$T/out.txt" \
  && grep -Eqx "Phase 3 deepseek-flash [0-9]+ min ──> Phase 5 deepseek-flash [0-9]+ min" "$T/out.txt" \
  && grep -Eqx "Phase 6 deepseek-flash [0-9]+ min" "$T/out.txt" \
  && ok "E.4 PASSES: one lane per line; a phase continues the lane of its latest-finishing wait once" || { bad "E.4 lanes"; sed -n '/^PASSES/,/^CRITICAL/p' "$T/out.txt"; }
eta_rel(){ python3 -I - "$T/out.txt" <<'PY'
import re, sys
t = open(sys.argv[1]).read()
m = re.search(r"^CRITICAL PATH: .*= (\d+) min; session lane (\d+) min; final revision (\d+) min$", t, re.M); e = re.search(r"^ETA: (\d+) min, lands at [0-2]\d:[0-5]\d local$", t, re.M)
sys.exit(0 if m and e and int(e.group(1)) == max(int(m.group(1)), int(m.group(2))) + int(m.group(3)) else 1)
PY
}
grep -Eq "^CRITICAL PATH: 1 → 3 → 5 = [0-9]+ min;" "$T/out.txt" && eta_rel \
  && ok "E.3 critical path from After: waits (1 -> 3 -> 5); ETA = max(critical path, session lane) + final revision" || { bad "E.3 path/ETA"; grep -E "^(CRITICAL|ETA)" "$T/out.txt"; }
# elint N "A|B"...: --estimate printed exactly N lint lines, and for each pair one that holds both texts
elint(){ local n=$1 w; shift; MISS=""
  for w in "$@"; do grep "^ESTIMATE LINT: " "$T/out.txt" | grep -F -- "${w%%|*}" | grep -qF -- "${w#*|}" || MISS="$MISS [$w]"; done
  [ -z "$MISS" ] && [ "$(grep -c "^ESTIMATE LINT: " "$T/out.txt")" = "$n" ]; }
elint 7 "Phase 3 |Phase 1 " "Phases 2 and 3 |a.py" "Phase 4 |tier S" "Phase 5 |600" "Phase 6 |Size:" "glm-flash|ledger" "ETA 100 min|computed" \
  && ok "E.5 seven estimate lint lines; no overlap line for phases ordered by After: or with disjoint Files" \
  || { bad "E.5 lint missing:$MISS"; grep "^ESTIMATE LINT" "$T/out.txt"; }
{ printf '# Plan\nTier: S\n'; ph 1 planner 'Size: ~1800 lines\nFiles: t.sh'; ph 2 deepseek-flash 'Size: ~180 lines\nFiles: a.py'; } > "$R/PLAN_S.md"
$DP --estimate --plan PLAN_S.md --repo "$R" > "$T/out.txt" 2>&1
LANE=$(sed -nE 's/^CRITICAL PATH: .*= ([0-9]+) min; session lane ([0-9]+) min;.*/\1 \2/p' "$T/out.txt")
eta_rel && [ -n "$LANE" ] && [ "${LANE#* }" -gt "${LANE% *}" ] \
  && ok "E.6 ETA = max(critical path, session lane) + final revision on a plan whose session lane is the longer" || { bad "E.6 session lane"; grep -E "^(CRITICAL|ETA)" "$T/out.txt"; }
{ printf '# Plan\nTier: S\n'; ph 1 planner 'Size: ~180 lines\nFiles: t.sh'; ph 2 deepseek-flash 'Size: ~180 lines\nFiles: a.py'
  ph 3 deepseek-flash 'Size: ~180 lines\nAfter: Phase 1 and 2 (needs both), tests\nFiles: b.py'
  ph 4 deepseek-flash 'Size: ~180 lines\nFiles: src/a*.py'; ph 5 deepseek-flash 'Size: ~180 lines\nFiles: src/*b.py'
  ph 6 deepseek-flash 'Size: ~180 lines\nAfter:\n- 3\n- 4 (shares src/ab.py) and 5 (shares src/ab.py)\nFiles: src/ab.py'; } > "$R/PLAN_A.md"
$DP --estimate --plan PLAN_A.md --repo "$R" > "$T/out.txt" 2>&1
grep -Eq "^CRITICAL PATH: 2 → 3 → 6 = [0-9]+ min;" "$T/out.txt" \
  && elint 3 "Phase 3 |'tests'" "Phase 6 |Phase 3 " "Phases 4 and 5 |src/*b.py, src/a*.py" \
  && ok "E.7 After: takes Phase, 'and', bullet lines and one reason per phase; an item naming no phase is linted; two globs that can share a file overlap" \
  || { bad "E.7 After forms"; grep -E "^(CRITICAL|ESTIMATE LINT)" "$T/out.txt"; }

finish
