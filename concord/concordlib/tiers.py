"""Risk tiers: the floors of the repository notes, the tier a phase needs, and what a reviewer's answer counts for."""
import re

from .base import NOTES_DIR, TEST_PATH, repo_name
from .executors import norm
from .tree import path_matches


TIER_RANK = {"low": 1, "medium": 2, "high": 3}
TIER_NAME = {1: "low", 2: "medium", 3: "high"}
REVIEWER_RANK = {"reviewer-opus55": 3}
TIER_REVIEWER = {"low": "a flash review (concord.py --review)", "medium": "reviewer-opus55",
                 "high": "reviewer-opus55 and a flash review from another model family (concord.py --review)"}
APPROVE_ONLY = ("APPROVE-ONLY REVIEW: this change is low tier. Only a BLOCKER or HIGH finding (each with a "
                "reproduction) or a clause FAIL holds it; a MEDIUM you report is kept as a note and not judged. None "
                "found: findings [] and verdict CLEAN, which approves the change.")
RISK_FLOOR_LINE = re.compile(r"^\s*(?:[-*]\s+)?risk floor\s+(\w+)\s*:\s*(.*)$", re.I)  # repo-notes floor line


def parse_risk_floors(text):
    """[(tier, [pattern, ...])] from each `Risk floor <tier>: <globs>` line; bad tier or no pattern skipped."""
    out = []
    for line in (text or "").lstrip("\ufeff").splitlines():
        m = RISK_FLOOR_LINE.match(line)
        if not m or m.group(1).lower() not in TIER_RANK:
            continue
        pats = [p for p in re.split(r"[,\s]+", m.group(2)) if p]
        if pats:
            out.append((m.group(1).lower(), pats))
    return out


def pick_floor(floors, files):
    """(tier, path, pattern) of the highest floor a non-test file matches (ties: first file, line, pattern)."""
    best, best_rank = (None, None, None), 0
    for path in files:
        if not isinstance(path, str) or not path or TEST_PATH.search(path):
            continue
        for tier, pats in floors:
            for pat in pats:
                if TIER_RANK[tier] > best_rank and path_matches(path, [pat]):
                    best, best_rank = (tier, path, pat), TIER_RANK[tier]
    return best


def risk_floor(repo, files):
    """pick_floor over the repo's full (uncapped) notes file; (None, None, None) when it is missing/unreadable."""
    try:
        text = (NOTES_DIR / f"{repo_name(repo)}.md").read_text(errors="replace")
    except OSError:
        return (None, None, None)
    return pick_floor(parse_risk_floors(text), files)


def phase_tier(meta):
    """Tier a run must reach before any floor: its Risk:, else medium. Baseline: skip skips the red run only; it does
    not lower the tier."""
    risk = (meta or {}).get("risk")
    return risk if isinstance(risk, str) and risk in TIER_RANK else "medium"


def run_floor(repo, meta):
    """risk_floor over the run's changed+created+deleted files (meta order, deduped), minus its generated files."""
    meta, seen, files = meta or {}, set(), []
    lst = lambda k: [p for p in (meta.get(k) if isinstance(meta.get(k), list) else []) if isinstance(p, str) and p]
    gen = set(lst("generated"))
    for p in lst("changed") + lst("created") + lst("deleted"):
        if p not in gen and p not in seen:
            seen.add(p); files.append(p)
    return risk_floor(repo, files)


def print_floor_note(repo, meta):
    """Print the `note: risk floor ...` line for --review/--packet when a changed non-test file floors above tier."""
    tier, path, pat = run_floor(repo, meta)
    if tier and TIER_RANK[tier] > TIER_RANK[phase_tier(meta)]:
        print(f"note: risk floor {tier}: {path} matches {pat}; this phase needs {TIER_REVIEWER[tier]}")


REVIEW_VERDICTS = ("CLEAN", "FIX", "BLOCK")


def review_counts(review):
    """Whether a recorded review answer counts as a review: its verdict parsed. A model review records its exit status
    (`rc`) and, when its process failed, the verdict FAILED (run_model_review), so a parsed verdict is a completed
    review; a review recorded by 3.3.0 or earlier, which holds no `rc`, counts as that version counted it."""
    return review.get("verdict") in REVIEW_VERDICTS


def reviewed_base(review, meta):
    """The tree a recorded review's diff started from: its `base`, or, for a review recorded before reviews named one,
    the run's start tree, which every packet diffed from then."""
    return review.get("base") or meta.get("start_tree")


def reviewer_rank(reviewer):
    """Tier rank of a recorded reviewer: reviewer-opus55 -> 3 (with or without the `concord:` prefix), any other
    (a flash model) -> 1."""
    name = norm(reviewer or "")
    rank = 1
    for key, value in REVIEWER_RANK.items():
        if name in (norm(key), norm("concord:" + key)):
            rank = value
    return rank


def other_family(review):
    """Whether a recorded review came from outside the Claude model family: a model on another harness (a flash
    review), which this script never gives a Claude model. A Claude subagent's answer is billed to the Claude
    subscription; a review with no billing record proves no family. The high tier needs one such review beside
    reviewer-opus55."""
    bill = str(review.get("billing") or "")
    return bool(bill) and not bill.startswith("Claude subscription")


def required_tier_rank(repo, meta):
    """The review tier rank a phase must reach: its phase tier, raised by any repo-notes risk floor."""
    required = phase_tier(meta)
    tier, _, _ = run_floor(repo, meta)
    if tier and TIER_RANK[tier] > TIER_RANK[required]:
        required = tier
    return TIER_RANK[required]
