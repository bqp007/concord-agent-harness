"""The answer format of a review: how it is parsed, checked, filtered, judged and printed."""
import json

from .rules import _coerce_str, _flat
from .base import _trim
from .tiers import REVIEW_VERDICTS
from .diffs import DIFF_TRUNCATED, diff_hunks


REVIEW_JSON_START = "REVIEW-JSON"
REVIEW_JSON_END = "END-REVIEW-JSON"

REVIEW_SEVERITIES = ("BLOCKER", "HIGH", "MEDIUM", "NOTE")
REVIEW_STATUSES = ("PASS", "FAIL", "UNCLEAR")
REVIEW_DISCRIMINATES = ("yes", "no", "unknown")
REVIEW_OPEN_STATUSES = ("BLOCKER", "HIGH", "MEDIUM")
# REVIEW.md's matrix: the severity of a reproduced finding follows from its likelihood and its impact.
LIKELIHOODS = ("common", "plausible", "rare")
SEVERITY_BY_IMPACT = {"severe": ("BLOCKER", "HIGH", "MEDIUM"), "moderate": ("HIGH", "MEDIUM", "NOTE"),
                      "minor": ("MEDIUM", "NOTE", "NOTE")}

# The findings that hold the PR gate until a later review resolves them: the status, the packets' open list, the answers
# that resolve and the report read this one set. A MEDIUM or a NOTE is recorded and reported, and holds nothing; a delta
# also lists and resolves the open MEDIUMs, so the fix of one explains its hunk.
GATE_SEVERITIES = ("BLOCKER", "HIGH", "CLAUSE")
DELTA_SEVERITIES = (*GATE_SEVERITIES, "MEDIUM")
_NO_REPRO_LABEL = "no reproduction, was "


def parse_review_json(text):
    """One REVIEW-JSON ... END-REVIEW-JSON block (the LAST one), or without markers the first JSON object scanned
    from the end that has a "findings" key. Fence lines inside the block are dropped. Returns (validated dict, [])
    or (None, errors); validation failures list one error per violation."""
    lines = (text or "").splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.strip() == REVIEW_JSON_START:
            start = i
    block = None
    if start is not None:
        end = None
        for j in range(start + 1, len(lines)):
            if lines[j].strip() == REVIEW_JSON_END:
                end = j
                break
        inner = lines[start + 1:end if end is not None else len(lines)]
        block = "\n".join(l for l in inner if not l.startswith("```"))
    if block is not None:
        try:
            obj = json.loads(block)
        except (ValueError, RecursionError) as exc:
            return None, [f"review: invalid JSON: {exc}"]
        return validate_review(obj)
    # No markers: scan the end of the text for the last complete JSON object with a "findings" key. Bound the scan
    # (R7): a model answer is small, and a hostile answer must not make this quadratic or recurse forever.
    hay = (text or "")[-300_000:]
    decoder = json.JSONDecoder()
    pos = len(hay)
    fails = tries = 0
    while fails < 50 and tries < 5000:                 # only failed decodes count: a long valid answer has one
        pos = hay.rfind("{", 0, pos)                   # inner "{" per finding before its outer object
        if pos < 0:
            break
        tries += 1
        try:
            obj, _ = decoder.raw_decode(hay, pos)
        except (ValueError, RecursionError):
            fails += 1
            continue
        if isinstance(obj, dict) and "findings" in obj:
            return validate_review(obj)
    return None, ["review: no REVIEW-JSON block and no JSON object with a findings key"]


def _whole(value):
    """The integer a digit string names; any other value as it is."""
    text = value.strip() if isinstance(value, str) else ""
    return int(text) if text.isascii() and text.isdigit() else value


def clean_finding(k, f, errors):
    """Finding k in one shape; what is wrong with it joins `errors`."""
    if not isinstance(f, dict):
        errors.append(f"finding {k}: must be an object")
        return None
    sev, path, problem, repro = f.get("severity"), f.get("path"), f.get("problem"), f.get("repro")
    if not isinstance(sev, str) or sev.upper() not in REVIEW_SEVERITIES:
        errors.append(f"finding {k}: severity must be one of {', '.join(REVIEW_SEVERITIES)}")
    if not isinstance(path, str) or not path.strip():
        errors.append(f"finding {k}: path must be a non-empty string")
    line, line_end = _whole(f.get("line")), _whole(f.get("line_end"))
    if not isinstance(line, int) or isinstance(line, bool) or line < 1:
        errors.append(f"finding {k}: line must be an integer >= 1")
        line = line if isinstance(line, int) else 1
    line_end = line if line_end is None else line_end
    if not isinstance(line_end, int) or isinstance(line_end, bool) or line_end < line:
        errors.append(f"finding {k}: line_end must be an integer >= line")
    if not isinstance(problem, str) or not problem.strip():
        errors.append(f"finding {k}: problem must be a non-empty string")
    if repro is None:
        repro = {}
    if not isinstance(repro, dict):
        errors.append(f"finding {k}: repro must be an object")
        repro = {}
    judged = {key: _coerce_str(f.get(key, "")).strip().lower() for key in ("likelihood", "impact")}
    for key, allowed in (("likelihood", LIKELIHOODS), ("impact", tuple(SEVERITY_BY_IMPACT))):
        if judged[key] and judged[key] not in allowed:
            errors.append(f"finding {k}: {key} must be one of {', '.join(allowed)}")
    path = _coerce_str(path).strip()
    return {"severity": _coerce_str(sev).upper(), "path": path[2:] if path.startswith("./") else path,
            "line": line, "line_end": line_end, "problem": problem, "fix": _coerce_str(f.get("fix", "")),
            "repro": {key: _coerce_str(repro.get(key, "")) for key in ("input", "expected", "actual")},
            "clause": _coerce_str(f.get("clause", "")), "test": _coerce_str(f.get("test", "")), "auto": [], **judged}


def clean_clause(k, c, errors):
    if not isinstance(c, dict):
        errors.append(f"clause {k}: must be an object")
        return None
    clause, status = c.get("clause"), c.get("status")
    if not isinstance(clause, str) or not clause.strip():
        errors.append(f"clause {k}: clause must be a non-empty string")
    if not isinstance(status, str) or status.upper() not in REVIEW_STATUSES:
        errors.append(f"clause {k}: status must be one of {', '.join(REVIEW_STATUSES)}")
    return {"clause": _coerce_str(clause), "status": _coerce_str(status).upper(),
            "note": _coerce_str(c.get("note", ""))}


def clean_test(k, t, errors):
    if not isinstance(t, dict):
        errors.append(f"test {k}: must be an object")
        return None
    name, disc = t.get("test"), t.get("discriminates")
    if not isinstance(name, str) or not name.strip():
        errors.append(f"test {k}: test must be a non-empty string")
    if not isinstance(disc, str) or disc.lower() not in REVIEW_DISCRIMINATES:
        errors.append(f"test {k}: discriminates must be one of {', '.join(REVIEW_DISCRIMINATES)}")
    return {"test": _coerce_str(name), "discriminates": _coerce_str(disc).lower(), "why": _coerce_str(t.get("why", ""))}


def clean_entries(name, obj, keys, errors):
    """The delta review's optional list `name` (resolutions or hunks), each entry with its text fields."""
    raw = obj.get(name)
    if raw is not None and not isinstance(raw, list):
        errors.append(f"review: {name} must be a list")
    out = []
    for k, e in enumerate(raw if isinstance(raw, list) else [], 1):
        if not isinstance(e, dict):
            errors.append(f"{name[:-1]} {k}: must be an object")
            continue
        out.append({key: _coerce_str(e.get(key, "")).strip() for key in keys})
    return out


def validate_review(obj):
    """Schema-check and normalise a review object. Returns (clean dict, []) or (None, [errors]). A complete answer holds
    the findings, the clauses and the tests as lists (each [] when there is none) and a verdict, as REVIEW.md asks: an
    object with findings alone answers none of the questions and is no review. Unknown keys are ignored; keyword
    defaults and string coercions are applied here so downstream code sees one shape."""
    if not isinstance(obj, dict):
        return None, ["review: the top level must be a JSON object"]
    if not isinstance(obj.get("findings"), list):
        return None, ["review: findings must be a list"]
    errors, lists = [], {}
    for name, none in (("clauses", "the task gives no spec"), ("tests", "the diff touches no test")):
        lists[name] = obj.get(name)
        if not isinstance(lists[name], list):
            errors.append(f"review: {name} must be a list ([] when {none})")
            lists[name] = []
    verdict = obj.get("verdict")
    if not isinstance(verdict, str) or verdict.strip().upper() not in REVIEW_VERDICTS:
        errors.append(f"review: verdict must be one of {', '.join(REVIEW_VERDICTS)}")
    clean = {"findings": [clean_finding(k, f, errors) for k, f in enumerate(obj["findings"], 1)],
             "clauses": [clean_clause(k, c, errors) for k, c in enumerate(lists["clauses"], 1)],
             "tests": [clean_test(k, t, errors) for k, t in enumerate(lists["tests"], 1)],
             "resolutions": clean_entries("resolutions", obj, ("finding", "fixed", "evidence"), errors),
             "hunks": clean_entries("hunks", obj, ("hunk", "explained_by", "change"), errors),
             "packet_sha": _coerce_str(obj.get("packet_sha")).strip().lower()}
    for e in clean["resolutions"]:
        e["fixed"] = e["fixed"].lower()
    return (None, errors) if errors else (clean, [])


def has_repro(f):
    """True when input, expected and actual are all non-empty after strip."""
    repro = f.get("repro") or {}
    return all(_coerce_str(repro.get(key, "")).strip() for key in ("input", "expected", "actual"))


def normalize_findings(findings):
    """D4: a BLOCKER/HIGH/MEDIUM without a complete reproduction becomes a NOTE with an auto label. One with a
    reproduction, a likelihood and an impact takes the severity of REVIEW.md's matrix, labelled when that changes it.
    NOTE findings are left untouched. Order is preserved; the input dicts are copied, not mutated."""
    out = []
    for f in findings or []:
        f = dict(f)
        auto = list(f.get("auto") or [])
        sev = f.get("severity")
        likelihood, impact = f.get("likelihood"), f.get("impact")
        if sev in REVIEW_OPEN_STATUSES and not has_repro(f):
            f["severity"] = "NOTE"
            auto.append(_NO_REPRO_LABEL + str(sev))
        elif sev in REVIEW_OPEN_STATUSES and likelihood in LIKELIHOODS and impact in SEVERITY_BY_IMPACT:
            f["severity"] = SEVERITY_BY_IMPACT[impact][LIKELIHOODS.index(likelihood)]
            if f["severity"] != sev:
                auto.append(f"{likelihood} and {impact}, was {sev}")
        f["auto"] = auto
        out.append(f)
    return out


def filter_finding_dicts(findings, diff_text, tolerance=3):
    """Label, never downgrade: a finding with a reproduction keeps its severity when its lines lie outside the diff;
    it gets the label `outside diff`. A line inside a hunk +/- tolerance anchors it (a range anchors when any of its
    lines does); a truncated diff exempts the file the cut went through. Returns (findings, counts)."""
    hunks = diff_hunks(diff_text)
    truncated = DIFF_TRUNCATED in (diff_text or "")
    known = set()
    if truncated:
        head = (diff_text or "").split(DIFF_TRUNCATED, 1)[0]
        head_hunks = diff_hunks(head)
        known = set(head_hunks)
        if known:
            known.discard(list(head_hunks)[-1])
    counts = {"outside_diff": 0}
    out = []
    for f in findings or []:
        if f.get("severity") == "NOTE":
            out.append(f)
            continue
        lookup = f.get("path", "")
        lookup = lookup[2:] if lookup.startswith("./") else lookup
        if lookup not in hunks and lookup[:2] in ("a/", "b/") and lookup[2:] in hunks:
            lookup = lookup[2:]
        lo = int(f.get("line", 0))
        hi = int(f.get("line_end", lo) or lo)
        anchored = any(hl - tolerance <= hi and lo <= hh + tolerance for hl, hh in hunks.get(lookup, []))
        if not anchored and not (truncated and lookup not in known):
            counts["outside_diff"] += 1
            f = dict(f)
            f["auto"] = list(f.get("auto") or []) + ["outside diff"]
        out.append(f)
    return out, counts


def review_verdict(findings, clauses=None):
    """BLOCK if any BLOCKER, FIX if any HIGH or clause FAIL, else CLEAN: a MEDIUM is reported and does not change it
    (the dispatcher's verdict wins over the model's)."""
    sevs = {f.get("severity") for f in findings or []}
    if "BLOCKER" in sevs:
        return "BLOCK"
    if "HIGH" in sevs or any(c.get("status") == "FAIL" for c in clauses or []):
        return "FIX"
    return "CLEAN"


def render_review(review, findings, verdict, unreviewed=(), limit=""):
    """Canonical text report: FINDINGS / CLAUSES / TESTS / (UNREVIEWED) / VERDICT. Free text is neutralised
    ([ ] -> ( ), newlines/tabs -> space) and a single trailing '.' is added to problem/fix."""
    lines = []
    if findings:
        lines.append("FINDINGS:")
        for f in findings:
            lo = f.get("line")
            hi = f.get("line_end", lo)
            loc = f"L{lo}" if hi in (None, lo) else f"L{lo}-{hi}"
            line = f"[{f.get('severity')}] {_flat(f.get('path', ''))}:{loc}: {_trim(f.get('problem'))}."
            fix = f.get("fix") or ""
            if fix:
                line += f" Fix: {_trim(fix)}."
            if has_repro(f):
                repro = f.get("repro") or {}
                line += (f" Repro: {_trim(repro.get('input', ''))} -> expected {_trim(repro.get('expected', ''))};"
                         f" got {_trim(repro.get('actual', ''))}.")
            if f.get("id"):
                line += f" {{{f['id']}}}"
            auto = f.get("auto") or []
            if auto:
                line += f" (auto: {'; '.join(auto)})"
            lines.append(line)
    else:
        lines.append("FINDINGS: none")
    clauses = review.get("clauses") or []
    if clauses:
        lines.append("CLAUSES:")
        for c in clauses:
            lines.append(f"{c.get('status', '')} {_flat(c.get('clause', ''))}: {_flat(c.get('note', ''))}"
                         + (f" {{{c['id']}}}" if c.get("id") else ""))
    else:
        lines.append("CLAUSES: none")
    tests = review.get("tests") or []
    if tests:
        lines.append("TESTS:")
        for t in tests:
            lines.append(f"{_flat(t.get('test', ''))}: discriminates {t.get('discriminates', '')}: {_flat(t.get('why', ''))}")
    else:
        lines.append("TESTS: none")
    if unreviewed:
        lines.append(f"UNREVIEWED: {', '.join(unreviewed)}")
    lines.append(f"VERDICT: {verdict}" + (f" {limit}" if limit else ""))
    return "\n".join(lines) + "\n"
