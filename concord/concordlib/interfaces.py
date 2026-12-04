"""The signature gate: the Python signatures a phase names in `Interfaces:`, compared with the definitions of the same
name in the phase's own `Files:` after the run.

The module reads code with the standard library only and writes nothing.
"""

import ast
from pathlib import Path

from .plan import parse_backticked
from .tree import expand_scope


def python_signatures(phase_text: str) -> tuple[list[str], int]:
    """The parseable Python signatures of the phase's `Interfaces:` field, and the count of the spans that are not
    checked: a span that names no `def` or `async def`, or that does not parse once `: ...` is appended. Of several
    signatures of one name, the last counts: "`def parse(raw)` becomes `def parse(raw, strict)`" checks the new one,
    and each earlier one counts as not checked (two methods of one name in different classes are not told apart)."""
    by_name, not_checked = {}, 0
    for span in parse_backticked(phase_text, "Interfaces"):
        text = span.strip()
        if text.startswith(("def ", "async def ")) and _parses(text):
            not_checked += _name(text) in by_name
            by_name[_name(text)] = text
        else:
            not_checked += 1
    return list(by_name.values()), not_checked


def interface_problems(work: Path, files: list[str], signatures: list[str]) -> list[str]:
    """One problem for each signature that no definition of its name in the phase's own `.py` files matches by Q6:
    parameter names, order and kinds always, an annotation or default only where the plan writes one. A signature
    whose first parameter is `self` or `cls` promises a method; every other one promises a function. A name no file
    defines is `<name>: not found`, which is not checked (Q7) and holds nothing back. A method promise that several
    classes define is `<name>: ambiguous, N classes define it: not found`, which is not checked either."""
    definitions = _definitions(Path(work), expand_scope(Path(work), files)[0])
    problems = []
    for signature in signatures:
        plan = ast.parse(signature + ": ...").body[0]
        parameters = _parameters(plan)
        kind = "method" if parameters and parameters[0][1] in ("self", "cls") else "function"
        found = [entry for entry in definitions.get(plan.name) or [] if entry[1] == kind]
        if not found:
            problems.append(f"{plan.name}: not found")
        elif kind == "method" and len(found) > 1:
            problems.append(f"{plan.name}: ambiguous, {len(found)} classes define it: not found")
        elif not all(_matches(plan, node) for _rel, _kind, node in found):
            rel, _kind, node = next(entry for entry in found if not _matches(plan, entry[2]))
            problems.append(f"{plan.name}: the plan says {signature}, {rel} has {_signature_text(node)}")
    return problems


def _name(signature):
    return ast.parse(signature + ": ...").body[0].name


def _parses(text):
    try:
        ast.parse(text + ": ...")
    except (SyntaxError, ValueError):
        return False
    return True


def _definitions(work, paths):
    """{name: [(file, kind, definition)]} for the functions a caller can reach at module level and the methods of
    classes of the `.py` paths under `work`; `kind` is `function` or `method`. A function inside a function body is
    not one."""
    definitions = {}
    for rel in paths:
        if not rel.endswith(".py"):
            continue
        try:
            tree = ast.parse((work / rel).read_bytes())
        except (OSError, SyntaxError, ValueError):
            continue
        for kind, node in _definitions_in(tree.body):
            definitions.setdefault(node.name, []).append((rel, kind, node))
    return definitions


def _definitions_in(body, kind="function"):
    """A `(kind, definition)` for each function in the statements `body`, descending into every compound statement
    and into class bodies as methods but never into a function body."""
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield kind, node
        elif isinstance(node, ast.ClassDef):
            yield from _definitions_in(node.body, "method")
        elif isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While)):
            yield from _definitions_in(node.body, kind)
            yield from _definitions_in(node.orelse, kind)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            yield from _definitions_in(node.body, kind)
        elif isinstance(node, (ast.Try, getattr(ast, "TryStar", ()))):
            yield from _definitions_in(node.body, kind)
            for handler in node.handlers:
                yield from _definitions_in(handler.body, kind)
            yield from _definitions_in(node.orelse, kind)
            yield from _definitions_in(node.finalbody, kind)
        elif isinstance(node, getattr(ast, "Match", ())):
            for case in node.cases:
                yield from _definitions_in(case.body, kind)


def _matches(plan, code):
    """Whether the definition `code` matches the plan's signature `plan` by Q6; `def` and `async def` differ."""
    if type(plan) is not type(code) or _parameters(plan) != _parameters(code):
        return False
    plan_args, code_args = _arguments(plan), _arguments(code)
    for name, plan_arg in plan_args.items():
        code_arg = code_args[name]
        if plan_arg.annotation is not None and (code_arg.annotation is None
                                                or ast.dump(plan_arg.annotation) != ast.dump(code_arg.annotation)):
            return False
    plan_defaults, code_defaults = _defaults(plan), _defaults(code)
    for name, default in plan_defaults.items():
        if name not in code_defaults or ast.dump(default) != ast.dump(code_defaults[name]):
            return False
    return plan.returns is None or (code.returns is not None and ast.dump(plan.returns) == ast.dump(code.returns))


def _parameters(node):
    """[(kind, name)] of a definition's parameters in signature order."""
    args = node.args
    out = [("positional-only", a.arg) for a in args.posonlyargs]
    out += [("positional", a.arg) for a in args.args]
    if args.vararg:
        out.append(("*args", args.vararg.arg))
    out += [("keyword-only", a.arg) for a in args.kwonlyargs]
    if args.kwarg:
        out.append(("**kwargs", args.kwarg.arg))
    return out


def _arguments(node):
    args = node.args
    every = [*args.posonlyargs, *args.args, *([args.vararg] if args.vararg else []), *args.kwonlyargs,
             *([args.kwarg] if args.kwarg else [])]
    return {arg.arg: arg for arg in every}


def _defaults(node):
    """{parameter name: default} for the defaults a definition writes."""
    args = node.args
    positional = args.posonlyargs + args.args
    out = {arg.arg: default for arg, default in
           zip(positional[len(positional) - len(args.defaults):], args.defaults)} if args.defaults else {}
    out.update({arg.arg: default for arg, default in zip(args.kwonlyargs, args.kw_defaults) if default is not None})
    return out


def _signature_text(node):
    """The definition's signature, as one line without its body."""
    text = ast.unparse(node)
    return next(line.strip().rstrip(":") for line in text.splitlines()
                if line.lstrip().startswith(("def ", "async def ")))
