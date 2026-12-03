"""Opt-in mutation testing of a run's changed lines (Python, C and C++) in a grading copy of its candidate."""
import ast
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


def _write_meta_mutation(meta_path, run_dir, mutation, fallback_meta):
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


def mutate_isolated(args, repo, run_dir, run_id, meta, meta_path, acceptance, check_timeout):
    """Grade mutants in a grading copy of the run's recorded candidate (grading_copy, with the run's pinned grading
    inputs): the live files and the run lock are untouched, so other work goes on meanwhile. --mutants grades
    planner-listed mutants; otherwise C/C++ text operators and Python AST mutants on the lines the run changed from its
    start tree to its candidate, sampled with seed 0. `acceptance` is [(command, expected result)]: each mutant runs
    the commands in order and stops at the first whose exit code is not its expected result (mutant_outcome)."""
    if (repo / "CMakeCache.txt").exists():
        die("--mutate cannot isolate an in-source CMake build (CMakeCache.txt at the repository root); configure "
            "it out of source (cmake -B build)", code=2)
    listed = args.mutants is not None
    build_cmd = args.build
    total = 0

    if listed:
        mutants = _load_mutants(args.mutants, repo)[:args.max]
        candidates = None
    else:
        candidates = []
        start_tree, cand = stored_trees(repo, meta)
        for f in review_files(repo, meta):
            ext = os.path.splitext(f)[1].lower()
            is_cpp = ext in C_SOURCE_EXTS
            is_py = f.endswith(".py")
            if (not is_cpp and not is_py) or TEST_PATH.search(f):
                continue
            if _mutant_left_out(repo, f):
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
            gen = c_mutation_candidates(text, ranges) if is_cpp else mutation_candidates(text, ranges)
            for c in gen:
                c["path"] = f
                candidates.append(c)
        total = len(candidates)
        if not candidates:
            print(f"MUTATION {run_id}: no mutable Python lines in the change")
            _write_meta_mutation(meta_path, run_dir, {"seed": 0, "max": args.max, "mode": "isolated",
                                 "candidates": 0, "sampled": [], "killed": 0, "survived": 0, "stillborn": 0,
                                 "skipped": []}, meta)
            return 0
        k = min(args.max, total)
        candidates = [candidates[i] for i in sorted(random.Random(0).sample(range(total), k))]

    def bump(p):
        t = time.time() + 2
        try:
            os.utime(p, (t, t))
        except OSError:
            pass

    def on_term(signum, frame):
        raise KeyboardInterrupt

    work = realwork = None
    old_term = signal.signal(signal.SIGTERM, on_term)
    old_hup = signal.signal(signal.SIGHUP, on_term)
    killed = survived = stillborn = invalid = 0
    results, skipped = [], []
    clock = {"last_end": time.time()}

    def checked(cmd):
        rc = run_check(cmd, work, check_timeout)[0]
        clock["last_end"] = time.time()
        return rc

    def wait_next_second():
        # Leave the whole second the previous command in the copy ended in, so the build dates its output in a
        # later second than the previous build's (make compares mtimes to the second).
        while int(time.time()) <= int(clock["last_end"]):
            time.sleep(0.05)

    def grade(checks):
        """stillborn (build fails), else the outcome of the first check whose exit code is not its expected result
        (invalid, timeout or killed), else survived."""
        if build_cmd and checked(build_cmd) != 0:
            return "stillborn"
        for c, expect in checks:
            result = mutant_outcome(checked(c), expect)
            if result:
                return result
        return "survived"

    def tally(result):
        nonlocal killed, survived, stillborn, invalid
        if result == "survived":
            survived += 1
        elif result == "stillborn":
            stillborn += 1
        elif result == "invalid":
            invalid += 1
        else:
            killed += 1

    try:
        with grading_copy(repo, meta["candidate"], run_dir, meta.get("grading_inputs") or {}) as work:
            realwork = os.path.realpath(str(work))
            print(f"note: mutating an isolated copy of the checkout ({work}); the live files are not touched")
            print(f"note: the copy holds the run's graded candidate {meta['candidate'][:12]} and its pinned grading "
                  "inputs, not the checkout's later edits")
            clock["last_end"] = time.time()

            # Setup on the unmutated copy: each check must give its expected result here or grading is meaningless.
            # The build goes first: the acceptance may need the build's output, which a clean copy lacks. The build
            # command owns configuration and build, so it must succeed on a clean copy before any acceptance runs.
            if build_cmd:
                build_rc = checked(build_cmd)
                if build_rc != 0:
                    die(f"the build command fails on the unmutated copy (exit {build_rc}): {build_cmd}; it must "
                        "configure and build from a clean copy", code=2)
            setup = list(acceptance)
            if listed:
                seen = set()
                for m in mutants:
                    c = m.get("check")
                    if c and c not in seen:
                        seen.add(c)
                        setup.append((c, "green"))
            for cmd, expect in setup:
                rc = checked(cmd)
                if mutant_outcome(rc, expect) is None:
                    continue
                if expect == "green":
                    die(f"the unmutated copy fails {cmd} (exit {rc})", code=2)
                die(f"the unmutated copy does not give the expected red result for {cmd} (exit {rc}): a command marked "
                    "(fails until must fail as a test does, not exit 0, 124, 126 or 127, or end by a signal other "
                    "than an abort", code=2)

            originals = {}

            def apply_and_grade(f, mutated_bytes, check_cmds):
                """Write the mutant to the copy, grade, then restore the original bytes and hash-check (exit 3)."""
                target = work / f
                if os.path.realpath(str(target)) != os.path.join(realwork, *Path(f).parts):
                    die(f"--mutate: {f} resolves outside the isolated copy", code=2)
                if f not in originals:
                    originals[f] = target.read_bytes()
                orig_sha = hashlib.sha256(originals[f]).hexdigest()
                wait_next_second()
                try:
                    target.write_bytes(mutated_bytes)
                    bump(target)
                    return grade(check_cmds)
                finally:
                    try:
                        target.write_bytes(originals[f])
                        bump(target)
                    except OSError:
                        pass
                    if file_hash(target) != orig_sha:
                        die(f"{f} in the isolated copy was not restored to its original bytes", code=3)

            if listed:
                for m in mutants:
                    f = m["file"]
                    if f not in originals and not (work / f).is_file():
                        skipped.append({"id": m["id"], "reason": "the file is not in the run's graded candidate"})
                        continue
                    if f not in originals:
                        originals[f] = (work / f).read_bytes()
                    orig_bytes = originals[f]
                    old_b, new_b = m["old"].encode("utf-8"), m["new"].encode("utf-8")
                    positions, start = [], 0
                    while True:
                        idx = orig_bytes.find(old_b, start)
                        if idx < 0:
                            break
                        positions.append(idx)
                        start = idx + len(old_b)
                    n, occ = len(positions), m.get("occ")
                    if n == 0:
                        skipped.append({"id": m["id"], "reason": "old text not found"})
                        continue
                    if occ is None and n > 1:
                        skipped.append({"id": m["id"], "reason": f"old text occurs {n} times (give occ)"})
                        continue
                    if occ is not None and n < occ:
                        skipped.append({"id": m["id"], "reason": f"occ {occ} but the text occurs {n} times"})
                        continue
                    at = positions[(occ or 1) - 1]
                    line = orig_bytes[:at].count(b"\n") + 1
                    mutated_bytes = orig_bytes[:at] + new_b + orig_bytes[at + len(old_b):]
                    check_cmds = [(m["check"], "green")] if m.get("check") else acceptance
                    result = apply_and_grade(f, mutated_bytes, check_cmds)
                    tally(result)
                    results.append({"id": m["id"], "path": f, "line": line,
                                    "what": m.get("what", ""), "result": result})
            else:
                for cand in candidates:
                    result = apply_and_grade(cand["path"], cand["source"].encode("utf-8"), acceptance)
                    tally(result)
                    results.append({"path": cand["path"], "line": cand["line"], "operator": cand["operator"],
                                    "original": cand["original"], "mutated": cand["mutated"], "result": result})
    except KeyboardInterrupt:
        print(f"MUTATION {run_id}: interrupted; the isolated copy was removed")
        return 130
    except TreeError as exc:
        die(f"cannot make a grading copy of the run's candidate: {exc}", code=2)
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGHUP, old_hup)

    counts = f"killed {killed}, survived {survived}, stillborn {stillborn}" + (f", invalid {invalid}" if invalid else "")
    if listed:
        run_count = killed + survived + stillborn + invalid
        header = f"MUTATION {run_id}: {run_count} mutants (listed in {args.mutants}), {counts}"
        if skipped:
            header += f", skipped {len(skipped)}"
        print(header)
    else:
        print(f"MUTATION {run_id}: {len(candidates)} mutants (sampled from {total}, seed 0), {counts}")
    if not build_cmd:
        print("note: without --build a mutant that does not compile counts as killed, not stillborn")
    if invalid:
        print("note: an invalid mutant's check could not run (exit 126 or 127), or a check expected red neither failed "
              "as a test does nor passed; it tells nothing")
    for r in results:
        if r["result"] not in ("survived", "stillborn", "invalid"):
            continue
        tag = r["result"].upper()
        if listed:
            print(f"{tag} {r['path']}:L{r['line']}: {r['id']}: {r['what']}")
        else:
            print(f"{tag} {r['path']}:L{r['line']}: {r['operator']}: {r['original']} -> {r['mutated']}")
    for s in skipped:
        print(f"SKIP {s['id']}: {s['reason']}")

    mutation = {"seed": 0, "max": args.max, "mode": "isolated", "killed": killed, "survived": survived,
                "stillborn": stillborn, "invalid": invalid, "skipped": skipped, "sampled": results}
    mutation["candidates"] = (killed + survived + stillborn + invalid) if listed else total
    if listed:
        mutation["listed"] = args.mutants
    _write_meta_mutation(meta_path, run_dir, mutation, meta)
    return 0


def cmd_mutate(args, conf):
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
