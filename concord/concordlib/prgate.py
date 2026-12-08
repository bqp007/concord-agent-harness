"""The PR gate's rules: which runs and reviews cover each file at a head, the open findings, the coverage that carries,
and the recorded evaluation."""
import contextlib
import hashlib
import json
import secrets
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .plan import current_revision
from .records import pr_key, read_json, run_records
from .base import PR_TIMEOUT, _trim, die, run_git
from .tree import read_blobs, temporary_index, tree_states, TreeError
from .store import append_record, ledger_add, ledger_key, ledger_lock, load_drift, load_ledger, save_ledger
from .tiers import (TIER_NAME, TIER_RANK, other_family, required_tier_rank, review_counts, reviewed_base,
                    reviewer_rank, risk_floor)
from .gates import POINTER_CAP_CHARS, revision_text
from .diffs import diff_names, is_binary_change
from .schema import DELTA_SEVERITIES, GATE_SEVERITIES, REVIEW_OPEN_STATUSES
from .suite import gate_lines, repo_suite, suite_record


def pr_counted_tier(meta, reviewer):
    """The tier a PR review counts at: the lower of the tier it ran at and its reviewer's rank. Owner words never raise it."""
    return min(TIER_RANK.get(meta.get("tier"), TIER_RANK["medium"]), reviewer_rank(reviewer))


def pr_ledger_extra(meta, reviewer):
    """What a PR review stamps on each finding it opens: the diff identity and the tier it counted at."""
    if meta.get("kind") != "pr-review":
        return None
    return {"head": meta.get("head"), "merge_base": meta.get("merge_base"), "counted": pr_counted_tier(meta, reviewer),
            "review_files": list(meta.get("files") or []), "pr_files": list(meta.get("pr_files") or [])}


def is_ancestor(repo, a, b):
    """True when commit a is an ancestor of (or equal to) commit b; a missing commit is False, never an error."""
    if not a or not b:
        return False
    try:
        res = subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", a, b], capture_output=True,
                             timeout=PR_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return res.returncode == 0


def pr_apply_answer(repo, root, meta, run_id, reviewer, result, entry):
    """A PR review's resolutions and hunks. An entry fixed=yes with evidence (no entry of the same answer saying
    otherwise) for a finding the packet listed (its files hold the finding's scope within the diff, and a MEDIUM only in
    a delta) is stored beside the finding, under the PR's ledger lock; whether it counts is the history rule
    (pr_finding_resolution). A hunk of a delta is explained only by a finding this answer closes and only when the hunk's
    file lies in that finding's scope (pr_finding_files: its file, the files of the review that raised a clause FAIL, or
    the whole diff for a path that names no file of it); a file is covered by the delta only when each of its hunks is
    explained. Stores the closed ids, the explained files and the base branch of the diff identity (pr_valid_entries) on
    the entry."""
    head, mb, key = meta.get("head"), meta.get("merge_base"), ledger_key(meta)
    entry["base"] = meta.get("base")
    review_files, diff_files = set(meta.get("files") or []), set(meta.get("pr_files") or [])
    answers = {}
    for r in result.get("resolutions") or []:
        answers.setdefault(r["finding"], []).append(r)
    closed = {}
    with ledger_lock(root, key):
        ledger = load_ledger(root, key)
        for f in ledger["findings"]:
            rs = answers.get(f.get("id"))
            if not rs or f.get("severity") not in (DELTA_SEVERITIES if meta.get("since") else GATE_SEVERITIES):
                continue
            if not all(r["fixed"] == "yes" and r["evidence"] for r in rs):
                continue
            if (not pr_finding_listed(pr_with_origin(root, f), diff_files, review_files)
                    or pr_finding_resolution(repo, pr_with_origin(root, f), head)):
                continue                   # the packet did not list it, or it is already resolved at this head
            f.setdefault("resolutions", []).append({"run": run_id, "head": head, "merge_base": mb,
                                                    "reviewer": reviewer, "evidence": rs[0]["evidence"]})
            if pr_finding_resolution(repo, pr_with_origin(root, f), head):       # a resolution counts only on the history that holds it
                closed[f["id"]] = f
        if any(answers.get(f.get("id")) for f in ledger["findings"]):
            save_ledger(root, ledger)
    entry["closed"] = sorted(closed)
    if meta.get("since"):
        hunks = meta.get("hunks") or {}
        explained, listed = {}, {}
        for h in result.get("hunks") or []:
            listed[h["hunk"]] = listed.get(h["hunk"], 0) + 1
            if h["hunk"] in hunks and h["explained_by"] in closed:
                scope = pr_finding_files(pr_with_origin(root, closed[h["explained_by"]]), diff_files)
                if scope is None or hunks[h["hunk"]]["file"] in scope:      # a fix of a.py explains no hunk of b.py
                    explained[h["hunk"]] = h["explained_by"]
        for hid, count in listed.items():              # a hunk listed more than once is unexplained
            if count > 1:
                explained.pop(hid, None)
        by_file = {}
        for hid, info in hunks.items():
            by_file.setdefault(info["file"], []).append(hid)
        files = [f for f, ids in by_file.items() if all(i in explained for i in ids)]
        entry["explained_files"] = sorted(files)


def pr_files_at(repo, mb, head):
    """The files of the PR diff at `head` (merge base to head, renames listed as a delete and an add)."""
    return sorted(diff_names(repo, [mb, head], no_renames=True))


def pr_entries(root, n, slug):
    """Every recorded review of PR n of the repository `slug` that counts (review_counts), oldest first, each with its
    run's diff identity and scope."""
    out = []
    for run, meta in run_records(root, pattern=f"pr{n}-*"):
        if (meta.get("pr") != n or meta.get("kind") != "pr-review" or not meta.get("head")
                or str(meta.get("slug") or "").lower() != (slug or "").lower()):
            continue
        for rev in meta.get("reviews") or []:
            if review_counts(rev):
                out.append({**rev, "meta": meta, "head": meta["head"], "merge_base": meta.get("merge_base"),
                            "run": meta.get("run_id") or run.name,
                            "counted": pr_counted_tier(meta, rev.get("reviewer")),
                            "scope": meta.get("files") or [], "since": meta.get("since"),
                            "delta_files": meta.get("delta_files") or []})
    return sorted(out, key=lambda e: str(e.get("at") or ""))


def pr_range_states(repo, mb, head):
    """(written, deleted, moves). written: {path: {SHA-256 of a version that a commit of the PR (merge base to head; a
    merge commit adds none) wrote to the path: the set of Git modes it was written with}}; a deletion adds "missing" with
    no mode. A symlink's version is its target text, the hash file_identity takes of a link. deleted: {path: {SHA-256 of
    each blob a commit of the PR deleted}}. moves: {path: {(state before, state after): the commit that made this
    transition}}, a state being (SHA-256, Git mode), ("missing", None) where the path is absent and ("other", mode) for an
    entry that is no file or link (pr_blob_state's states)."""
    res = run_git(["log", "--raw", "--no-renames", "--no-abbrev", "-z", "--format=%H", f"{mb}..{head}"], repo,
                  timeout=PR_TIMEOUT, text=False)
    if res.returncode != 0:
        die(f"git log {mb[:8]}..{head[:8]} failed: {res.stderr.decode('utf-8', 'replace').strip()}", code=3)
    file_modes = ("100644", "100755", "120000")
    recs, tokens, i, commit = [], res.stdout.split(b"\0"), 0, ""
    while i + 1 < len(tokens):                 # a commit, or ":<mode> <mode> <sha> <sha> <status>" and its path
        rec = tokens[i].lstrip(b"\n")
        if not rec.startswith(b":"):
            commit, i = rec.decode(), i + 1
            continue
        old_mode, mode, old_sha, sha, status = rec[1:].decode().split()
        recs.append((tokens[i + 1].decode("utf-8", "surrogateescape"), old_mode, old_sha, mode, sha, status, commit))
        i += 2
    states, deleted, moves = {}, {}, {}
    shas = list(dict.fromkeys(x for _p, om, osha, m, sha, _s, _c in recs for x, xm in ((osha, om), (sha, m)) if xm in file_modes))
    try:
        digest = {sha: hashlib.sha256(data).hexdigest() for sha, data in read_blobs(repo, shas, PR_TIMEOUT).items()}
    except TreeError as exc:
        die(f"git cat-file --batch failed: {exc}", code=3)

    def state(mode, sha):
        if mode == "000000":
            return ("missing", None)
        return (digest[sha], mode) if mode in file_modes else ("other", mode)
    for path, old_mode, old_sha, mode, sha, status, commit in recs:
        if status == "D":
            states.setdefault(path, {})
            states[path]["missing"] = set()
            if old_mode in file_modes:
                deleted.setdefault(path, set()).add(digest[old_sha])
        elif mode in file_modes:
            states.setdefault(path, {}).setdefault(digest[sha], set()).add(mode)
        moves.setdefault(path, {})[state(old_mode, old_sha), state(mode, sha)] = commit
    return states, deleted, moves


def pr_attributable_runs(repo, root, mb, head):
    """The Concord runs that produced this PR, decided by content. A run counts for a file it changed, created or
    deleted when a state it left the file in (its end hash or the state a regrade graded, run_versions; "missing" after
    a deletion) is a version that a commit
    of the PR wrote, or when it is the state that another run counting for the file started from (that run's start
    copy hash): its work reached the PR through that run. A run below Risk medium counts only on an exact transition,
    because it can lower a tier: a deletion whose deleted blob is the run's start copy, or a version written with the
    Git mode of the run's end kind and executable bit; a missing kind, bit or start copy never matches. Branch names
    and start commits play no part: a merge of the
    base branch keeps a run, and so does a rebase onto a base that left the run's files alone (a rebase onto a base
    that changed such a file writes a version the run never left, so the run no longer counts for that file); a run
    whose work is not in the PR's commits gives no tier, whatever branch it ran on. A run counts for the PR when it
    counts for one of its files. A file whose counting runs are all below Risk medium keeps a tier below medium
    only when pr_runs_cover finds a chain of the PR's own commit transitions from the merge base to the head, each one
    made exactly by a counting run whose unforced PASS judged that candidate; otherwise it is medium (a low run cannot
    lower the tier of work done before it, after it, or beside it, nor can a run that failed or whose PASS was forced).
    Returns ({path: highest Risk rank
    of a run counting for it}, [meta of each run counting for a file], {path: ids of the runs counting for it})."""
    metas, owner = [], []                      # one entry per state a run left its files in; owner: the run's meta
    for _run, m in run_records(root):
        if m.get("kind") != "pr-review" and m.get("plan") is not None:
            versions = run_versions(m)
            metas += versions
            owner += [m] * len(versions)
    states, deleted, moves = pr_range_states(repo, mb, head)
    touched = [{f: (m.get("end_hashes") or {}).get(f) for key in ("changed", "created", "deleted")
                for f in m.get(key) or []} for m in metas]

    def exact(m, f, end):                      # a below-medium run: the PR made this very transition
        if end == "missing":
            return (m.get("backup_hashes") or {}).get(f) in deleted.get(f, ())
        kind, exe = (m.get("end_kinds") or {}).get(f), (m.get("end_exec") or {}).get(f)
        want = "120000" if kind == "link" else ("100755" if exe else "100644") if kind == "file" and exe is not None else None
        return want in states.get(f, {}).get(end, ())
    counts = {}                                # path -> indexes of the runs counting for it
    for i, ends in enumerate(touched):
        for f, end in ends.items():
            if end in states.get(f, ()) and (TIER_RANK.get(metas[i].get("risk"), TIER_RANK["medium"]) >= TIER_RANK["medium"]
                                             or exact(metas[i], f, end)):
                counts.setdefault(f, set()).add(i)
    grew = True
    while grew:                                # the run whose end state a counted run started from counts too
        grew = False
        for i, ends in enumerate(touched):
            for f, end in ends.items():
                if end and i not in counts.get(f, ()) and any(
                        (metas[j].get("backup_hashes") or {}).get(f) == end for j in counts.get(f, ())):
                    counts[f].add(i)
                    grew = True
    ranks, runs = {}, []
    for i, m in enumerate(metas):
        files = [f for f, idx in counts.items() if i in idx]
        if files:
            if not any(r is owner[i] for r in runs):
                runs.append(owner[i])
            for f in files:
                ranks[f] = max(ranks.get(f, 0), TIER_RANK.get(m.get("risk"), TIER_RANK["medium"]))
    for f, rank in ranks.items():              # a tier below medium needs the runs to account for the whole change
        if rank < TIER_RANK["medium"] and not pr_runs_cover(repo, mb, head, f, [metas[i] for i in counts[f]
                                                                                if metas[i].get("_passed")], moves):
            ranks[f] = TIER_RANK["medium"]
    return ranks, runs, {f: sorted({str(owner[i].get("run_id")) for i in idx}) for f, idx in counts.items()}


def run_versions(m):
    """A run as each of its graded candidates left its files: the run itself (its end state from the files after the
    run), then one copy of it per regrade that recorded its states (--grade), whose start and end are the start tree
    and that candidate, so the work a regrade graded counts for the run, at its Risk and with its plan. `_passed` marks
    the version whose candidate the run's PASS judged (verdict_candidate): the first one when no regrade graded that
    candidate, else that regrade. A run without a PASS, with a PASS bound to no candidate, or with a forced PASS
    (`verdict_forced`: the grading did not support it) has no passed version."""
    def kind(mode):
        return "link" if mode == "120000" else "file" if mode in ("100644", "100755") else "other"
    passed = m.get("verdict_candidate") if m.get("verdict") == "PASS" and not m.get("verdict_forced") else None
    regraded = [g.get("candidate") for g in m.get("graded") or []]
    out = [dict(m, _passed=bool(passed) and passed not in regraded)]
    for g in m.get("graded") or []:
        if not g.get("states"):
            continue
        v = dict(m, changed=[], created=[], deleted=[], end_hashes={}, end_kinds={}, end_exec={}, backup_hashes={},
                 start_kinds={}, start_exec={}, _passed=bool(passed) and g.get("candidate") == passed)
        for f, (start, start_mode, end, end_mode) in g["states"].items():
            if start == "missing":
                v["created"].append(f)
            else:
                v["backup_hashes"][f], v["start_kinds"][f] = start, kind(start_mode)
                v["start_exec"][f] = start_mode == "100755"
                (v["deleted"] if end == "missing" else v["changed"]).append(f)
            v["end_hashes"][f], v["end_exec"][f] = end, end_mode == "100755"
            v["end_kinds"][f] = "missing" if end == "missing" else kind(end_mode)
        out.append(v)
    return out


def pr_blob_state(repo, rev, f):
    """(SHA-256 of the content, Git mode) of path f at rev; ("missing", None) when rev has no such file. The path is
    literal (no pathspec magic) and the listed entry must be that very path."""
    res = run_git(["--literal-pathspecs", "ls-tree", "-z", rev, "--", f], repo, timeout=PR_TIMEOUT, text=False)
    rec = ""
    if res.returncode == 0:
        for r in res.stdout.split(b"\0"):
            meta, _, path = r.decode("utf-8", "surrogateescape").partition("\t")
            if path == f:
                rec = meta
                break
    if not rec:
        return "missing", None
    mode, kind, sha = rec.split()
    blob = run_git(["cat-file", "blob", sha], repo, timeout=PR_TIMEOUT, text=False) if kind == "blob" else None
    if blob is None or blob.returncode != 0:
        return "other", mode
    return hashlib.sha256(blob.stdout).hexdigest(), mode


def reached(links, start):
    """The states that `links` ({state: the states right after it}) lead to from `start`, itself included."""
    seen, todo = {start}, [start]
    while todo:
        for end in links.get(todo.pop(), ()):
            if end not in seen:
                seen.add(end)
                todo.append(end)
    return seen


def pr_runs_cover(repo, mb, head, f, metas, moves):
    """True when the runs that count for file f account for its whole change from the merge base to the head through the
    PR's own history: a chain of transitions that commits of the PR made (`moves`, pr_range_states) leads from the
    file's merge-base state to its head state, and each of them is exactly the transition of one of `metas` (the
    caller passes the runs whose PASS judged that candidate): the run started from the state the commit found and
    ended in the state the commit wrote. A state is the content hash with the Git mode ("missing" with no mode when
    the file is absent). A run's start state is its start copy hash with the mode of its start kind and executable bit,
    or "missing" for a file it created; a run recorded without that kind and bit has no usable start (it never lets a
    file drop below medium), and a start copy that follows a symlink never matches a link. A run's end state is its end
    hash with the mode of its end kind and executable bit. A change that a merge commit alone made is no transition, so
    it keeps the file at medium."""
    def mode_of(kind, exe):
        return "120000" if kind == "link" else ("100755" if exe else "100644") if kind == "file" and exe is not None else None
    base, goal = pr_blob_state(repo, mb, f), pr_blob_state(repo, head, f)
    made, edges = moves.get(f, {}), {}
    for m in metas:
        start = (m.get("backup_hashes") or {}).get(f)
        if start is not None:
            kind, exe = (m.get("start_kinds") or {}).get(f), (m.get("start_exec") or {}).get(f)
            if kind is None or exe is None:
                continue
            start = (start, mode_of(kind, exe))
        elif f in (m.get("created") or []):
            start = ("missing", None)
        else:
            continue
        end = (m.get("end_hashes") or {}).get(f)
        if end is not None:
            end = (end, None if end == "missing" else mode_of((m.get("end_kinds") or {}).get(f), (m.get("end_exec") or {}).get(f)))
            if (start, end) in made:            # a run's transition counts only where a commit of the PR made it
                edges.setdefault(start, set()).add(end)
    return goal in reached(edges, base)


def pr_needed_tiers(repo, files, ranks):
    """{path: needed tier rank}: the highest Risk of an attributable run that touched it, medium when none did, never
    below the repo-notes floor."""
    need = {}
    for f in files:
        rank = ranks.get(f, TIER_RANK["medium"])
        floor = risk_floor(repo, [f])[0]
        need[f] = max(rank, TIER_RANK[floor]) if floor else rank
    return need


def pr_finding_files(f, diff_files):
    """The files of the PR diff that a finding's scope names, or None when it names no file of the diff and so stands for
    the whole diff (`scope_all`). The scope is the finding's file, or the files of the review that recorded a clause
    FAIL; a file that left the diff drops out. A scope path resolves against the originating review's file list
    (`_origin`) first: a path in it is that file; else an a/ or b/ path whose remainder is in it maps to the remainder.
    Without that list a path in the diff is that file, an a/ or b/ path whose remainder is in the diff maps there (both
    are kept when the literal path is in the diff too), and any other path stands for the whole diff."""
    diff = set(diff_files)
    # an entry recorded before `scope_all` stored the diff's files of its head for a path outside the diff: a path
    # that is not in its own scope stands for the whole current diff too
    if f.get("scope_all") or (f.get("path") and f.get("scope") and f["path"] not in f["scope"]):
        return None
    scope = f.get("scope") or ([f["path"]] if f.get("path") else [])
    origin, need = set(f.get("_origin") or ()), set()
    for p in scope:
        rest = p[2:] if p[:2] in ("a/", "b/") else None
        if origin:
            names = [p] if p in origin else [rest] if rest in origin else None
        else:
            names = [q for q in (p, rest) if q is not None and q in diff] or None
        if names is None:
            return None
        need |= set(names) & diff
    return need


def pr_finding_listed(f, diff_files, review_files):
    """True when a review of `review_files` covers the finding's scope (pr_finding_files): every file of the scope that
    is still in the PR diff is among the review's files, and a scope that stands for the whole diff needs every file of
    the current diff."""
    names = pr_finding_files(f, diff_files)
    return (set(diff_files) if names is None else names) <= set(review_files)


def pr_finding_resolution(repo, f, head):
    """The resolution that applies to the finding at head X, or None when the finding is open at X (D13). History rule:
    when the finding's head is X or an ancestor of X, a resolution applies only when its head is a descendant of the
    finding's head (never the same head) and is X or an ancestor of X; when X's history does not hold the finding's head
    (a force-push, a rebase, a sibling branch) the finding is carried and a resolution applies when its head is X or an
    ancestor of X. Merge bases play no part."""
    holds = is_ancestor(repo, f.get("head"), head)      # no head (history unknown): carried, never held
    for r in f.get("resolutions") or ([f["closed"]] if isinstance(f.get("closed"), dict) else []):   # `closed`: a ledger of an earlier version
        if not is_ancestor(repo, r.get("head"), head):
            continue
        if not holds or (r["head"] != f.get("head") and is_ancestor(repo, f.get("head"), r["head"])):
            return r
    return None


def pr_with_origin(root, f):
    """A copy of ledger finding `f` with what its originating review (meta.json of run f["run"]) knows: its head when the
    finding has none (a 2.4 ledger stored the run only) and `_origin`, that review's PR file list (an outside finding has
    no review and holds its own list, `origin_files`). Without a readable meta the finding keeps no head (it is carried)
    and no file list. The ledger on disk is never changed."""
    g = dict(f, _origin=f.get("origin_files"))
    meta = read_json(Path(root) / str(f.get("run")) / "meta.json") or {}
    if not g.get("head") and isinstance(meta.get("head"), str):
        g["head"] = meta["head"]
    if isinstance(meta.get("pr_files"), list):
        g["_origin"] = meta["pr_files"]
    return g


def outside_findings(path, files):
    """The findings of `--findings FILE`: a JSON list of {"path", "severity", "problem"} with optional line, fix and
    repro (REVIEW.md's object, or a text, which becomes its input), what another reviewer or tool found in this PR. Exit 2
    when the file is no such list."""
    try:
        found = json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        die(f"--findings {path} unreadable: {exc}", code=2)
    if not isinstance(found, list) or not all(
            isinstance(f, dict) and f.get("path") in files and f.get("severity") in REVIEW_OPEN_STATUSES
            and str(f.get("problem") or "").strip() for f in found):
        die(f"--findings {path}: a JSON list whose entries each hold a path of the PR diff, a severity "
            f"({', '.join(REVIEW_OPEN_STATUSES)}) and a problem, not {json.dumps(found)[:300]}", code=2)
    return [{"line": 1, "fix": "", **f, "problem": str(f["problem"]),
             "repro": f["repro"] if isinstance(f.get("repro"), dict) else {"input": str(f.get("repro") or "")}} for f in found]


def enter_outside_findings(root, n, slug, found, reviewer, extra, save):
    """Add another reviewer's findings to the PR's ledger as open findings of the run id pr<N>-outside, the ones that id
    already holds (a repeated command) aside, and return the ledger; without `save` (a dry run) the file stays as it is."""
    run_id, key = f"pr{n}-outside", pr_key(n, slug)
    with ledger_lock(root, key):
        ledger = load_ledger(root, key)
        held = {(f.get("path"), f.get("problem")) for f in ledger["findings"] if f.get("run") == run_id}
        ledger_add(ledger, [f for f in found if (f["path"], f["problem"]) not in held], reviewer, run_id, extra)
        if save:
            save_ledger(root, ledger)
    return ledger


def pr_open_findings(repo, root, ledger, head, severities=GATE_SEVERITIES):
    """The findings of a PR's `ledger` with one of `severities` (BLOCKER, HIGH and clause FAIL; a delta also answers the
    MEDIUMs) that are open at `head`: the one place that decides it, for the status and the packets. A finding without a
    head (a 2.4 ledger) takes it from its run's meta, or stays open as carried; each is returned with the originating
    file list (pr_with_origin)."""
    found = [pr_with_origin(root, f) for f in ledger["findings"] if f.get("severity") in severities]
    return [f for f in found if not pr_finding_resolution(repo, f, head)]


def pr_valid_entries(repo, entries, base, mb, head):
    """The reviews whose diff identity holds at `head`: the same base branch (the one the entry records) and merge base,
    and a head that is `head` or an ancestor of it. A retarget (another base branch, whatever the merge base), a base
    merge (another merge base), a force-push or a rebase (a head this history does not hold) starts the coverage over.
    A review recorded by 3.3.0 or earlier holds no base on its entry and keeps that version's identity: merge base and
    ancestor head."""
    return [e for e in entries if e["merge_base"] == mb and ("base" not in e or e["base"] == base)
            and is_ancestor(repo, e["head"], head)]


def phase_review_credits(repo, root, runs):
    """What the phase reviews of the PR's runs (`runs`, pr_attributable_runs) count for at the gate: for each answer that
    counts and recorded the files it read, one credit per file of the diff it showed, {"file", "states": the file's
    state in the tree the answer's diff started from (reviewed_base) and in the candidate the answer saw (tree_states), "rank": the lower of the phase's
    tier and the reviewer's rank, "reviewer", "other": another model family}. Trees that git no longer stores give none,
    and neither does a submodule, whose state names no commit. A BLOCKER, HIGH or clause FAIL of one of these answers
    withholds every credit that ends at the state its file has in that answer's candidate, whether or not the answer read
    the file (all the files the answer read when the finding names no file there; whatever their content when git no
    longer stores the trees): phase findings live in the ticket's ledger, so the gate's own review must judge that
    content. A review recorded by 3.3.0 or earlier names no files and gives none."""
    found, flagged, unknown = [], set(), set()
    for m in runs:
        tier, graded = required_tier_rank(repo, m), m.get("verdict_candidate") or m.get("candidate")
        ledger = {f["id"]: f for f in load_ledger(root, ledger_key(m))["findings"]}
        for r in m.get("reviews") or []:
            if not review_counts(r) or "files" not in r:
                continue
            cand = r.get("candidate", graded)
            raised = [f for f in (ledger.get(i) or {} for i in r.get("finding_ids") or [])
                      if f.get("severity") in GATE_SEVERITIES]
            try:
                states = tree_states(repo, reviewed_base(r, m), cand)
            except TreeError:
                unknown |= {p for f in raised for p in (f.get("path"), *r["files"])}
                continue
            read = {f for f in r["files"] if f in states and "other" not in states[f]} \
                - set(r.get("binary") or []) - set(r.get("truncated") or [])
            for f in raised:
                at = pr_blob_state(repo, cand, f["path"]) if f.get("path") else ("missing", None)
                flagged |= {(f["path"], *at)} if at[0] != "missing" else {(p, *states[p][2:]) for p in read}
            found += [{"file": p, "states": states[p], "rank": min(tier, reviewer_rank(r.get("reviewer"))),
                       "reviewer": f"{r.get('reviewer')} (run {m.get('run_id')})", "other": other_family(r)} for p in read]
    return [c for c in found if c["file"] not in unknown and (c["file"], *c["states"][2:]) not in flagged]


def pr_coverage(repo, entries, base, mb, head, credits, other_only=False):
    """{path: (tier rank, reviewer)} of the files of the PR diff at `head` that a review covers. A file is covered when
    (a) a review of that head read it, or a phase review read the same change of it (`credits`, phase_review_credits: its
    start and end states are the file's at the merge base and at that head), or (b) it is covered at an ancestor head and
    either unchanged since or read by a delta review of this head that explained every hunk of it (D15: a delta covers
    only a file that was covered at its base; a file new since then needs a review of its own). A binary file is never
    covered (D12): it is dropped from the coverage of every head (`cov`), so credit never passes through a head where the
    file was binary. With other_only, only the full and phase reviews from another model family (other_family) cover a
    file; a delta review still carries the coverage of its base, whoever ran it."""
    valid = pr_valid_entries(repo, entries, base, mb, head)
    memo = {}

    def unchanged(h0, h, path):          # a PR file name is untrusted: a name like `:(top)x` is a file, never pathspec magic
        res = run_git(["--literal-pathspecs", "diff", "--quiet", h0, h, "--", path], repo, timeout=PR_TIMEOUT)
        return res.returncode == 0

    def cov(h):
        if h in memo:
            return memo[h]
        memo[h] = {}
        fs = set(pr_files_at(repo, mb, h))
        out = {}

        def put(f, rank, who):
            if f in fs and (f not in out or rank > out[f][0]):
                out[f] = (rank, who)

        at_h = [e for e in valid if e["head"] == h]
        for e in at_h:
            if not e["since"] and (not other_only or other_family(e)):
                for f in e["scope"]:
                    put(f, e["counted"], e["reviewer"])
        states = tree_states(repo, mb, h) if credits else {}
        for c in credits:
            if c["states"] == states.get(c["file"]) and (not other_only or c["other"]):
                put(c["file"], c["rank"], c["reviewer"])
        for e in at_h:
            if e["since"] and e["since"] != h and is_ancestor(repo, e["since"], h):
                c0, ex = cov(e["since"]), set(e.get("explained_files") or [])
                for f in set(e["delta_files"]) & ex & fs:
                    if f in c0:
                        put(f, c0[f][0], c0[f][1])
        for h0 in {e["head"] for e in valid} - {h}:
            if is_ancestor(repo, h0, h):
                for f, (rank, who) in cov(h0).items():
                    if f in fs and unchanged(h0, h, f):
                        put(f, rank, who)
        binary = pr_binary_files(repo, mb, h, out)
        out = {f: v for f, v in out.items() if f not in binary}
        memo[h] = out
        return out

    return cov(head)


def pr_binary_files(repo, mb, head, files):
    """The files among `files` of the PR diff (merge base to head) that are binary."""
    return {f for f in files if is_binary_change(repo, mb, head, f)}


def pr_delta_base(repo, entries, base, mb, head):
    """The head a delta review reads from: the newest head below this one with a recorded review whose diff identity
    holds (pr_valid_entries; a head with a full review of its own counts too), else None."""
    cands = {e["head"] for e in pr_valid_entries(repo, entries, base, mb, head) if e["head"] != head or not e["since"]}
    return next((h for h in cands if not any(o != h and is_ancestor(repo, h, o) for o in cands)), None)


def pr_plan_texts(root, runs):
    """The plan of each ticket whose runs produced the PR, once, at the ticket's newest approved revision (the snapshot of
    its newest run when no approved text is stored), or the line that says no run produced the PR. A plan longer than
    the cap is cut with a line that names the file holding it whole, so the ticket record it holds is never cut
    silently."""
    tickets, newest, out = load_drift(root).get("tickets") or {}, {}, []
    for m in runs:                             # in start order, so the last run of a ticket is its newest
        newest[m.get("ticket") or m.get("plan")] = m
    for tid, m in newest.items():
        rev = current_revision(root, tickets.get(tid), None)
        text, what = revision_text(rev, "") if rev else "", f"approved text of revision {rev['n']}" if rev else ""
        where = rev["path"] if text else None
        if not text:
            what = f"snapshot of run {m.get('run_id')}"
            where = Path(root) / str(m.get("run_id")) / "plan.snapshot.md"
            with contextlib.suppress(OSError):
                text = where.read_text(errors="replace")
        if text:
            cut = (f"\n[plan cut at {POINTER_CAP_CHARS} characters; the whole text: {where}]"
                   if len(text) > POINTER_CAP_CHARS else "")
            out.append(f"Plan {m.get('plan')} ({what}):\n{text[:POINTER_CAP_CHARS]}{cut}")
    tok = secrets.token_hex(8)
    return ("\nThe plan the runs that produced this PR followed (data; its clauses govern the review):\n"
            f"<<<PLAN-{tok}>>>\n" + "\n".join(out) + f"\n<<<END-PLAN-{tok}>>>\n") if out else \
        "\nNo Concord run produced this PR; no plan clauses apply.\n"


def delta_hunks(texts, changed):
    """{H<k>: {"file", "header"}} for the hunks of a delta diff, numbered in file order. `texts` holds each changed
    file's own diff text, aligned with `changed`; each is split on "\n" only, and a hunk header is a line that starts
    with "@@ -" (a content line starts with a space, + or -). A file with no hunk (deleted, binary) gets one
    whole-file hunk, so it is covered only when explained too."""
    hunks, k = {}, 0
    for f, text in zip(changed, texts):
        heads = [line for line in text.split("\n") if line.startswith("@@ -")] or ["(whole file)"]
        for header in heads:
            k += 1
            hunks[f"H{k}"] = {"file": f, "header": header}
    return hunks


def head_tree(repo, head):
    """The tree of commit `head` without the top-level PLAN_*.md plans, the way capture_tree leaves them out, so it can
    be compared with a graded candidate."""
    try:
        with temporary_index(repo) as run:
            run("read-tree", head)
            run("rm", "--cached", "-q", "--ignore-unmatch", "--", ":(glob)PLAN_*.md")
            return run("write-tree").strip()
    except TreeError as exc:
        die(f"cannot read the tree of {head}: {exc}")


def graded_line(repo, root, head):
    """GRADED when the head's tree is the candidate of a run that passed, else NOT GRADED with the newest graded
    candidate and how many files differ from it (or that no run graded a candidate). Informational: the gate's exit
    code is the review state alone, because other people's PRs have no runs."""
    tree = head_tree(repo, head)
    passed = [m for _run, m in run_records(root) if m.get("verdict") == "PASS" and m.get("verdict_candidate")]
    for meta in passed:
        if meta["verdict_candidate"] == tree:
            return (f"GRADED: head matches the candidate run {meta['run_id']} (phase {meta.get('phase')}) passed"
                    + (" (PASS forced)" if meta.get("verdict_forced") else ""))
    if not passed:
        return "NOT GRADED: no run graded a candidate"
    newest = max(passed, key=lambda m: m.get("verdict_at") or 0)
    res = run_git(["diff-tree", "-r", "--name-only", "-z", newest["verdict_candidate"], tree], repo)
    differ = (f"{len([p for p in res.stdout.split(chr(0)) if p])} file(s)" if res.returncode == 0
              else "an unknown number of files (its tree is no longer stored)")
    return (f"NOT GRADED: head differs from the newest graded candidate, run {newest['run_id']} "
            f"(phase {newest.get('phase')}), in {differ}")


def pr_evaluation(n, slug, head, base, mb, tier, code, word, line, files=None, open_findings=(), waived=(), runs=(),
                  graded="", file_runs=None, old_tests=""):
    """One record of an evaluation that judged a PR head: its diff identity, the tier, the exit code and word, the
    headline as printed, each file's printed coverage, the open finding ids, the ids of the runs that produced it, the
    ids of those that count for each file (`file_runs`, pr_attributable_runs), the GRADED line as printed (`graded`)
    and the first OLD TESTS line, "" without a Suite line (`old_tests`), so a saved judgment says by itself what it
    judged."""
    return {"v": 1, "at": datetime.now(timezone.utc).isoformat(timespec="microseconds"), "pr": n, "slug": slug or "",
            "head": head, "base": base, "merge_base": mb, "tier": tier, "exit": code, "word": word, "line": line,
            "files": dict(files or {}), "open_findings": list(open_findings), "waived": list(waived), "runs": list(runs),
            "graded": graded, "file_runs": dict(file_runs or {}), "old_tests": old_tests}


def save_pr_evaluation(root, n, slug, evaluation):
    """Append one PR evaluation to <root>/ledger/<pr_key>.status.jsonl, beside the PR's ledger file, under the
    ledger's lock, held only for the append (the same lock a review recording holds)."""
    key = pr_key(n, slug)
    with ledger_lock(root, key):
        append_record(Path(root) / "ledger" / f"{key}.status.jsonl", evaluation)


def judge_head(repo, root, n, slug, head, base, mb, entries):
    """The gate's judgment of the PR's diff from the merge base `mb` to `head`, as (the evaluation record, the gate text's
    lines): one headline (REVIEWED at T, UNREVIEWED, FINDINGS OPEN, OLD TESTS OPEN, or NO CHANGES for an empty diff),
    the open findings, one line per file of the diff saying which review covers it or that the owner waived it, the
    OLD TESTS lines when the repo notes have a Suite line, and the GRADED line. With a Suite line, a head is REVIEWED
    only when the old-test check of its tree against the merge base ran under that line and declared every regression
    and lost test by a row that the newest approved Test plan of a ticket whose runs produced the PR still holds (OLD
    TESTS OPEN otherwise). The record's exit code is 0 only for REVIEWED. Nothing is printed or saved."""
    files = pr_files_at(repo, mb, head)
    if not files:
        line = f"NO CHANGES (no file differs from the merge base {mb[:8]}: nothing to review)"
        return (pr_evaluation(n, slug, head, base, mb, "", 1, "NO CHANGES", line), [f"CURRENT HEAD {head[:8]}: {line}"])
    ranks, runs, file_runs = pr_attributable_runs(repo, root, mb, head)
    need = pr_needed_tiers(repo, files, ranks)
    valid = pr_valid_entries(repo, entries, base, mb, head)
    credits = phase_review_credits(repo, root, runs)
    cover = pr_coverage(repo, entries, base, mb, head, credits)
    high = TIER_RANK["high"]
    other = pr_coverage(repo, entries, base, mb, head, credits, other_only=True) if high in need.values() else {}

    def wants(f):                     # what file f still needs, or "" when its reviews cover it
        if f not in cover or cover[f][0] < need[f]:
            return TIER_NAME[need[f]]
        return "a review from another model family" if need[f] == high and f not in other else ""

    waived = sorted({f for m in [e["meta"] for e in valid if e["head"] == head] + pr_waiver_metas(root, n, slug, base, mb, head)
                     for f in (m.get("waived") or []) if f in files})
    open_ = pr_open_findings(repo, root, load_ledger(root, pr_key(n, slug)), head)
    binary = pr_binary_files(repo, mb, head, [f for f in files if f not in waived])
    uncovered = [f for f in files if f not in waived and (f in binary or wants(f))]
    tier = TIER_NAME[max(need.values(), default=TIER_RANK["medium"])]
    stale = len(entries) - len(valid)
    suite = repo_suite(repo)
    old_rec = suite_record(root, head_tree(repo, head), mb) if suite else None
    old_why, old_lines = (gate_lines(root, old_rec, head, mb, suite, {m.get("ticket") for m in runs} - {None})
                          if suite else ("", []))
    if open_:
        kinds = {}
        for f in open_:
            kinds[f.get("severity")] = kinds.get(f.get("severity"), 0) + 1
        head_line = (f"FINDINGS OPEN ({', '.join(f['id'] for f in open_)}: "
                     + ", ".join(f"{k} {sev}" for sev, k in kinds.items()) + ")")
        word = "FINDINGS OPEN"
    elif uncovered:
        head_line = "UNREVIEWED (" + ", ".join(f"{f} is binary and needs an owner waiver" if f in binary
                                                else f"{f} needs {wants(f)}" for f in uncovered) + ")"
        word = "UNREVIEWED"
    elif old_why:
        head_line, word = f"OLD TESTS OPEN ({old_why})", "OLD TESTS OPEN"
    else:
        head_line = f"REVIEWED at {tier}" + (f" WITH OWNER WAIVER: {', '.join(waived)} excluded" if waived else "")
        word = "REVIEWED"
    lines = [f"CURRENT HEAD {head[:8]}: {head_line}"]
    if stale and not valid:
        lines.append(f"  {stale} earlier review(s) are at another base branch, merge base or head and are not credited "
                     f"(base {base}, merge base {mb[:8]})")
    for f in open_:
        where = "" if f.get("severity") == "CLAUSE" else f" {f.get('path')}:L{f.get('line')}:"
        carried = (f"; carried: its head is not in this history (merge base {str(f.get('merge_base'))[:8]})"
                   if not is_ancestor(repo, f.get("head"), head) else "")
        lines.append(f"  {f['id']} [{f.get('severity')}]{where} {_trim(f.get('problem'))} (found at "
                     f"{str(f.get('head'))[:8]} by {f.get('reviewer')}{carried})")
    file_lines = {}
    for f in files:
        if f in waived:
            file_lines[f] = "waived by owner"
        elif f in binary:
            file_lines[f] = "binary, needs an owner waiver"
        elif not wants(f):
            file_lines[f] = f"{TIER_NAME[cover[f][0]]} by {cover[f][1]}" + (
                f" and {other[f][1]}" if need[f] == high else "")
        else:
            file_lines[f] = f"needs {wants(f)}"
        lines.append(f"  {f}: {file_lines[f]}")
    graded = graded_line(repo, root, head)
    return (pr_evaluation(n, slug, head, base, mb, tier, 0 if word == "REVIEWED" else 1, word, head_line,
                          files=file_lines, open_findings=[f["id"] for f in open_], waived=waived,
                          runs=[m.get("run_id") for m in runs], graded=graded, file_runs=file_runs,
                          old_tests=old_lines[0] if old_lines else ""),
            [*lines, *old_lines, graded])


def pr_waiver_metas(root, n, slug, base, mb, head):
    """The waiver-only records of PR n (cmd_review_pr records one when every file a call would review is excluded and
    named by the owner's words) at this diff identity: base branch, merge base and head."""
    return [m for _run, m in run_records(root, pattern=f"pr{n}-*")
            if (m.get("kind") == "pr-review" and m.get("pr") == n and not m.get("files")
                and m.get("waived") and str(m.get("slug") or "").lower() == (slug or "").lower()
                and (m.get("base"), m.get("merge_base"), m.get("head")) == (base, mb, head))]


def pr_state(info):
    """The PR's state as gh reports it (OPEN, CLOSED or MERGED); a reply without the field reads as OPEN."""
    return str(info.get("state") or "OPEN").strip().upper()
