"""The checks before a run: acceptance conflicts, the repository and ticket notes, the plan read and the approved
revision."""
import ast
import fnmatch
import hashlib
import os
import re
import shlex
import time
from pathlib import Path

from . import records
from .plan import (acceptance_tails, approval_key, approval_text, current_revision, parse_scope, phase_spans,
                   verified_hash)
from .base import (NOTES_DIR, checkout_id, die, git, owner_rules, read_plan, repo_name, repo_root, run_git,
                   runs_root, ticket_checkout, ticket_hash, ticket_id, write_atomic)
from .executors import ANSI
from .store import drift_update, load_drift


NOTES_CAP_CHARS = 4000
POINTER_CAP_CHARS = 60_000      # code inlined per Notes: pointer (D4)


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


def write_plan_read(root, text):
    """<runs root>/plan-reads/<hash>.md holds the approval-relevant text a plan-verifier reads; (path, hash)."""
    h = verified_hash(text)
    path = root / "plan-reads" / f"{h}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, (approval_text(text) + "\n").encode())
    return path, h


def ticket_entry(data, repo, plan_rel, create=False):
    """(ticket id, entry) of the plan's ticket in `data` (drift.json as loaded; under its lock when `create`). The
    entry is None for a ticket not recorded yet unless `create`."""
    tid, key = ticket_id(repo, plan_rel, make=create)
    entry = (data.get("tickets") or {}).get(tid)
    if entry is None and create:
        entry = data.setdefault("tickets", {})[tid] = {"key": key, "plan": plan_rel,
                                                       "checkout": str(ticket_checkout(repo)), "revisions": []}
    return tid, entry


def record_base(repo, plan_rel):
    """Record the checkout's HEAD as the ticket's base before its first gated run: the report measures the ticket's
    test lines from it and looks for the ticket's pull requests among the commits since."""
    with drift_update(runs_root(repo)) as data:
        entry = ticket_entry(data, repo, plan_rel, create=True)[1]
        if "base" not in entry:
            entry["base"] = git(ticket_checkout(repo), "rev-parse", "HEAD").strip()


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


def keep_approval(repo, plan_rel, text):
    """Record the plan text as a revision of its own that keeps the APPROVE of the ticket's newest approved revision,
    when no revision holds the text but it has that revision's approval key (plan.approval_key), read from that
    revision's plan read while the read still holds what its APPROVE covered: an edit outside the ticket record, the
    Test plan and the phases' requirements needs no new verdict. The new revision gets its plan read,
    becomes the newest approved one and names in `kept` the verified revision that the report diffs it against. The
    readers of the plan's approval (the run gate, --phases and --report) call it first."""
    root = runs_root(repo, make=False)
    if not root.is_dir():
        return
    with drift_update(root) as data:
        entry = ticket_entry(data, repo, plan_rel)[1]
        rev = current_revision(root, entry, text)
        if rev is None or rev["hash"] == verified_hash(text):
            return
        approved = revision_text(rev, text)
        if verified_hash(approved) != rev["hash"] or approval_key(text) != approval_key(approved):
            return
        kept = next(r for r in entry["revisions"] if r["n"] == rev["n"]).get("kept", rev["n"])
        _path, h = write_plan_read(root, text)
        entry["revisions"].append({"n": len(entry["revisions"]) + 1, "hash": h, "at": time.time(), "kept": kept})
        entry["last_approved"] = len(entry["revisions"])


def plan_gates(repo, plan_rel, text):
    """(exit code, refusal, revision) before --begin or an executor run: exit code 11 when this plan text is no approved
    revision of the plan's ticket and keeps no approval (keep_approval; no owner words satisfy it, --user-approved
    included), else None. The revision is the ticket's newest one with this text, as {"ticket", "n", "hash", "path",
    "text"}."""
    keep_approval(repo, plan_rel, text)
    root, h = runs_root(repo), verified_hash(text)
    tid, entry = ticket_entry(load_drift(root), repo, plan_rel)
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
    return None, "", {"ticket": tid, **rev, "text": approved}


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
        die(f"no `VERDICT: APPROVE` or `VERDICT: REVISE` line in {args.plan_verdict}: give the plan verifier's answer "
            "as it gave it")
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
          "(a later edit of the ticket record, the Test plan or a phase's requirements needs a new verdict)")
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
