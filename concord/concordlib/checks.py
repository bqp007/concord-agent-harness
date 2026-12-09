"""The commands that run on a grading copy: acceptance and characterization, and the lines they add to a report."""
import contextlib
import difflib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from .rules import RESOURCE_RC, acceptance_tally
from .base import INDEX, conf_flag, forget_git_layout, load_conf
from .executors import ANSI, CHECK_TIMEOUT_S, TAIL_BYTES, _kill_group, clean_env
from .tree import grading_copy, TreeError


CHECK_DRAIN_S = 5              # after a check times out and its group is killed: the wait for its exit

def run_check(cmd, cwd, timeout_s, full=False):
    """Run one plan command (acceptance or characterization) in the repo; returns (rc, output). The output goes to a
    temporary file, and only its last TAIL_BYTES bytes are read unless `full` asks for all of it, so a process outside
    the command's group that keeps an output handle open does not delay the return. Python writes unbuffered: what a
    test prints then stands before the runner's summary, which ends the output."""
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


def characterization_line(run_dir, st, repo):
    """Run the phase's Characterize: commands on the candidate, compare their output with the one taken before the run
    and return the report line."""
    after = characterize(st["characterize"], repo, st.get("check_timeout", CHECK_TIMEOUT_S))
    (run_dir / "characterize.after.txt").write_text(after)
    before = (run_dir / "characterize.before.txt").read_text()
    if before == after:
        return "characterization: output identical before and after"
    diff = list(difflib.unified_diff(before.splitlines(), after.splitlines(), "before", "after", lineterm=""))
    (run_dir / "characterize.diff").write_text("\n".join(diff) + "\n")
    n = sum(1 for l in diff if l[:1] in "+-" and not l.startswith(("+++", "---")))
    return f"CHARACTERIZATION CHANGED: {n} lines differ (behaviour changed); diff at {run_dir / 'characterize.diff'}"


def run_acceptance(cwd, commands, timeout_s):
    """Run the acceptance commands in `cwd` (a grading copy). Returns [(command, exit code, output)]."""
    return [(c, *run_check(c, cwd, timeout_s)) for c in commands]


def post_run_checks(run_dir, st, rule, candidate, rc):
    """The checks after a run, on a grading copy of its candidate under the run's rule: the Characterize: commands and
    the acceptance commands (skipped for a run stopped by the wall limit or the watchdog, rc 124 and 125). The copy is
    made only when one of them runs. Returns (characterization line, acceptance exit codes, acceptance line); a copy
    that cannot be made gives no acceptance result, which the acceptance line says."""
    repo, conf, timeout_s = Path(st["repo"]), load_conf(), st.get("check_timeout", CHECK_TIMEOUT_S)
    accept = bool(conf_flag(conf, "acceptance_after", True) and st.get("acceptance") and rc not in (124, RESOURCE_RC))
    char_line, after_rc, after_line = "", [], ""
    if st.get("characterize") or accept:
        try:
            with grading_copy(repo, candidate, run_dir, rule.get("grading_inputs") or ()) as work:
                if st.get("characterize"):
                    char_line = characterization_line(run_dir, st, work)
                if accept:
                    results = run_acceptance(work, st["acceptance"], timeout_s)
                    after_rc = [r for _, r, _ in results]
                    (run_dir / "acceptance.after.txt").write_text(acceptance_text(results))
                    passed, tally = acceptance_tally(st, after_rc)
                    after_line = f"acceptance after run: {tally}" if passed else f"ACCEPTANCE AFTER RUN: {tally}"
        except TreeError as exc:
            after_line = f"ACCEPTANCE AFTER RUN: the grading copy could not be made ({exc})"
    return char_line, after_rc, after_line


def acceptance_text(results):
    """acceptance.after.txt: each command, its exit code and the tail of its output."""
    return "\n\n".join(f"$ {c}\n[exit {r}]\n" + "\n".join(out.strip().splitlines()[-12:])
                        for c, r, out in results) + "\n"
