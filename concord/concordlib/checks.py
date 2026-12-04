"""The commands that run on a grading copy: acceptance, characterization and the static checks, and the lines they add
to a report."""
import contextlib
import difflib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .rules import RESOURCE_RC, acceptance_tally, nothing_flags
from .base import INDEX, conf_flag, forget_git_layout, load_conf
from .executors import ANSI, TAIL_BYTES, _kill_group, clean_env
from .interfaces import interface_problems
from .tree import graded_copy, TreeError


CHECK_TIMEOUT_S = 300          # per baseline / characterization command (executors.conf: check_timeout)
CHECK_DRAIN_S = 5              # after a check times out and its group is killed: the wait for its exit

# Static checks (zero model tokens): findings on the phase's files before and after the run; only NEW ones reported.
PY_STATIC_CANDIDATES = ("/opt/anaconda3/bin/python3", "/opt/miniconda3/bin/python3", sys.executable, "python3")
NO_CHECKER_HINT = {".c": "clang-tidy", ".cc": "clang-tidy", ".cpp": "clang-tidy", ".cxx": "clang-tidy", ".h": "clang-tidy",
                   ".hpp": "clang-tidy", ".kt": "ktlint", ".kts": "ktlint", ".swift": "swiftlint", ".go": "golangci-lint"}


def run_check(cmd, cwd, timeout_s, full=False):
    """Run one plan command (acceptance or characterization) in the repo; returns (rc, output). The output goes to a
    temporary file, and only its last TAIL_BYTES bytes are read unless `full` asks for all of it, so a process outside
    the command's group that keeps an output handle open does not delay the return. Python writes unbuffered: what a
    test prints then stands before the runner's summary, which ends the output (rules.empty_summary)."""
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(cmd, shell=True, cwd=str(cwd), stdout=out,
                                env={**clean_env(), "PWD": str(cwd), "PYTHONUNBUFFERED": "1"},
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        try:
            proc.wait(timeout=timeout_s)
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=CHECK_DRAIN_S)       # the wait for the exit after the group is killed
            rc = 124
        except BaseException:
            # An interrupted acceptance command must not keep running after the caller restores the files.
            _kill_group(proc)
            try:
                proc.wait(timeout=5)                   # reap; never let a zombie or a second error mask the interrupt
            except Exception:
                pass
            raise
        finally:
            forget_git_layout()                        # the command may have made, moved or removed a worktree
        out.seek(0, os.SEEK_END)
        size = out.tell()
        out.seek(0 if full else max(0, size - TAIL_BYTES))
        data = out.read()
    return rc, ANSI.sub("", data.decode("utf-8", "replace"))


def ruff_runner(conf):
    """Command prefix that runs ruff here (`static.ruff` in executors.conf, ruff on PATH, or a Python with the
    ruff module), else None."""
    configured = (conf or {}).get("static.ruff", "").strip()
    if configured:
        return configured.split()
    if shutil.which("ruff"):
        return [shutil.which("ruff")]
    for py in PY_STATIC_CANDIDATES:
        path = py if os.path.isabs(py) else shutil.which(py)
        if path and os.access(path, os.X_OK) and \
                subprocess.run([path, "-c", "import ruff"], capture_output=True).returncode == 0:
            return [path, "-m", "ruff"]
    return None


def static_runner(repo, files, conf):
    """ruff's command prefix (ruff_runner) when `files` hold a Python file that exists in `repo`, else None: whether
    the static checks have anything to run."""
    py = any(Path(f).suffix in (".py", ".pyi") and (Path(repo) / f).is_file() for f in files)
    return ruff_runner(conf) if py else None


def static_findings(repo, files, runner, timeout_s):
    """{tool: [[path, code, message], ...]} for the given repo-relative files, checked with `runner`
    (static_runner). Keyed without line numbers so findings survive edits above them."""
    out = {}
    py = [f for f in files if Path(f).suffix in (".py", ".pyi") and (repo / f).is_file()]
    if runner and py:
        res = subprocess.run(runner + ["check", "--output-format=json", "--no-cache", "--exit-zero", "--", *py],
                             cwd=str(repo), capture_output=True, text=True, timeout=timeout_s,
                             env={**clean_env(), "PWD": str(repo)})
        try:
            items = json.loads(res.stdout or "[]")
        except ValueError:
            items = None
        if isinstance(items, list):
            out["ruff"] = sorted([os.path.relpath(i.get("filename", "?"), repo), i.get("code") or "syntax",
                                  i.get("message", "")] for i in items)
    return out


def characterize(cmds, cwd, timeout_s):
    parts = []
    for c in cmds:
        rc, out = run_check(c, cwd, timeout_s, full=True)
        parts.append(f"$ {c}\n[exit {rc}]\n{out}")
    return "\n".join(parts)


def index_append(record):
    """Best-effort cross-repo index; the sandbox may forbid writing here, which is not fatal."""
    try:
        with open(INDEX, "a") as fh:
            fh.write(json.dumps(record) + "\n")
    except OSError:
        print(f"delegate: note: could not update {INDEX} (read-only here); per-repo data is still recorded",
              file=sys.stderr)


def characterization_line(run_dir, st, repo, watch):
    """Run the phase's Characterize: commands on the candidate (watched), compare their output with the one taken
    before the run and return the report line."""
    after = characterize(st["characterize"], repo, st.get("check_timeout", CHECK_TIMEOUT_S))
    watch.after("characterization")
    (run_dir / "characterize.after.txt").write_text(after)
    before = (run_dir / "characterize.before.txt").read_text()
    if before == after:
        return "characterization: output identical before and after"
    diff = list(difflib.unified_diff(before.splitlines(), after.splitlines(), "before", "after", lineterm=""))
    (run_dir / "characterize.diff").write_text("\n".join(diff) + "\n")
    n = sum(1 for l in diff if l[:1] in "+-" and not l.startswith(("+++", "---")))
    return f"CHARACTERIZATION CHANGED: {n} lines differ (behaviour changed); diff at {run_dir / 'characterize.diff'}"


def run_acceptance(cwd, commands, timeout_s, watch):
    """Run the acceptance commands in `cwd` (a grading copy), capturing its tree after each one into `watch`. Returns
    [(command, exit code, output)]."""
    results = []
    for c in commands:
        r, out = run_check(c, cwd, timeout_s)
        results.append((c, r, out))
        watch.after(c)
    return results


def static_check(work, st, checked, runner, timeout_s, watch):
    """(static line, new findings): the static checks on the files `checked` in the grading copy `work`; a finding the
    start tree already held (the run's static_pre) is not new. The copy's tree is watched after them."""
    static_line, static_new = "", {}
    try:
        post_found = static_findings(work, checked, runner, timeout_s)
    except (subprocess.TimeoutExpired, OSError) as exc:
        post_found, static_line = {}, f"static checks skipped after the run ({exc.__class__.__name__})"
    from collections import Counter
    pre_found = st.get("static_pre") or {}
    for tool, found in post_found.items():
        new = Counter(tuple(x) for x in found) - Counter(tuple(x) for x in pre_found.get(tool, []))
        static_new[tool] = sorted(list(k) for k in new.elements())
    total_new = sum(len(v) for v in static_new.values())
    if post_found and total_new:
        shown = [f"{p} {c} {m}" for tool in static_new for p, c, m in static_new[tool]]
        static_line = (f"STATIC NEW ({', '.join(t for t in static_new if static_new[t])}): {total_new} "
                       "new: " + "; ".join(shown[:8]) + ("; ..." if len(shown) > 8 else "")
                       + " (defects = FAIL, style = feedback; see /concord:run, Check)")
    elif post_found:
        kept = sum(len(v) for v in post_found.values())
        static_line = (f"static checks ({', '.join(post_found)}): no new findings"
                       + (f" ({kept} already present in the checked files)" if kept else ""))
    watch.after("static checks")
    return static_line, static_new


def checker_hint(static_line, checked):
    """The static line, with the changed file types no checker covers named."""
    missing = sorted({NO_CHECKER_HINT[Path(p).suffix.lower()] for p in checked
                      if Path(p).suffix.lower() in NO_CHECKER_HINT})
    if missing and not static_line.startswith("static checks skipped"):
        static_line = (static_line + "; " if static_line else "") + \
            "no checker installed for some changed files (" + ", ".join(missing) + ")"
    return static_line


def post_run_checks(run_dir, st, rule, candidate, touched, generated, rc):
    """The checks after a run, on a grading copy of its candidate under the run's rule (watched, so a command that
    changes the copy's tree is recorded): static checks on the touched files (only findings absent before the run are
    new), the Characterize: commands, the acceptance commands (skipped for a run stopped by the wall limit or the
    watchdog, rc 124 and 125) and the signatures of the phase's `Interfaces:`. The copy is made only when one of them
    runs. Returns (static line, new static findings, characterization line, acceptance exit codes, acceptance line, the
    changes post-run commands made, which acceptance results show that nothing ran, the interface problems); a copy
    that cannot be made is such a change."""
    repo, conf, timeout_s = Path(st["repo"]), load_conf(), st.get("check_timeout", CHECK_TIMEOUT_S)
    checked = [p for p in touched if p not in generated and (repo / p).is_file()] if st.get("static_on") else []
    runner = static_runner(repo, checked, conf) if checked else None
    accept = bool(conf_flag(conf, "acceptance_after", True) and st.get("acceptance") and rc not in (124, RESOURCE_RC))
    follow = st.get("follow_through") or []
    own = [f for f in st["files"] if f not in follow]
    static_line, static_new, char_line, after_rc, after_nothing, after_line, changed = "", {}, "", [], [], "", []
    interfaces = []
    if runner or st.get("characterize") or accept or st.get("interfaces"):
        try:
            with graded_copy(repo, run_dir, rule, candidate) as (work, watch):
                if runner:
                    static_line, static_new = static_check(work, st, checked, runner, timeout_s, watch)
                if st.get("characterize"):
                    char_line = characterization_line(run_dir, st, work, watch)
                if st.get("interfaces"):
                    interfaces = interface_problems(work, own, st["interfaces"])
                if accept:
                    results = run_acceptance(work, st["acceptance"], timeout_s, watch)
                    after_rc = [r for _, r, _ in results]
                    after_nothing = nothing_flags(results)
                    (run_dir / "acceptance.after.txt").write_text(acceptance_text(results))
                    passed, tally = acceptance_tally(st, after_rc, after_nothing)
                    after_line = f"acceptance after run: {tally}" if passed else f"ACCEPTANCE AFTER RUN: {tally}"
                changed = watch.changed
        except TreeError as exc:
            changed = [{"path": f"(the grading copy could not be made: {exc})", "command": "grading copy"}]
    return (checker_hint(static_line, checked), static_new, char_line, after_rc, after_line, changed,
            after_nothing, interfaces)


def acceptance_text(results):
    """acceptance.after.txt: each command, its exit code and the tail of its output."""
    return "\n\n".join(f"$ {c}\n[exit {r}]\n" + "\n".join(out.strip().splitlines()[-12:])
                        for c, r, out in results) + "\n"
