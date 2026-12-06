"""Opt-in mutation testing of a run's changed lines (Python, C and C++) in a grading copy of its candidate."""
import ast
import contextlib
import hashlib
import json
import os
import random
import re
import signal
import time
from pathlib import Path

from .plan import parse_acceptance_marked
from .rules import failing_test
from .base import TEST_PATH, die, file_hash, file_lock, repo_root, run_git
from .tree import grading_copy, stored_trees, TreeError
from .checks import CHECK_TIMEOUT_S, run_check
from .store import find_run, write_meta
from .diffs import OPAQUE_DIFF, diff_hunks
from .review import review_files


# Operator names in their candidate-sort order (D2 / --mutate).
MUTATION_OPERATORS = ("compare", "boolop", "not", "arith", "const", "boolconst", "return-none", "negate-if")
_MUTATION_RANK = {name: i for i, name in enumerate(MUTATION_OPERATORS)}
_COMPARE_SWAP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt,
                 ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.In: ast.NotIn, ast.NotIn: ast.In,
                 ast.Is: ast.IsNot, ast.IsNot: ast.Is}
_BOOLOP_SWAP = {ast.And: ast.Or, ast.Or: ast.And}
_BINOP_SWAP = {ast.Add: ast.Sub, ast.Sub: ast.Add}


def mutation_candidates(source, ranges):
    """Pure: one mutant per applicable operator on every single-line AST node whose line lies in `ranges`.

    Returns dicts {"line", "operator", "original", "mutated", "source"} sorted by
    (line, col_offset, operator order in MUTATION_OPERATORS); `source` is the full mutated file text.
    Candidates whose file text does not compile are skipped. A source that does not parse returns [].
    Operators: compare (op swap), boolop (and/or), not (drop not), arith (+/-), const (k -> k + 1,
    never True/False), boolconst (flip), return-none (return <expr> -> return None), negate-if
    (if <test>: -> if not (<test>):)."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    lines = source.split("\n")

    def in_range(line):
        return any(lo <= line <= hi for lo, hi in ranges)

    def replace(lineno, col, end_col, text):
        if lineno < 1 or lineno > len(lines):
            return None
        line = lines[lineno - 1]
        # ast col_offset/end_col_offset are UTF-8 BYTE offsets, so splice the encoded line (R1).
        raw = line.encode("utf-8")
        spliced = (raw[:col] + text.encode("utf-8") + raw[end_col:]).decode("utf-8")
        return "\n".join(lines[:lineno - 1] + [spliced] + lines[lineno:])

    def make(op, target, mutated_node):
        segment = ast.get_source_segment(source, target)
        if segment is None:
            return None
        # The `not` operator keeps the operand's grouping: `not x` -> `(x)` (R2).
        mutated = "(" + ast.unparse(mutated_node) + ")" if op == "not" else ast.unparse(mutated_node)
        new_source = replace(target.lineno, target.col_offset, target.end_col_offset, mutated)
        if new_source is None:
            return None
        try:
            compile(new_source, "<mutant>", "exec")
        except (SyntaxError, ValueError):
            return None
        return {"line": target.lineno, "operator": op, "original": segment,
                "mutated": mutated, "source": new_source}

    found = []
    for node in ast.walk(tree):
        pairs = []
        if isinstance(node, ast.Compare):
            for i, op in enumerate(node.ops):
                swap = _COMPARE_SWAP.get(type(op))
                if swap:
                    new = ast.Compare(left=node.left, ops=list(node.ops), comparators=list(node.comparators))
                    new.ops[i] = swap()
                    ast.copy_location(new, node)
                    pairs.append(("compare", node, new))
        elif isinstance(node, ast.BoolOp):
            swap = _BOOLOP_SWAP.get(type(node.op))
            if swap:
                new = ast.BoolOp(op=swap(), values=list(node.values))
                ast.copy_location(new, node)
                pairs.append(("boolop", node, new))
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            pairs.append(("not", node, node.operand))
        elif isinstance(node, ast.BinOp):
            swap = _BINOP_SWAP.get(type(node.op))
            if swap:
                new = ast.BinOp(left=node.left, op=swap(), right=node.right)
                ast.copy_location(new, node)
                pairs.append(("arith", node, new))
        elif isinstance(node, ast.Constant):
            value = node.value
            if isinstance(value, bool):
                pairs.append(("boolconst", node, ast.Constant(value=not value)))
            elif isinstance(value, (int, float)):
                pairs.append(("const", node, ast.Constant(value=value + 1)))
        elif isinstance(node, ast.Return) and node.value is not None and \
                not (isinstance(node.value, ast.Constant) and node.value.value is None):
            pairs.append(("return-none", node, ast.Return(value=ast.Constant(value=None))))
        elif isinstance(node, ast.If):
            pairs.append(("negate-if", node.test, ast.UnaryOp(op=ast.Not(), operand=node.test)))
        for op, target, mutated_node in pairs:
            lineno = getattr(target, "lineno", None)
            end_lineno = getattr(target, "end_lineno", None)
            if lineno is None or end_lineno is None or lineno != end_lineno or not in_range(lineno):
                continue
            candidate = make(op, target, mutated_node)
            if candidate:
                found.append((target.lineno, target.col_offset, _MUTATION_RANK[op], candidate))
    found.sort(key=lambda item: (item[0], item[1], item[2]))
    return [candidate for _, _, _, candidate in found]


# C/C++ mutation (--mutate isolated mode): text operators, no AST. Operator order = candidate sort order.
C_SOURCE_EXTS = (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx")
C_MUTATION_OPERATORS = ("compare", "boolop", "string", "drop-arg", "delete")
_C_RANK = {name: i for i, name in enumerate(C_MUTATION_OPERATORS)}
# Comparison tokens swapped with their pair. Spaced forms avoid <<, ->, templates and >= / <= overlap.
_C_COMPARE_SWAP = [(" <= ", " < "), (" >= ", " > "), (" < ", " <= "), (" > ", " >= "), ("==", "!="), ("!=", "==")]
_C_BOOLOP_SWAP = [("&&", "||"), ("||", "&&")]
_C_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')
_C_DELETE_SKIP = re.compile(r"^(?:return|break|continue|goto|case|default)\b")
_C_CALL = re.compile(r"([A-Za-z_]\w*)\(")
_C_CALL_KEYWORDS = {"if", "for", "while", "switch", "return", "sizeof", "catch"}


def _c_match_paren(code, open_idx):
    """Index of the ) matching the ( at open_idx within code (same line), or -1 if it does not close here."""
    depth = 0
    for i in range(open_idx, len(code)):
        ch = code[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                return i
    return -1


def c_mutation_candidates(source, ranges):
    """Pure text mutation of C/C++ code on lines within `ranges`: one candidate per occurrence per operator.

    Returns dicts {"line", "operator", "original", "mutated", "source"} (source = the full mutated file text),
    sorted by (line, operator order in C_MUTATION_OPERATORS, column). Blank lines and lines whose stripped text
    starts with #, //, /* or * are skipped; the code part is the text before the first //."""
    lines = source.split("\n")

    def in_range(line):
        return any(lo <= line <= hi for lo, hi in ranges)

    def full(lineno, new_line):
        return "\n".join(lines[:lineno - 1] + [new_line] + lines[lineno:])

    found = []
    for lineno in range(1, len(lines) + 1):
        if not in_range(lineno):
            continue
        raw = lines[lineno - 1]
        stripped = raw.strip()
        if not stripped or stripped.startswith(("#", "//", "/*", "*")):
            continue
        code = raw.split("//", 1)[0]
        comment = raw[len(code):]
        orig = stripped

        def add(op, col, mutated_code):
            new_line = mutated_code + comment
            found.append((lineno, _C_RANK[op], col, {
                "line": lineno, "operator": op, "original": orig,
                "mutated": new_line.strip(), "source": full(lineno, new_line)}))

        # compare
        for tok, rep in _C_COMPARE_SWAP:
            start = 0
            while True:
                i = code.find(tok, start)
                if i < 0:
                    break
                add("compare", i, code[:i] + rep + code[i + len(tok):])
                start = i + len(tok)
        # boolop
        for tok, rep in _C_BOOLOP_SWAP:
            start = 0
            while True:
                i = code.find(tok, start)
                if i < 0:
                    break
                add("boolop", i, code[:i] + rep + code[i + len(tok):])
                start = i + len(tok)
        # string: the first non-empty "..." literal emptied
        for m in _C_STRING.finditer(code):
            if m.group(0) != '""':
                add("string", m.start(), code[:m.start()] + '""' + code[m.end():])
                break
        # drop-arg: scanning left to right (into nested calls too), the first name( (not a keyword) that closes
        # on this line with >= 2 top-level arguments loses its last argument; a call with fewer is passed over.
        for m in _C_CALL.finditer(code):
            if m.group(1) in _C_CALL_KEYWORDS:
                continue
            open_idx = m.end() - 1
            close_idx = _c_match_paren(code, open_idx)
            if close_idx < 0:
                continue
            inside = code[open_idx + 1:close_idx]
            depth = 0
            commas = []
            for j, ch in enumerate(inside):
                if ch in "([{":
                    depth += 1
                elif ch in ")]}":
                    depth -= 1
                elif ch == "," and depth == 0:
                    commas.append(j)
            if commas:
                mutated = code[:open_idx + 1] + inside[:commas[-1]] + code[close_idx:]
                add("drop-arg", m.start(), mutated)
                break
        # delete: a statement line whose code part (before //, stripped) ends with ; and is not a control jump
        code_stripped = code.strip()
        if code_stripped.endswith(";") and not _C_DELETE_SKIP.match(code_stripped):
            found.append((lineno, _C_RANK["delete"], 0, {
                "line": lineno, "operator": "delete", "original": orig,
                "mutated": "", "source": full(lineno, "")}))

    found.sort(key=lambda item: (item[0], item[1], item[2]))
    return [candidate for _, _, _, candidate in found]


def _mutant_left_out(repo, f):
    """A path the isolated copy would leave out: a .git or .claude part, or a directory below the root that
    holds CMakeCache.txt (the root itself is handled separately as an in-source build)."""
    parts = Path(f).parts
    lowered = [p.casefold() for p in parts]
    if ".git" in lowered or ".claude" in lowered:
        return True
    cur = repo
    for part in parts[:-1]:
        cur = cur / part
        try:
            if (cur / "CMakeCache.txt").exists():
                return True
        except OSError:
            pass
    return False


def _load_mutants(path_str, repo):
    """Parse and validate a --mutants file. Any structural fault, a bad path or a missing file dies (exit 2)
    before any copy is made. Returns the list of mutant dicts in file order."""
    try:
        data = json.loads(Path(path_str).read_text())
    except (OSError, ValueError, RecursionError) as exc:
        die(f"--mutants: cannot read {path_str} as a JSON list ({exc.__class__.__name__})", code=2)
    if not isinstance(data, list):
        die("--mutants: the file must be a JSON list of mutants", code=2)
    realrepo = os.path.realpath(str(repo))
    for i, m in enumerate(data):
        if not isinstance(m, dict):
            die(f"--mutants[{i}]: each mutant must be a JSON object", code=2)
        for key in ("id", "file", "old", "new"):
            if not isinstance(m.get(key), str):
                die(f"--mutants[{i}]: {key} must be a string", code=2)
        if not m["old"]:
            die(f"--mutants[{i}]: old must be a non-empty string", code=2)
        if "occ" in m and (not isinstance(m["occ"], int) or isinstance(m["occ"], bool) or m["occ"] < 1):
            die(f"--mutants[{i}]: occ must be an integer >= 1", code=2)
        for key in ("check", "what"):
            if key in m and not isinstance(m[key], str):
                die(f"--mutants[{i}]: {key} must be a string", code=2)
        for key in ("id", "file", "old", "new", "check", "what"):
            v = m.get(key)
            if isinstance(v, str):
                if "\x00" in v:
                    die(f"--mutants[{i}]: {key} contains a NUL byte", code=2)
                try:
                    v.encode("utf-8")
                except UnicodeEncodeError:
                    die(f"--mutants[{i}]: {key} is not valid UTF-8 (a lone surrogate)", code=2)
        f = m["file"]
        if os.path.isabs(f) or ".." in Path(f).parts:
            die(f"--mutants[{i}]: file must be a repo-relative path without '..': {f}", code=2)
        if _mutant_left_out(repo, f):
            die(f"--mutants[{i}]: file is in a path the isolated copy leaves out (.git, .claude or a CMake build "
                f"tree): {f}", code=2)
        if os.path.realpath(str(repo / f)) != os.path.join(realrepo, *Path(f).parts):
            die(f"--mutants[{i}]: file resolves through a symlink to outside the checkout: {f}", code=2)
        try:
            found = (repo / f).is_file()
        except OSError:
            found = False
        if not found:
            die(f"--mutants[{i}]: file not found in the checkout: {f}", code=2)
    return data


def _write_meta_mutation(meta_path, mutation, fallback_meta):
    """Under the run's meta lock re-read meta.json, set only its `mutation` key and write it atomically, so a verdict or
    review recorded while the mutation ran is kept. A writer that does not take the lock may be between truncating and
    writing meta.json: an empty or unparsable file is read again every 0.1 s for up to 3 s, and if it is still
    unreadable the meta loaded at the start is used; never an empty dict."""
    with file_lock(Path(meta_path).with_name("meta.lock")):      # the run's meta lock: read, change and write in it
        deadline = time.time() + 3
        current = None
        while True:
            try:
                text = meta_path.read_text()
            except OSError:
                text = ""
            if text.strip():
                try:
                    current = json.loads(text)
                except ValueError:
                    current = None
            if current is not None:
                break
            if time.time() >= deadline:
                current = dict(fallback_meta)
                break
            time.sleep(0.1)
        current["mutation"] = mutation
        write_meta(meta_path, current)


def mutant_outcome(rc, expect):
    """A mutant's result from one check's exit code under the grading rules (acceptance_problems), or None when the
    code is the check's expected result. A check expected green: exit 0 is its result; a command that cannot run (126,
    127) is invalid, it tells nothing about the mutant; 124 is a timeout, counted as killed; any other exit, a crash of
    the mutated code by a signal included, kills the mutant. A check expected red: a failing test (failing_test) is its
    result, exit 0 kills the mutant, and anything else (a timeout, a command that cannot run, a signal other than an
    abort) is invalid."""
    if expect == "red":
        return None if failing_test(rc) else "killed" if rc == 0 else "invalid"
    if rc in (126, 127):
        return "invalid"
    if rc == 124:
        return "timeout"
    return None if rc == 0 else "killed"


def change_mutants(repo, meta, limit):
    """C/C++ text operators and Python AST mutants on the lines the phase changed from its phase base to the candidate,
    sampled with seed 0. Returns (the sample, how many there are)."""
    candidates = []
    start_tree, cand = stored_trees(repo, meta)
    for f in review_files(repo, meta):
        is_cpp, is_py = os.path.splitext(f)[1].lower() in C_SOURCE_EXTS, f.endswith(".py")
        if not (is_cpp or is_py) or TEST_PATH.search(f) or _mutant_left_out(repo, f):
            continue
        blob = run_git(["cat-file", "blob", f"{cand}:{f}"], repo, text=False)
        try:
            text = blob.stdout.decode("utf-8") if blob.returncode == 0 else None
        except UnicodeDecodeError:
            text = None
        if text is None:
            continue
        diff = run_git(["--literal-pathspecs", "diff", "-U0", *OPAQUE_DIFF, start_tree, cand, "--", f], repo,
                       text=False)
        ranges = diff_hunks(diff.stdout.decode("utf-8", errors="backslashreplace")).get(f, [])
        candidates += [{**c, "path": f} for c in
                       (c_mutation_candidates(text, ranges) if is_cpp else mutation_candidates(text, ranges))]
    total = len(candidates)
    return [candidates[i] for i in sorted(random.Random(0).sample(range(total), min(limit, total)))], total


class MutantCopy:
    """The grading copy that each mutant is written to, graded in and taken back from."""

    def __init__(self, work, build, timeout):
        self.work, self.build, self.timeout = work, build, timeout
        self.originals, self.last_end = {}, time.time()

    def run(self, cmd):
        rc = run_check(cmd, self.work, self.timeout)[0]
        self.last_end = time.time()
        return rc

    def prove(self, checks):
        """Each check must give its expected result on the unmutated copy, or grading is meaningless. The build goes
        first: the acceptance may need the build's output, which a clean copy lacks. The build command owns
        configuration and build, so it must succeed on a clean copy before any acceptance runs."""
        if self.build and (rc := self.run(self.build)) != 0:
            die(f"the build command fails on the unmutated copy (exit {rc}): {self.build}; it must "
                "configure and build from a clean copy", code=2)
        for cmd, expect in checks:
            rc = self.run(cmd)
            if mutant_outcome(rc, expect) is None:
                continue
            if expect == "green":
                die(f"the unmutated copy fails {cmd} (exit {rc})", code=2)
            die(f"the unmutated copy does not give the expected red result for {cmd} (exit {rc}): a command marked "
                "(fails until must fail as a test does, not exit 0, 124, 126 or 127, or end by a signal other "
                "than an abort", code=2)

    def grade(self, checks):
        """stillborn (build fails), else the outcome of the first check whose exit code is not its expected result
        (invalid, timeout or killed), else survived."""
        if self.build and self.run(self.build) != 0:
            return "stillborn"
        return next(filter(None, (mutant_outcome(self.run(c), expect) for c, expect in checks)), "survived")

    def original(self, f):
        if f not in self.originals:
            self.originals[f] = (self.work / f).read_bytes()
        return self.originals[f]

    def write(self, f, data):
        (self.work / f).write_bytes(data)
        with contextlib.suppress(OSError):
            os.utime(self.work / f, (time.time() + 2,) * 2)

    def mutate(self, f, mutated, checks):
        """Write the mutant to the copy, grade, then restore the original bytes and hash-check (exit 3)."""
        if os.path.realpath(str(self.work / f)) != os.path.join(os.path.realpath(str(self.work)), *Path(f).parts):
            die(f"--mutate: {f} resolves outside the isolated copy", code=2)
        original = self.original(f)
        # Leave the whole second the previous command in the copy ended in, so the build dates its output in a
        # later second than the previous build's (make compares mtimes to the second).
        while int(time.time()) <= int(self.last_end):
            time.sleep(0.05)
        try:
            self.write(f, mutated)
            return self.grade(checks)
        finally:
            with contextlib.suppress(OSError):
                self.write(f, original)
            if file_hash(self.work / f) != hashlib.sha256(original).hexdigest():
                die(f"{f} in the isolated copy was not restored to its original bytes", code=3)


def locate(data, m):
    """Where a listed mutant's old text stands in the file's bytes, as (offset, None), or (None, why it is skipped)."""
    old, positions, start = m["old"].encode("utf-8"), [], 0
    while (idx := data.find(old, start)) >= 0:
        positions.append(idx)
        start = idx + len(old)
    n, occ = len(positions), m.get("occ")
    if n == 0:
        return None, "old text not found"
    if occ is None and n > 1:
        return None, f"old text occurs {n} times (give occ)"
    if occ is not None and n < occ:
        return None, f"occ {occ} but the text occurs {n} times"
    return positions[(occ or 1) - 1], None


def grade_listed(copy, mutants, acceptance):
    """Grade the planner-listed mutants, each by its own check or by the acceptance commands: (results, skipped)."""
    results, skipped = [], []
    for m in mutants:
        f, at, why = m["file"], None, "the file is not in the run's graded candidate"
        if f in copy.originals or (copy.work / f).is_file():    # an earlier check may have moved the file away
            data = copy.original(f)
            at, why = locate(data, m)
        if why:
            skipped.append({"id": m["id"], "reason": why})
            continue
        mutated = data[:at] + m["new"].encode("utf-8") + data[at + len(m["old"].encode("utf-8")):]
        result = copy.mutate(f, mutated, [(m["check"], "green")] if m.get("check") else acceptance)
        results.append({"id": m["id"], "path": f, "line": data[:at].count(b"\n") + 1,
                        "what": m.get("what", ""), "result": result})
    return results, skipped


def grade_sampled(copy, candidates, acceptance):
    """Grade the sampled mutants of the change by the acceptance commands: (results, none skipped)."""
    return [{**{k: c[k] for k in ("path", "line", "operator", "original", "mutated")},
             "result": copy.mutate(c["path"], c["source"].encode("utf-8"), acceptance)} for c in candidates], []


def print_mutation(run_id, args, results, skipped, total, count):
    """The header, the notes, each mutant that tells something and each skipped one."""
    listed = args.mutants is not None
    counts = ", ".join(f"{k} {count[k]}" for k in ("killed", "survived", "stillborn", "invalid")
                       if k != "invalid" or count[k])
    print(f"MUTATION {run_id}: {len(results)} mutants "
          + (f"(listed in {args.mutants}), {counts}" if listed else f"(sampled from {total}, seed 0), {counts}")
          + (f", skipped {len(skipped)}" if skipped else ""))
    if not args.build:
        print("note: without --build a mutant that does not compile counts as killed, not stillborn")
    if count["invalid"]:
        print("note: an invalid mutant's check could not run (exit 126 or 127), or a check expected red neither failed "
              "as a test does nor passed; it tells nothing")
    for r in results:
        if r["result"] in ("survived", "stillborn", "invalid"):
            what = f"{r['id']}: {r['what']}" if listed else f"{r['operator']}: {r['original']} -> {r['mutated']}"
            print(f"{r['result'].upper()} {r['path']}:L{r['line']}: {what}")
    for s in skipped:
        print(f"SKIP {s['id']}: {s['reason']}")


def mutate_isolated(args, repo, run_dir, run_id, meta, meta_path, acceptance, check_timeout):
    """Grade mutants in a grading copy of the run's recorded candidate (grading_copy, with the run's pinned grading
    inputs): the live files and the run lock are untouched, so other work goes on meanwhile. --mutants grades
    planner-listed mutants, else the change's own (change_mutants). `acceptance` is [(command, expected result)]: each
    mutant runs the commands in order and stops at the first whose exit code is not its expected result
    (mutant_outcome)."""
    if (repo / "CMakeCache.txt").exists():
        die("--mutate cannot isolate an in-source CMake build (CMakeCache.txt at the repository root); configure "
            "it out of source (cmake -B build)", code=2)
    listed, total = args.mutants is not None, 0
    if listed:
        mutants = _load_mutants(args.mutants, repo)[:args.max]
    else:
        mutants, total = change_mutants(repo, meta, args.max)
        if not mutants:
            print(f"MUTATION {run_id}: no mutable Python lines in the change")
            _write_meta_mutation(meta_path, {"seed": 0, "max": args.max, "mode": "isolated",
                                 "candidates": 0, "sampled": [], "killed": 0, "survived": 0, "stillborn": 0,
                                 "skipped": []}, meta)
            return 0

    def on_term(signum, frame):
        raise KeyboardInterrupt

    old_term, old_hup = signal.signal(signal.SIGTERM, on_term), signal.signal(signal.SIGHUP, on_term)
    try:
        with grading_copy(repo, meta["candidate"], run_dir, meta.get("grading_inputs") or {}) as work:
            print(f"note: mutating an isolated copy of the checkout ({work}); the live files are not touched")
            print(f"note: the copy holds the run's graded candidate {meta['candidate'][:12]} and its pinned grading "
                  "inputs, not the checkout's later edits")
            copy = MutantCopy(work, args.build, check_timeout)
            own = dict.fromkeys(m["check"] for m in mutants if m.get("check"))        # each listed mutant's own check
            copy.prove([*acceptance, *((c, "green") for c in own)])
            results, skipped = (grade_listed if listed else grade_sampled)(copy, mutants, acceptance)
    except KeyboardInterrupt:
        print(f"MUTATION {run_id}: interrupted; the isolated copy was removed")
        return 130
    except TreeError as exc:
        die(f"cannot make a grading copy of the run's candidate: {exc}", code=2)
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGHUP, old_hup)
    words = [r["result"] if r["result"] in ("survived", "stillborn", "invalid") else "killed" for r in results]
    count = {k: words.count(k) for k in ("killed", "survived", "stillborn", "invalid")}
    print_mutation(run_id, args, results, skipped, total, count)
    _write_meta_mutation(meta_path, {"seed": 0, "max": args.max, "mode": "isolated", **count, "skipped": skipped,
                                     "sampled": results, "candidates": len(results) if listed else total,
                                     **({"listed": args.mutants} if listed else {})}, meta)
    return 0


def cmd_mutate(args):
    """Opt-in, bounded mutation testing of a reported run (--mutate RUN [--max N]): mutants of
    the run's own changed lines (Python, C/C++) run in a grading copy of its candidate, graded by the phase's
    acceptance commands that are not marked (characterization) (all of them when every one is), each against its
    expected result. Survivors are information, not a failure."""
    if args.max < 1:
        die("--max must be >= 1", code=2)
    repo = repo_root(args.repo or os.getcwd())
    run_dir = find_run(repo, args.mutate, want="reported")
    run_id = run_dir.name
    if "-lint-" in run_id or "-dry-" in run_id:
        die(f"{run_id}: lint and dry runs have no acceptance commands to grade mutants", code=2)
    meta_path = run_dir / "meta.json"
    if not meta_path.exists():
        die(f"{run_id} has no meta.json (not a reported run)", code=2)
    try:
        meta = json.loads(meta_path.read_text())
    except (OSError, ValueError):
        die(f"{run_id}: meta.json is not valid JSON", code=2)
    acceptance = meta.get("acceptance") or []
    if not acceptance:
        die(f"{run_id} has no acceptance commands; nothing would grade a mutant", code=2)
    if not meta.get("candidate"):
        die(f"{run_id} has no graded candidate (the run was rejected): mutants are made from the candidate and graded "
            "in a copy of it, so --grade the run once the checkout holds only its scoped changes, then --mutate it",
            code=2)
    expect = list(meta.get("acceptance_expect") or []) + ["green"] * len(acceptance)
    checks = list(zip(acceptance, expect))                     # (command, expected result), as grading reads them
    try:
        marked = parse_acceptance_marked((run_dir / "phase.md").read_text())
    except OSError:
        marked = []
    if [cmd for cmd, _ in marked] == acceptance:
        checks = [c for c, (_, char) in zip(checks, marked) if not char] or checks
    check_timeout = CHECK_TIMEOUT_S
    state_path = run_dir / "state.json"
    if state_path.exists():
        try:
            check_timeout = json.loads(state_path.read_text()).get("check_timeout") or CHECK_TIMEOUT_S
        except (OSError, ValueError):
            pass
    return mutate_isolated(args, repo, run_dir, run_id, meta, meta_path, checks, check_timeout)
