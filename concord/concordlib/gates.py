"""The checks before a run: the acceptance lint, the repository and ticket notes, the plan read and the approved
revision, and the drift brakes."""
import ast
import contextlib
import fnmatch
import hashlib
import json
import os
import re
import shlex
import sys
import time
from pathlib import Path

from . import records
from .plan import (MARKED, acceptance_lines, acceptance_tails, approval_text, command_spans, current_revision,
                   field_block, parse_files, parse_scope, phase_spans, plan_number, verified_hash)
from .base import (NOTES_DIR, checkout_id, die, extract_phase, file_hash, git, owner_rules, pid_alive, read_plan,
                   repo_name, repo_root, run_git, runs_root, ticket_checkout, ticket_hash, ticket_id, write_atomic)
from .executors import ANSI, parse_wall
from .tree import in_scope
from .store import drift_update, load_drift


NOTES_CAP_CHARS = 4000
POINTER_CAP_CHARS = 60_000      # code inlined per Notes: pointer (D4)
LINT_VACUOUS = re.compile(r"grep\s+-[A-Za-z]*c[A-Za-z]*\b[^|&;]*\|\s*grep\s+-[qx]+\s+0\b")
LINT_WC_CMP = re.compile(r"\$\(\s*wc\s+-\w+\s*<[^)]*\)\"?\s*(=|==|!=)\s")
LINT_SUFFIXES = (".sh", ".py", ".md", ".json", ".conf", ".txt", ".yaml", ".yml")


def acceptance_lint(repo, phase_text, files):
    """Acceptance-command defects, zero model tokens: `reason: command or line` (advisory, no exit change)."""
    out, seen, (inline, _body) = [], set(), field_block(phase_text, "Acceptance")
    for i, (line, item) in enumerate(acceptance_lines(phase_text)):
        text, spans, not_run = line.strip(), [], []          # not_run: (why, what) of text meant to run that does not
        if not item:
            if "`" in text:
                not_run.append(("inline code on a continuation line is prose; a command goes on a list line", text))
        else:
            if inline and i == 0:                                       # an inline `Acceptance: `cmd`` runs too
                bullet = text if "`" in text else ""
            else:
                m = re.match(r"(?:[-*]|\d+\.)\s+", text)
                bullet = text[m.end():].strip() if m else ""
            spans, notes = command_spans(bullet)
            if bullet and not spans and not notes:
                not_run.append(("no backticks", bullet))
            not_run += [("inline code in a parenthesised note", n.group(1)) for n in notes]
        for why, what in not_run:
            out.append(f"not run ({why}): {what}")
        for cmd in (m.group(1) for m in spans):
            if LINT_VACUOUS.search(cmd):
                out.append(f"vacuous on empty input: {cmd}")
            if LINT_WC_CMP.search(cmd):
                out.append(f"string compare of wc output: {cmd}")
            for tok in cmd.split():
                tok = tok.strip("`'\"").strip().rstrip(";)|&")
                tok = tok[2:] if tok.startswith("./") else tok
                if (re.fullmatch(r"[A-Za-z0-9_./-]+", tok) and not tok.startswith(("-", "/", ".."))
                        and not tok.endswith("/") and ("/" in tok or tok.endswith(LINT_SUFFIXES))
                        and tok not in seen and tok not in files           # rule 4: one line per distinct token
                        and not any(f.endswith("/") and tok.startswith(f) for f in files) and not (repo / tok).exists()):
                    seen.add(tok)
                    out.append(f"names a missing file outside Files: {tok}")
    for cmd, tail in acceptance_tails(phase_text):
        if re.search(r"\bcharacterization\b", tail, re.I) and not MARKED.search(tail):
            out.append('characterization without the marker (write "(characterization)" after the command): ' + cmd)
        if re.search(r"\$\(\s*git\b", cmd):
            out.append("git inside $( ) is refused by the Claude Code worktree guard; use git diff --quiet HEAD -- "
                       "<paths> (exit 1 on a diff): " + cmd)
    return out


DIFF_CONTROL = {"&&", "||", "|", ";", "&", "(", ")", "|&", ";;"}
DIFF_SKIP_FLAGS = ("--cached", "--staged", "--no-index", "--merge-base", "--diff-filter", "-S", "-G", "--find-object")


def unchanged_pathspecs(cmd):
    """The pathspecs of each `git diff` in an acceptance command that makes the command fail when they differ from
    HEAD or from the index: `--quiet` or `--exit-code`, no revision but HEAD, nothing that narrows which changes
    count, and an exit status that decides the command's (first, or after `&&` or `;`, and followed by nothing but
    `&&` to the end, so that no later `||` or `;` overrides a failed diff). [] stands for the whole tree. A negated,
    guarded or piped git diff and pathspec magic (`:(exclude)...`) are no such requirement: this reads one shape of
    command, it does not interpret shell."""
    try:
        lexer = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return []
    segments, segment, before = [], [], None        # (the control token before, the words, the control token after)
    for tok in tokens + [None]:
        if tok is not None and tok not in DIFF_CONTROL:
            segment.append(tok)
            continue
        segments.append((before, segment, tok))
        segment, before = [], tok
    out = []
    for i, (before, words, _after) in enumerate(segments):
        if (words[:2] == ["git", "diff"] and before in (None, "&&", ";")
                and all(after in (None, "&&") for _b, _w, after in segments[i:])):
            specs = diff_specs(words[2:])
            if specs is not None:
                out.append(specs)
    return out


def diff_specs(args):
    """The pathspecs of `git diff ARGS` when it fails on any change against HEAD or the index; None otherwise."""
    if not any(a in ("--quiet", "--exit-code") for a in args):
        return None
    if any(a.startswith(DIFF_SKIP_FLAGS) for a in args):
        return None
    if "--" in args:
        cut = args.index("--")
        words, specs = [a for a in args[:cut] if not a.startswith("-")], args[cut + 1:]
        if words not in ([], ["HEAD"]):
            return None
    else:
        words = [a for a in args if not a.startswith("-")]
        specs = words[1:] if words[:1] == ["HEAD"] else words
    if any(s.startswith(":") for s in specs):
        return None
    specs = [s[2:] if s.startswith("./") else s for s in specs]
    return [] if "." in specs else specs


def spec_covers(spec, path):
    """Whether the git pathspec `spec` (relative to the repository root) matches the file `path`."""
    if any(ch in spec for ch in "*?["):
        return fnmatch.fnmatchcase(path, spec)
    spec = spec.rstrip("/")
    return path == spec or path.startswith(spec + "/")


def acceptance_conflicts(repo, plan_text):
    """{phase: [(command, [(file, phase that changes it)])]} for the acceptance commands that require an unchanged
    copy of a file this phase or an earlier one (in plan order) must change: a file named exactly in that phase's
    `Files:` and present in HEAD. The ticket's changes stay uncommitted (the owner commits), so such a command fails on
    correct work. Folders and globs in `Files:` are left out: a phase may only add files there."""
    spans, seen = [], set()
    for key, start, end in phase_spans(plan_text):
        if key not in seen:
            seen.add(key)
            spans.append((key, plan_text[start:end]))
    exact = {key: [f for f in parse_scope(text)[0] if not f.endswith("/") and not any(c in f for c in "*?[")]
             for key, text in spans}
    names = sorted({f for files in exact.values() for f in files})
    tracked = set()
    if names:
        res = run_git(["cat-file", "--batch-check=%(objecttype)"], repo, stdin="".join(f"HEAD:{n}\n" for n in names))
        if res.returncode == 0:
            kinds = res.stdout.splitlines()
            tracked = {n for n, kind in zip(names, kinds) if kind == "blob"}
    out, changed = {}, []
    for key, text in spans:
        changed += [(f, key) for f in exact[key] if f in tracked]
        for cmd, _tail in acceptance_tails(text):
            required = unchanged_pathspecs(cmd)
            hits = [(f, k) for f, k in changed
                    if any(not specs or any(spec_covers(s, f) for s in specs) for specs in required)]
            if hits:
                out.setdefault(key, []).append((cmd, hits))
    return out


def conflict_lines(conflicts, phase=None):
    """One `phase N: ...` line per conflicting command, of one phase or of all of them."""
    lines = []
    for key, items in conflicts.items():
        if phase is not None and key != phase:
            continue
        for cmd, hits in items:
            lines.append(f"phase {key}: `{cmd}` fails on correct work: "
                         + ", ".join(f"{f} (phase {k})" for f, k in hits)
                         + " must change, and the ticket's changes stay uncommitted. Check only paths no phase up to "
                           "this one changes")
    return lines


def repo_notes(repo):
    """The repository's notes for executors and reviewers (owner rules, then observations), or ''. Kept short on
    purpose."""
    path = NOTES_DIR / f"{repo_name(repo)}.md"
    if not path.is_file():
        return ""
    text = path.read_text(errors="replace").strip()
    if len(text) > NOTES_CAP_CHARS:
        text = text[:NOTES_CAP_CHARS] + "\n[notes truncated: keep repo-notes under 4000 characters]"
    return text


def repo_cases(repo):
    """The automation test-case file the repo notes' owner rules name (`Cases: <path>`), repo-relative, or None. Only
    the session changes it (the KB step): start_state hashes it with the acceptance files, so an executor edit blocks
    PASS."""
    m = re.search(r"^\s*(?:[-*]\s+)?Cases:\s*(?:`([^`\n]+)`|([^`\s]+))", owner_rules(repo), re.M)
    return (m.group(1) or m.group(2)).strip() if m else None


def notes_path(repo, plan_rel):
    """`<runs root>/notes/<ticket id>-<plan file name>`: the FOUND: facts earlier executors of that ticket recorded
    (the first 8 characters of the id)."""
    return runs_root(repo) / "notes" / f"{ticket_id(repo, plan_rel)[0][:8]}-{Path(plan_rel).name}"


def ticket_notes(repo, plan_rel):
    """The plan's ticket notes file, or ''. Capped like a pointer's code."""
    if not plan_rel:
        return ""
    try:
        path = notes_path(repo, plan_rel)
        if not path.is_file():
            return ""
        text = path.read_text(errors="replace").strip()
    except (OSError, ValueError):
        return ""
    if len(text) > POINTER_CAP_CHARS:
        text = text[:POINTER_CAP_CHARS] + f"\n[notes truncated at {POINTER_CAP_CHARS} characters]"
    return text


def pointer_definition(path, text, lines, name):
    """The lines of `name` in a source file: Python via ast; otherwise from the line defining `name` to the next
    line at its indentation or less. [] when nothing defines it."""
    if path.suffix.lower() == ".py":
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            tree = None
        if tree is not None:
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name:
                    end = getattr(node, "end_lineno", None) or node.lineno
                    return lines[node.lineno - 1:end]
            return []
    escaped = re.escape(name)
    head = re.compile(r"^\s*(?:(?:export|pub(?:\([^)]*\))?|static|async|default|unsafe|extern)\s+)*(?:(?:def|class|function|func|fn|sub|proc|method|"
                      r"interface|struct|enum|type)\s+(?:\([^)]*\)\s*)?\*?" + escaped + r"\b|(?:const|var|let)\s+"
                      + escaped + r"\s*[=:])")
    other = re.compile(r"^\s*(?:[\w$.\[\]<>*&:]+\s+)*`?" + escaped + r"`?\s*[\(=:]")
    called = re.compile(r"\b" + escaped + r"\s*[\(=:]")
    keyword = [i for i, line in enumerate(lines) if head.match(line) and called.search(line)]
    loose = [i for i, line in enumerate(lines) if called.search(line) and (other.match(line) or line.lstrip().startswith(name))
             and not re.match(r"\s*(?:return|if|elif|while|for|await|yield|throw|raise|else)\b", line)]
    for i in (keyword or loose)[:1]:
        line = lines[i]
        indent = len(line) - len(line.lstrip())
        end = i + 1
        while end < len(lines):
            nxt = lines[end]
            if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= indent:
                break
            end += 1
        return lines[i:end]
    return []


def notes_pointer_text(repo, spec):
    """The current code a Notes pointer names, or '' when it resolves to nothing (`path:name` / `path:a-b`)."""
    path_text, sep, target = spec.rpartition(":")
    if not sep or not path_text or not target:
        return ""
    rng = re.fullmatch(r"(\d+)-(\d+)", target)
    try:
        path = (Path(repo) / path_text).resolve()
        path.relative_to(Path(repo).resolve())
    except (OSError, ValueError):
        return ""
    if not path.is_file():
        return ""
    try:
        text = path.read_text(errors="replace")
    except (OSError, ValueError):
        return ""
    lines = text.splitlines()
    if rng:
        a, b = int(rng.group(1)), int(rng.group(2))
        if a < 1 or b < a or a > len(lines):
            return ""
        body = lines[a - 1:b]
    else:
        body = pointer_definition(path, text, lines, target)
    code = "\n".join(body).strip("\n")
    if not code.strip():
        return ""
    if len(code) > POINTER_CAP_CHARS:
        code = code[:POINTER_CAP_CHARS] + f"\n[pointer truncated at {POINTER_CAP_CHARS} characters]"
    return code


def record_found_notes(repo, plan_rel, log_path):
    """Append this run's `FOUND:` lines (ANSI stripped) to the plan's notes file, once each. Returns lines added."""
    if not plan_rel or not Path(log_path).is_file():
        return []
    try:
        text = ANSI.sub("", Path(log_path).read_bytes().decode("utf-8", "replace"))
    except OSError:
        return []
    found = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("FOUND:") and line not in found:
            found.append(line)
    if not found:
        return []
    try:
        path = notes_path(repo, plan_rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        existing = path.read_text(errors="replace") if path.is_file() else ""
        have = {line.strip() for line in existing.splitlines()}
        new = [line for line in found if line not in have]
        if not new:
            return []
        with open(path, "a") as fh:
            if existing and not existing.endswith("\n"):
                fh.write("\n")
            fh.write("".join(line + "\n" for line in new))
    except (OSError, ValueError):
        return []
    return new


# Drift brakes: time against the ETA --estimate stored (else the plan's ETA:), size against Size:, changed files
# against the union of its Files: and Follow-through: lists. Warn at 1.2x, block at 1.5x or at a changed file outside
# that union.
DRIFT_WARN, DRIFT_BLOCK = 1.2, 1.5
DRIFT_IDLE = 600                                       # a longer gap between checks counts only where a run covered it


def write_plan_read(root, text):
    """<runs root>/plan-reads/<hash>.md holds the approval-relevant text a plan-verifier reads; (path, hash)."""
    h = verified_hash(text)
    path = root / "plan-reads" / f"{h}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, (approval_text(text) + "\n").encode())
    return path, h


def legacy_entry(data, repo, plan_rel):
    """The 3.0.x entry this checkout kept for the plan in `data` (keyed by the ticket checkout's path), or None."""
    old = data.get(str(ticket_checkout(repo)))
    return old if isinstance(old, dict) and old.get("plan") == plan_rel else None


def ticket_entry(data, repo, plan_rel, create=False):
    """(ticket id, entry) of the plan's ticket in `data` (drift.json loaded under its lock). The entry is None for a
    ticket not recorded yet unless `create`. A new ticket adopts, once, the 3.0.x entry this checkout kept for the
    same plan (the drift clock) and the plan's 3.0.x estimate, and is marked `migrated`."""
    tid, key = ticket_id(repo, plan_rel, make=create)
    entry = (data.get("tickets") or {}).get(tid)
    if entry is None and create:
        checkout, adopted = str(ticket_checkout(repo)), {}
        if legacy_entry(data, repo, plan_rel) is not None:
            adopted = {**data.pop(checkout), "migrated": True}
            estimate = (data.get("estimates") or {}).get(plan_rel)
            if isinstance(estimate, (int, float)):
                adopted["estimate"] = estimate
        entry = data.setdefault("tickets", {})[tid] = {**adopted, "key": key, "plan": plan_rel, "checkout": checkout,
                                                       "revisions": []}
    return tid, entry


def adopt_verdict(data, entry, text):
    """3.0.5 migration: a ticket that took over its checkout's 3.0.x entry for the plan (`migrated`) and has no
    revision gets the verdict of its plan text in the repo-wide "verdicts" list as its revision 1. Another checkout
    holding the same text gets nothing: that list approved text repo-wide, and an approval now belongs to one ticket.
    Once: a ticket with a revision never adopts."""
    h = verified_hash(text)
    at = (data.get("verdicts") or {}).get(h)
    if entry.get("migrated") and not entry["revisions"] and at is not None:
        entry["revisions"].append({"n": 1, "hash": h, "at": at})


def revision_text(revision, live):
    """The text a revision approved: its plan read, else (the read is gone) the approval text of the plan on disk when
    that text is the revision's (same hash), else "": the text of another revision never stands in for it. Without a
    revision (a plan nobody approved yet), the plan on disk."""
    if revision is None:
        return live
    try:
        return revision["path"].read_text()
    except OSError:
        return approval_text(live) if live and verified_hash(live) == revision["hash"] else ""


def drift_measure(repo, base, plan_rel):
    """{path: [inserted lines, content]} since `base`: tracked changes and untracked files (not ignored ones), the plan
    excluded. The content is the file's SHA-256 (its size and mtime above 1 MB, "missing" for a deleted file), so a
    file whose text changed at the same line count differs from an earlier measure."""
    def content(path):
        try:
            st = path.stat()
        except OSError:
            return "missing"
        return file_hash(path) if st.st_size < 1_000_000 else f"{st.st_size} {st.st_mtime_ns}"
    out = {}
    for rec in run_git(["diff", "--numstat", "-z", "--no-renames", base], repo).stdout.split("\0"):   # -z: raw paths
        cols = rec.split("\t")
        if len(cols) == 3:
            out[cols[2]] = [int(cols[0]) if cols[0].isdigit() else 0, content(Path(repo) / cols[2])]
    for name in filter(None, run_git(["ls-files", "-z", "--others", "--exclude-standard"], repo).stdout.split("\0")):
        path = Path(repo) / name
        with contextlib.suppress(OSError):
            out[name] = [path.read_bytes().count(b"\n") if path.stat().st_size < 1_000_000 else 0, content(path)]
    out.pop(plan_rel, None)
    return out


def drift_base(repo, base):
    """The newest commit since `base` that another local or remote branch has (upstream work pulled in), else `base`."""
    cur = git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    own = run_git(["rev-list", "HEAD", f"^{base}", "--not", f"--exclude={cur}", "--branches", f"--exclude=*/{cur}",
                   "--remotes"], repo).stdout.split()
    new = run_git(["rev-list", "--topo-order", "HEAD", f"^{base}"], repo).stdout.split()
    return next((c for c in new if c not in own), base)


def run_ticket(state, ids):
    """The ticket id of a run's state: its `ticket`, else (a run of 3.0.x) the id its repo and plan make, when that
    folder exists. `ids` caches checkout ids per path."""
    if state.get("ticket"):
        return state["ticket"]
    repo = str(state.get("repo") or "")
    if not repo or not Path(repo).is_dir():
        return None
    if repo not in ids:
        ids[repo] = checkout_id(Path(repo))
    return ticket_hash(ids[repo], state["plan"])[0]


def run_cover(root, tid, plan_rel, t0, t1):
    """Seconds of gap t0..t1 covered by the longest executor run of this ticket; an open run (no report) counts up to 30m."""
    best, ids = 0.0, {}
    for run, st in records.run_records(root, "state.json"):
        if st.get("plan") != plan_rel or run_ticket(st, ids) != tid or st.get("mode") == "session":
            continue                       # --begin: the session's own work
        with contextlib.suppress(KeyError, TypeError):
            meta = records.read_json(run / "meta.json")
            secs = (meta["seconds"] if meta else 0 if (run / "report.md").exists()
                    else parse_wall("30m") if pid_alive(st["pid"]) else 0)      # a killed run covers nothing
            best = max(best, min(st["started"] + secs, t1) - max(st["started"], t0))
    return best


def drift_check(repo, plan_rel, text, approval="", register=False):
    """(level, line, previous level) of the plan's ticket, and the clock ticks. Files, Size and Tier come from the
    ticket's newest approved revision, the ETA from its --estimate, else from the plan on disk (`text`), which Passes
    changes outside the approval. Silent (level None) for a plan with no Tier: line, or with no clock yet unless
    `register`: a gated run is about to start, and the checkout's HEAD and uncommitted files become the base. With an
    approval at BLOCK, the block lifts until a measure grows 50% more or another file outside Files changes."""
    root = runs_root(repo, make=register)
    if not root.is_dir():
        return None, "", None
    with drift_update(root) as data:      # held from the load to the save: a concurrent approval survives
        tid, entry = ticket_entry(data, repo, plan_rel)
        basis = revision_text(current_revision(root, entry, text), text)
        if not re.search(r"^Tier:", basis, re.M) or not (register or entry and "base" in entry):
            return None, "", None
        if entry is None:
            tid, entry = ticket_entry(data, repo, plan_rel, create=True)
        checkout, now = ticket_checkout(repo), time.time()
        if "base" not in entry:
            base = git(checkout, "rev-parse", "HEAD").strip()
            entry.update(base=base, elapsed=0.0, last=now, pre=drift_measure(checkout, base, plan_rel))
        if entry.get("reported"):                      # --report wrote the test report: the clock stopped
            return None, f"DRIFT OFF {plan_rel}: the test report is written; the drift clock stopped", entry.get("level")
        gap = now - entry["last"]
        entry["elapsed"] += gap if 0 < gap < DRIFT_IDLE else run_cover(root, tid, plan_rel, entry["last"], now)
        entry["last"] = now
        pre = entry.get("pre") or {}
        measure = drift_measure(checkout, drift_base(checkout, entry["base"]), plan_rel)
        # A file changed since the clock started when its content differs (a clock started by 3.3.0 or earlier kept
        # inserted lines alone, and compares those); it adds the lines inserted beyond the clock's start.
        was = lambda n: pre[n] if isinstance(pre[n], list) else [pre[n], None]
        changed = {n: max(v[0] - was(n)[0], 0) if n in pre else v[0] for n, v in measure.items()
                   if n not in pre or (v != pre[n] if isinstance(pre[n], list) else v[0] != pre[n])}
        files = [f for n in dict.fromkeys(key for key, _, _ in phase_spans(basis))     # every heading level
                 for f in parse_files(extract_phase(basis, n))]
        outside = sorted(n for n in changed if not in_scope(n, files))
        have = {"time": entry["elapsed"] / 60, "size": sum(changed.values())}
        want = {"time": entry.get("estimate") or plan_number(text, "ETA"), "size": plan_number(basis, "Size")}

        def level_of(ok):
            if set(outside) - set(ok.get("files", [])) or any(
                    want[k] and have[k] >= DRIFT_BLOCK * want[k] and (k not in ok or have[k] >= 1.5 * ok[k]) for k in have):
                return "BLOCK"
            return "WARN" if any(want[k] and have[k] >= DRIFT_WARN * want[k] for k in have) else "OK"

        level = level_of(entry.get("ok") or {})
        if level == "BLOCK" and approval:
            entry["ok"] = dict(have, files=outside)
            level = level_of(entry["ok"])
        prev, entry["level"] = entry.get("level"), level
        parts = [f"{k} {have[k]:.0f}/{want[k]} {unit} ({have[k] / want[k]:.2f}x)"
                 for k, unit in (("time", "min"), ("size", "lines")) if want[k]]
        parts.append(f"changed outside Files: {', '.join(outside)}" if outside else "every changed file is in Files")
        line = f"DRIFT {level} {plan_rel}: {'; '.join(parts)}"
        if level == "BLOCK":
            line += ". Stop, report to the owner and ask; continue only with --user-approved \"<the owner's words>\""
        return level, line, prev


def legacy_closure_key(repo, plan_rel):
    """The "reports" key 3.0.4 and 3.0.5 wrote for a closed plan: the ticket checkout and the plan."""
    return f"{ticket_checkout(repo).resolve()}::{plan_rel}"


def mark_reported(repo, plan_rel, locked=False):
    """Close the plan's ticket: --report wrote the test report, so the ticket refuses new runs and its drift clock
    stops. False when no gated run registered a drift clock for it. locked: the caller holds drift.lock."""
    with drift_update(runs_root(repo), locked=locked) as data:
        entry = ticket_entry(data, repo, plan_rel, create=True)[1]
        entry["closed"] = time.time()
        if "base" not in entry:
            return False
        entry["reported"] = entry["closed"]
        return True


def closed_refusal(repo, plan_rel):
    """The refusal text when the test report of the plan's ticket is written, else None. A closure that 3.0.3 or
    earlier recorded is keyed by the plan alone and still closes that plan in every checkout; 3.0.4 and 3.0.5 keyed
    it by the ticket checkout and the plan."""
    data = load_drift(runs_root(repo))
    reports = data.get("reports") or {}
    entry = (data.get("tickets") or {}).get(ticket_id(repo, plan_rel)[0]) or {}
    if entry.get("closed") or legacy_closure_key(repo, plan_rel) in reports or plan_rel in reports:
        return (f"REFUSED: the test report of {plan_rel} is written (--report): the plan is closed; DAT fixes "
                "take the small-fix path, new work takes a new plan")
    return None


def plan_gates(repo, plan_rel, text, approval):
    """(exit code, refusal, revision) before --begin or an executor run. Exit code 10 when the plan's test report is
    written (checked first, so an edited closed plan reads as closed, not as unapproved), 11 when this plan text is no
    approved revision of the plan's ticket (no owner words satisfy it, --user-approved included), 10 at a DRIFT
    BLOCK, else None. The revision is the ticket's newest one with this text, as {"ticket", "n", "hash", "path"}."""
    closed = closed_refusal(repo, plan_rel)
    if closed:
        return 10, closed, None
    root, h = runs_root(repo), verified_hash(text)
    with drift_update(root) as data:
        legacy = legacy_entry(data, repo, plan_rel) is not None and h in (data.get("verdicts") or {})
        tid, entry = ticket_entry(data, repo, plan_rel, create=legacy)
        if entry is not None:
            adopt_verdict(data, entry, text)
        rev = current_revision(root, entry, text)
    if rev is None or rev["hash"] != h:
        return 11, ("REFUSED: this plan text is no approved revision of this ticket (each checkout and worktree has "
                    "its own approvals). Run --lint (it writes the plan read and prints PLAN-READ), give that read to "
                    "the plan-verifier agent and record its answer (it quotes the PLAN-HASH) with --plan-verdict "
                    "FILE; no --user-approved words satisfy this gate"), None
    # The approved text is this plan's approval text (it hashes to the revision); its stored read, the copy the
    # verifier read, must still hold exactly those bytes. A run's snapshots and the phase it executes come from it.
    approved = approval_text(text)
    try:
        stored = rev["path"].read_bytes()
    except OSError:
        return 11, (f"REFUSED: the plan read {rev['path']} (PLAN-HASH {h}) of the approved revision is gone or "
                    "unreadable: the run, its review and its report read the approved text from it. Run --lint to "
                    "write it again from the plan, then dispatch again"), None
    if stored != (approved + "\n").encode():
        return 11, (f"REFUSED: the plan read {rev['path']} (PLAN-HASH {h}) no longer holds the text its approval "
                    "recorded: it was changed after the APPROVE. Run --lint to write it again from the plan, then "
                    "dispatch again"), None
    revision = {"ticket": tid, **rev, "text": approved}
    level, line, _ = drift_check(repo, plan_rel, text, approval, register=True)
    return (10, f"REFUSED: {line}", revision) if level == "BLOCK" else (None, "", revision)


def cmd_drift(args):
    repo = repo_root(args.repo or os.getcwd())
    _plan, plan_rel, text = read_plan(repo, args.plan)
    level, line, _ = drift_check(repo, plan_rel, text)
    print(line or "DRIFT: silent (the plan has no Tier: line, or no gated run in this checkout)")
    return 10 if level == "BLOCK" else 0


def cmd_drift_hook():
    """PostToolUse hook: tick the drift clock of this checkout's tickets; print only when a drift level changes.
    Never fails the tool call."""
    try:
        cwd = str(json.load(sys.stdin).get("cwd") or os.getcwd())
        res = run_git(["rev-parse", "--show-toplevel"], cwd, timeout=5)
        if res.returncode != 0:
            return 0
        repo = Path(res.stdout.strip())
        tickets = list((load_drift(runs_root(repo, make=False)).get("tickets") or {}).values())
        prefix, lines = f"{checkout_id(repo, make=False)}::", []
        for entry in tickets:
            if not (entry["key"].startswith(prefix) and "base" in entry):
                continue
            try:                  # each ticket on its own: one whose plan file is gone stops no other ticket's clock
                level, line, prev = drift_check(repo, entry["plan"], (repo / entry["plan"]).read_text(errors="replace"))
            except (Exception, SystemExit):
                continue
            if level and level != prev:
                lines.append(line)
        if lines:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "\n".join(lines)}}))
    except (Exception, SystemExit):
        pass
    return 0


def cmd_plan_verdict(args):
    """Record the plan-verifier's answer; only an APPROVE of a plan read (`PLAN-HASH:`) of this plan's current text opens
    --begin and executor runs, and only for the text of that read. The approval is the next revision of the plan's
    ticket (an approval of a text approved before adds none and reports the revision that holds it). Either way the
    approved revision becomes the ticket's newest approved one (`last_approved`)."""
    repo = repo_root(args.repo or os.getcwd())
    _plan, plan_rel, text = read_plan(repo, args.plan)
    try:
        answer = Path(args.plan_verdict).read_text(errors="replace")
    except OSError as exc:
        die(f"cannot read {args.plan_verdict}: {exc}")
    # Exactly one VERDICT line and one PLAN-HASH line: a second one (a quote of an earlier answer, a second block)
    # leaves the answer ambiguous, so nothing is recorded.
    verdicts = re.findall(r"^\W*VERDICT:\W*(APPROVE|REVISE)\b", answer, re.M)
    if not verdicts:
        die(f"no `VERDICT: APPROVE` or `VERDICT: REVISE` line in {args.plan_verdict}")
    if len(verdicts) > 1:
        die(f"{args.plan_verdict} holds {len(verdicts)} VERDICT lines; the answer must hold exactly one: nothing "
            "recorded")
    if verdicts[0] == "REVISE":
        die(f"plan verdict REVISE for {plan_rel}: nothing recorded; revise the plan and ask the verifier again", code=1)
    hashes = re.findall(r"^\W*PLAN-HASH:\s*([0-9a-f]{16})\b", answer, re.M)
    if not hashes:
        die(f"no `PLAN-HASH: <hash>` line in {args.plan_verdict}: the answer must quote the plan read it judged "
            "(--lint prints it)")
    if len(hashes) > 1:
        die(f"{args.plan_verdict} holds {len(hashes)} PLAN-HASH lines; the answer must quote exactly one plan read: "
            "nothing recorded")
    h, root = hashes[0], runs_root(repo)
    read = root / "plan-reads" / f"{h}.md"
    if not read.is_file():
        die(f"no plan read for {h} in {read.parent}: run --lint on the plan and ask the verifier to judge "
            "that read")
    if hashlib.sha256(read.read_bytes().removesuffix(b"\n")).hexdigest()[:16] != h:
        die(f"{read} no longer hashes to its name: it was changed after --lint wrote it; run --lint again")
    if verified_hash(text) != h:
        die(f"the verdict quotes the plan read {h}, but {plan_rel} now hashes to {verified_hash(text)}: run --lint on "
            "this plan and have that read judged")
    conflicts = conflict_lines(acceptance_conflicts(repo, approval_text(text)))
    if conflicts:
        die("REFUSED: nothing recorded; an acceptance check fails on correct work. Fix the plan, run --lint and have "
            "the new read judged:\n" + "\n".join(f"ACCEPTANCE CONFLICT: {line}" for line in conflicts))
    with drift_update(root) as data:
        tid, entry = ticket_entry(data, repo, plan_rel, create=True)
        rev = next((r for r in reversed(entry["revisions"]) if r["hash"] == h), None)
        if rev is None:
            rev = {"n": len(entry["revisions"]) + 1, "hash": h, "at": time.time()}
            entry["revisions"].append(rev)
        entry["last_approved"] = rev["n"]
    print(f"plan verdict APPROVE recorded: revision {rev['n']} of ticket {tid[:8]} ({plan_rel}); plan read {read} "
          "(a later edit of the approval-relevant text needs a new verdict)")
    return 0


def plan_run_records(root, tid, plan_rel):
    """[(state, meta)] of the ticket's runs in this runs root, oldest first (records.plan_run_records, with the
    dispatcher's run_ticket so a 3.0.x run, which names no ticket, still counts)."""
    return records.plan_run_records(root, tid, plan_rel, run_ticket)


def ticket_approved(root, tid, text):
    """(approved text, revision) of the ticket's current approved revision (current_revision): the one the plan text on
    disk (`text`) holds, else the newest approved one (approved last); the text on disk and None when the ticket has
    no revision."""
    rev = current_revision(root, (load_drift(root).get("tickets") or {}).get(tid), text)
    return revision_text(rev, text), rev
