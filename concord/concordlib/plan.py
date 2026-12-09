"""Pure readers of a plan text: phases, fields, scopes, acceptance commands and the approval-relevant text.

The module reads plan text only. It uses the standard library only, calls no `die`, keeps no module state and writes
nothing.
"""

import hashlib
import re

# ---------- plan parsing ----------
PHASE_HEAD = re.compile(r"^(#{1,6})\s*Phase\s+(\d+(?:\.\d+)*)\b.*$", re.I | re.M)
PHASE_WORD = re.compile(r"(\d+)(?:\.([1-9]\d*))?")
FIELD_NAMES = ("Executor|Purpose|Risk|Files|Follow-through|Context|Interfaces|Notes|Inputs|Steps|Examples?|Edge cases|"
               "Decisions|"
               "Budget|Baseline|Characterize|Acceptance|Out of scope|Size|After")
FIELD = re.compile(r"^\s*(?:[-*]\s*)?\**\s*(" + FIELD_NAMES + r")(?:(?<=inputs)\s+(?:and\s[^:*\n]{1,40}|"
                   r"\([^():*\n]{1,40}\)))?\s*\**\s*:", re.I)

MARKED = re.compile(r"\(characterization\b[^)]*\)", re.I)
ACC_ITEM = re.compile(r"(?:[-*]|\d+\.)")

VERIFY_SKIP = ("open questions", "handoff", "passes")   # headings of prose written after the plan-verifier approved
ATX_HEAD = re.compile(r"^ {0,3}(#{1,2})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")    # an ATX heading of level 1 or 2
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")

AFTER_LEAD = re.compile(r"\s*(?:and\s+)?(?:(?:phases?\s*|p\s*)?\d+(?:\.\d+)*"
                        r"(?:\s*(?:&|\band\b)\s*|\s+)?)*", re.I)

SCHEDULE_FIELDS = ("executor", "size", "after", "notes")
LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s")

GOVERN_LINE = re.compile(r"Governance:[ \t]*on")


class PlanError(Exception):
    """A plan read that failed: `code` is the exit code the dispatcher would give it."""

    def __init__(self, message, code=2):
        super().__init__(message)
        self.code = code


def clean_executor_name(value):
    """'sonnet (Claude subscription)' -> 'sonnet'; 'deepseek-pro - cheap' -> 'deepseek-pro'."""
    value = re.sub(r"\([^)]*\)", " ", value or "")
    value = re.split(r"\s+[—–]\s*|\s+-\s|\s{2,}", value.strip(), maxsplit=1)[0]
    return clean_path(value)


def phase_key(value):
    """2 for a whole phase ("02" gives 2), "N.k" for a sub-phase, None for anything else."""
    text = str(value).strip()
    m = PHASE_WORD.fullmatch(text)
    if not m:
        return None
    return int(m.group(1)) if m.group(2) is None else f"{int(m.group(1))}.{int(m.group(2))}"


def heading_spans(plan_text, fenced=frozenset()):
    """(key, start, end) of each phase heading whose line does not start at an offset in `fenced`: its text runs to the
    next heading of the same or a higher level, or to the next phase heading, whichever comes first; a heading on a
    line in `fenced` neither starts nor ends one. approval_text calls it with no fenced lines (the hash of a plan
    read stays what it was); every other reader goes through phase_spans."""
    heads = [h for h in PHASE_HEAD.finditer(plan_text) if phase_key(h.group(2)) is not None and h.start() not in fenced]
    spans = []
    for head in heads:
        level = re.compile(r"^#{1,%d}\s" % len(head.group(1)), re.M)
        nxt = next((m.start() for m in level.finditer(plan_text, head.end()) if m.start() not in fenced), None)
        later = next((h for h in heads if h.start() > head.end()), None)
        stops = [p for p in (nxt, later.start() if later else None) if p]
        spans.append((phase_key(head.group(2)), head.start(), min(stops) if stops else len(plan_text)))
    return spans


def fenced_starts(text):
    """Offsets of the lines (split at newlines, as `^` in a re.M pattern sees them) inside a closed code fence."""
    lines, starts, pos = text.split("\n"), [], 0
    for line in lines:
        starts.append(pos)
        pos += len(line) + 1
    return frozenset(starts[i] for i in fenced_lines(lines))


def phase_spans(plan_text):
    """(key, start, end) of each phase's text (heading_spans): a heading inside a closed code fence, such as an example
    of a phase, neither starts nor ends a phase. Two spans with one key are a duplicate phase: readers take the first
    and --lint names it."""
    return heading_spans(plan_text, fenced_starts(plan_text))


def extract_phase(plan_text, number):
    spans = phase_spans(plan_text)
    wanted = phase_key(number)
    for key, start, end in spans:
        if key == wanted:
            return plan_text[start:end].strip()
    found = ", ".join(str(key) for key, _, _ in spans) or "none"
    raise PlanError(f"phase {number} not found in plan (phases found: {found})", 2)


def field_names(phase_text):
    """The field names of a phase as written, one per line that names a field outside a closed code fence."""
    lines = phase_text.splitlines()
    fenced = fenced_lines(lines)
    return [m.group(1) for i, line in enumerate(lines) if i not in fenced and (m := FIELD.match(line))]


def field_block(phase_text, name):
    """Return (inline_value, following_lines) for a `Name:` field: the first line outside a closed code fence that names
    it, and the lines after it up to the next field, a heading, or a blank line after content (the inline value counts
    as content). A line inside a closed code fence is neither a field, a boundary nor a following line, so an example
    in a fence is never read as the phase's own field."""
    lines = phase_text.splitlines()
    fenced = fenced_lines(lines)
    for i, line in enumerate(lines):
        m = None if i in fenced else FIELD.match(line)
        if m and m.group(1).lower() == name.lower():
            inline = line[m.end():].strip()
            body = []
            for j in range(i + 1, len(lines)):
                nxt = lines[j]
                if j in fenced:
                    continue
                if FIELD.match(nxt) or nxt.lstrip().startswith("#"):
                    break
                if not nxt.strip():
                    if body or inline:
                        break
                    continue
                body.append(nxt)
            return inline, body
    return "", []


def clean_path(token):
    token = token.strip().strip("`'\"*").strip()
    if token.startswith("./"):
        token = token[2:]
    return token


def parse_executor(phase_text):
    inline, body = field_block(phase_text, "Executor")
    value = inline or (re.sub(r"^\s*[-*]\s*", "", body[0]) if body else "")
    return clean_executor_name(value)


def parse_files(phase_text):
    """The phase's write scope: its `Files:` entries, then the `Follow-through:` entries that Files does not list."""
    own, follow = parse_scope(phase_text)
    return own + follow


def parse_scope(phase_text):
    """(`Files:` entries, `Follow-through:` entries that Files does not list). Follow-through names the files that
    change only because the phase's change requires it, such as docs and build lists; it never makes a file of the
    Test plan writable (acceptance_list reads Files alone)."""
    own = parse_paths(phase_text, "Files")
    return own, [p for p in parse_paths(phase_text, "Follow-through") if p not in own]


def parse_paths(phase_text, name):
    inline, body = field_block(phase_text, name)
    spans = []

    def hide(s):
        """A backticked span is one path, its spaces, commas and parentheses included: it is set aside as a
        placeholder before notes are dropped and the entry is split, and put back after."""
        def keep(m):
            spans.append(m.group(1))
            return f"\0{len(spans) - 1}\0"
        return re.sub(r"`([^`\n]*)`", keep, s)

    show = lambda t: re.sub(r"\0(\d+)\0", lambda m: spans[int(m.group(1))], t)
    strip_notes = lambda s: re.sub(r"\([^)]*\)", " ", s)
    inline = strip_notes(hide(inline)).strip()
    # Comma-separated when commas are present (paths may contain spaces), else whitespace-separated.
    toks = re.split(r"\s*,\s*", inline) if "," in inline else inline.split()
    for line in body:
        line = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", strip_notes(hide(line)))   # a list marker, never a glob's `*`
        toks.append(re.split(r"\s+[-:]", line.strip(), maxsplit=1)[0])
    out = []
    for t in (clean_entry(show(t)) for t in toks):
        if t and t.lower() != "none" and re.search(r"[A-Za-z0-9]", t):
            out.append(t)
    return out


def clean_entry(token):
    """A path or glob of a `Files:` or `Follow-through:` entry (`docs/**`, `**/CMakeLists.txt`, `*.cmake`): quotes and
    backticks go, every `*` of the glob stays, and markdown bold around a path (`**a.py**`) goes."""
    token = token.strip().strip("`'\"").strip()
    inner = token[2:-2]
    if len(token) > 4 and token.startswith("**") and token.endswith("**") and inner[:1] != "/" and inner[-1:] != "/":
        token = inner.strip().strip("`'\"")
    return token[2:] if token.startswith("./") else token


def parse_acceptance(phase_text):
    return [cmd for cmd, _tail in acceptance_tails(phase_text)]


def parse_backticked(phase_text, name):
    inline, body = field_block(phase_text, name)
    out = []
    for line in ([inline] if inline else []) + body:
        out += re.findall(r"`([^`]+)`", line)
    return out


def text_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def acceptance_lines(phase_text):
    """[(line, item)] of the `Acceptance:` field: its inline value (an item), then each following line, an item when it
    starts with a list marker (`-`, `*`, `1.`). Any other line continues the item before it: it is prose."""
    inline, body = field_block(phase_text, "Acceptance")
    return ([(inline, True)] if inline else []) + [(line, bool(ACC_ITEM.match(line.strip()))) for line in body]


def command_spans(line):
    """(commands, notes): the matches of the backticked spans of one item line. A span after a `(` that no `)` has
    closed yet (parentheses counted outside the spans) sits in a parenthesised note, such as `(fails until `f()`
    exists)`: it is the note's inline code, not a command."""
    cmds, notes, depth, pos = [], [], 0, 0
    for m in re.finditer(r"`([^`]+)`", line):
        for ch in line[pos:m.start()]:
            depth = depth + 1 if ch == "(" else max(depth - 1, 0) if ch == ")" else depth
        (notes if depth else cmds).append(m)
        pos = m.end()
    return cmds, notes


def acceptance_tails(phase_text):
    """[(command, tail)]: the acceptance commands, in order, are the backticked spans of the inline value and of each
    item line, minus the spans inside a parenthesised note (command_spans). `tail` is the text after the command's
    closing backtick up to the next command on its line or the line end, notes included. A continuation line is
    prose: its stripped text is appended, after one space, to the tail of the last command produced so far."""
    out = []
    for line, item in acceptance_lines(phase_text):
        if not item:
            if out:
                cmd, tail = out[-1]
                out[-1] = (cmd, tail + " " + line.strip())
            continue
        cmds, _notes = command_spans(line)
        for m, nxt in zip(cmds, cmds[1:] + [None]):
            out.append((m.group(1), line[m.end():nxt.start() if nxt else len(line)]))
    return out


def parse_acceptance_marked(phase_text):
    """Like parse_acceptance, but each command carries whether its tail holds the marker `(characterization...)`
    (case-insensitive). Same commands and order as parse_acceptance."""
    return [(cmd, bool(MARKED.search(tail))) for cmd, tail in acceptance_tails(phase_text)]


def parse_word(phase_text, name, choices, default):
    """First word of a one-word field such as `Risk: high (untrusted input)`."""
    inline, body = field_block(phase_text, name)
    value = (inline or (body[0] if body else "")).strip().lower()
    word = re.split(r"[\s(,;:.]", value, maxsplit=1)[0] if value else ""
    return word if word in choices else default


def parse_notes_pointers(phase_text):
    """[(spec, line)] for the phase's `Notes:` pointers: `path:name` or `path:a-b` plus a few words each."""
    inline, body = field_block(phase_text, "Notes")
    out = []
    for line in ([inline] if inline else []) + body:
        raw = re.sub(r"^\s*[-*]\s*", "", line).strip()
        spec = raw.split()[0].strip("`'\"") if raw else ""
        if spec and ":" in spec and not spec.startswith(("http:", "https:")):
            out.append((spec, raw))
    return out


def plan_rows(plan_text):
    """The rows of the plan's `## Test plan` table, each a dict from a casefolded header cell to the row's cell (the
    first column of a header given twice; a missing cell is absent). An escaped pipe stays in its cell. A `## Test plan`
    heading inside a closed code fence (an example, or a heading of the fenced ticket) starts no section."""
    header, rows = None, []
    for line in plan_section(plan_text, "Test plan", fences=True):
        if not line.strip().startswith("|"):
            if header is not None:
                break
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        if header is None:
            header = [c.casefold() for c in cells]
        elif not all(re.fullmatch(r":?-+:?", c) for c in cells if c):      # not the header separator row
            row = {}
            for name, cell in zip(header, cells):
                row.setdefault(name, cell)
            rows.append(row)
    return rows


def row_action(row):
    """A Test plan row's action: the first word of its Action cell, upper-cased (KEEP, EXTEND, REPLACE, ...), or ''."""
    words = re.sub(r"[`*_]", " ", row.get("action", "")).split()
    return words[0].upper() if words else ""


NO_SOURCE = ("", "-", "–", "—", "none", "n/a", "na", "tbd", "todo", "?")


def row_source(row):
    """A Test plan row's Source cell, or '' when it has none: an empty cell, a dash, `none`, `n/a`, `TBD`, `?` or a
    `<...>` placeholder such as the template's."""
    source = row.get("source", "").strip().strip("`").strip()
    return "" if source.casefold() in NO_SOURCE or re.fullmatch(r"<[^>]*>", source) else source


def test_plan_files(plan_text):
    """The paths in the Home column of the plan's `## Test plan` table. These files grade each phase, so an
    implementer must not edit them: start_state hashes them before the run and finish_run compares them after.
    Backticks are stripped, a comma-separated cell splits into its paths, and a `-` or `<...>` placeholder names no
    file. A table without a `Home` header names no file."""
    out = []
    for row in plan_rows(plan_text):
        for tok in row.get("home", "").split(","):
            tok = clean_path(tok)
            if tok and tok != "-" and not re.search(r"[<>]", tok):
                out.append(tok)
    return list(dict.fromkeys(out))


def plan_number(text, label):
    m = re.search(rf"^{label}:\s*~?(\d[\d,_]*)", text, re.M)          # `Size: ~1,200 lines` is 1200
    return int(re.sub(r"[,_]", "", m.group(1))) if m else None


def fenced_lines(lines):
    """Indices of the lines of each closed code fence, its fence lines included. A fence that never closes is no fence,
    so it can never hide a heading."""
    inside, start, mark = set(), None, ""
    for i, line in enumerate(lines):
        m = FENCE.match(line)
        if not m:
            continue
        if start is None:
            start, mark = i, m.group(1)
        elif m.group(1)[0] == mark[0] and len(m.group(1)) >= len(mark) and not line.strip().strip(mark[0]):
            inside.update(range(start, i + 1))
            start = None
    return inside


def approval_text(text):
    """The approval-relevant text of a plan: everything except the prose of `## Open questions`, `## Handoff` and
    `## Passes`. A skipped section ends at the next ATX heading of level 1 or 2 (up to three leading spaces) and at a
    phase heading of any level, so a phase is included wherever it sits. A heading is matched by its whole text,
    ignoring case and spacing, so `## Handoff contract` is read. A heading inside a closed code fence never starts a
    skipped section, and every heading ends one, fenced or not: a fence never hides a heading, because a fence that
    pairs with the wrong closing line could otherwise hide a whole section from the approval. A phase's own text, as
    heading_spans cuts it with every heading counted, is always read: a skip heading inside a phase hides nothing,
    because what makes a phase pass must not change without a new approval. That cut reaches at least as far as the
    fence-aware one (phase_spans) that every reader of a phase applies to this text, so a phase is read whole."""
    lines = text.splitlines()
    starts, pos = [], 0
    for raw in text.splitlines(keepends=True):
        starts.append(pos)
        pos += len(raw)
    spans = [(start, end) for _, start, end in heading_spans(text)]
    fenced = fenced_lines(lines)
    keep, skip = [], False
    for i, line in enumerate(lines):
        head = ATX_HEAD.match(line)
        if PHASE_HEAD.match(line) or any(start <= starts[i] < end for start, end in spans):
            skip = False
        elif head:
            skip = (i not in fenced and head.group(1) == "##"
                    and " ".join((head.group(2) or "").split()).lower() in VERIFY_SKIP)
        if not skip:
            keep.append(line)
    return "\n".join(keep)


def verified_hash(text):
    """16-hex hash of the approval-relevant text of a plan; the name of its plan read."""
    return hashlib.sha256(approval_text(text).encode()).hexdigest()[:16]


def current_revision(root, entry, text):
    """The ticket's revision that the plan text on disk (`text`) holds, as {"n", "hash", "path"} (path: its plan read):
    the newest revision with that approval text, else (edits nobody approved, or no text) the newest approved revision;
    None for a ticket with no revision. The newest approved revision is the one approved last (`last_approved`), also
    when its text was approved before and that approval added no revision; an entry that names none (recorded before
    approvals named it) takes its last revision. The gate admits only the first kind, so a run and every reader of the
    revision (drift, the hook, the report, the review packet) agree on it, also after the plan is put back to an
    earlier approved text."""
    revs = (entry or {}).get("revisions") or []
    h = verified_hash(text) if text else None
    newest = next((r for r in revs if r["n"] == (entry or {}).get("last_approved")), revs[-1] if revs else None)
    rev = next((r for r in reversed(revs) if r["hash"] == h), newest)
    return rev and {"n": rev["n"], "hash": rev["hash"], "path": root / "plan-reads" / f"{rev['hash']}.md"}


def governed(text):
    """Whether a plan text opts in to task governance: a line `Governance: on` outside every closed code fence."""
    lines = (text or "").splitlines()
    fenced = fenced_lines(lines)
    return any(i not in fenced and GOVERN_LINE.fullmatch(line.strip()) for i, line in enumerate(lines))


def est_after(phase_text):
    """([(phase number, reason)], [items naming no phase]) from `After: 1 waits for 2 files, Phase 3 and 4 (reason)`:
    only the leading number run of an item counts (an optional Phase, Phases or P before each number, numbers joined
    by `and`, `&` or spaces), so a digit later in the item is never a wait. A comma, a semicolon, a bullet line or
    the `)` that closes a reason ends an item (a comma inside parentheses does not); its parenthesized text is the
    reason, else the rest of the item after the run is. An item with no leading number (other than `none`, `-` or
    `and`) is linted."""
    inline, body = field_block(phase_text, "After")
    value = " ".join([re.sub(r"^[-*+]\s+", "", inline)]
                     + [re.sub(r"^[-*+]\s+", "; ", ln.strip()) for ln in body]) + ","
    out, bad, depth, item = [], [], 0, ""
    for ch in value:
        depth += (ch == "(") - (ch == ")")
        if depth > 0 or ch not in ",;":
            item += ch
        if depth > 0 or ch not in ",;)":
            continue
        text = item.strip()
        if text:
            head, _sep, rest = text.partition("(")
            run = AFTER_LEAD.match(head).group(0)
            nums = [phase_key(x) for x in re.findall(r"\d+(?:\.\d+)*", run)]
            reason = rest.rsplit(")", 1)[0].strip() if rest else head[len(run):].strip()
            out += [(x, reason) for x in nums if x is not None]
            if not any(x is not None for x in nums) and head.strip().lower() not in ("none", "-", "and"):
                bad.append(text)
        depth, item = 0, ""
    if item.strip():
        bad.append(item.strip())             # a `(` still open at the end of the value
    return out, bad


def plan_section(text, name, fences=False):
    """Body lines of the plan's `## <name>` section: the heading's first words, up to the next `## ` heading. With
    `fences`, a heading inside a closed code fence (an example) neither starts nor ends a section."""
    lines = text.splitlines()
    fenced = fenced_lines(lines) if fences else set()
    body, keep = [], False
    for i, line in enumerate(lines):
        if line.startswith("## ") and i not in fenced:
            keep = line.casefold().startswith(f"## {name}".casefold())
            continue
        if keep:
            body.append(line)
    while body and not body[-1].strip():
        body.pop()
    while body and not body[0].strip():
        body.pop(0)
    return body


TICKET_SECTIONS = ("Ticket", "Settled", "Defaults taken")


def ticket_record(plan_text):
    """The plan's ticket record: its `## Ticket` (the ticket verbatim, in a code fence), `## Settled` (the owner's
    answers) and `## Defaults taken` (the planner's defaults, each with its alternatives, evidence and source)
    sections, in that order, each under its heading; "" when the plan has none of them. All three are approval text, so
    the record is bound to the approved revision like the phases. A ticket outside a fence ends at its own first `## `
    heading (ticket_outside_fence)."""
    parts = []
    for name in TICKET_SECTIONS:
        body = plan_section(plan_text, name, fences=True)
        if body:
            parts.append(f"## {name}\n" + "\n".join(body))
    return "\n\n".join(parts)


def ticket_outside_fence(plan_text):
    """Where the record's copy of a ticket that stands outside a code fence ends: the `## ` heading that ends the
    plan's `## Ticket` section, in backticks, or "the end of the plan"; None when every line of the section that holds
    text is inside a closed fence, or when no `## Ticket` section holds text. A ticket pasted bare loses everything
    after its own first `## ` heading, which every plan reader takes for part of the plan (a phase, the Test plan, a
    section the approval skips); a fence keeps the whole ticket in the ticket record."""
    lines = plan_text.splitlines()
    fenced = fenced_lines(lines)
    heads = [i for i, line in enumerate(lines) if line.startswith("## ") and i not in fenced]
    for k, i in enumerate(heads):
        if not lines[i].casefold().startswith("## ticket"):
            continue
        end = heads[k + 1] if k + 1 < len(heads) else len(lines)
        text = [j for j in range(i + 1, end) if lines[j].strip()]
        if text and not all(j in fenced for j in text):
            return f"`{lines[end].strip()}`" if end < len(lines) else "the end of the plan"
    return None


def default_entries(plan_text):
    """The entries of `## Defaults taken`: each list item with its continuation lines, as one string."""
    entries = []
    for line in plan_section(plan_text, "Defaults taken", fences=True):
        if LIST_ITEM.match(line):
            entries.append(line.strip())
        elif entries and line.strip():
            entries[-1] += " " + line.strip()
    return entries


def phase_requirements(phase_text):
    """What a PASS of the phase stands for: its text without its Executor:, Size:, After: and Notes: fields (who writes
    it, how large it is, when it runs and where its code is, not what it must do or how it is checked), trailing spaces
    and blank lines dropped. Each such field is the first line that names it outside a code fence and without
    indentation; a field with no value on that line also covers the list below it, up to a line that is no list item,
    indented line or blank line, or that names a field."""
    lines = phase_text.splitlines()
    fenced, drop = fenced_lines(lines), set()
    for name in SCHEDULE_FIELDS:
        at = next((i for i, line in enumerate(lines) if i not in fenced and not line[:1].isspace()
                   and (m := FIELD.match(line)) and m.group(1).lower() == name), None)
        if at is None:
            continue
        drop.add(at)
        if lines[at][FIELD.match(lines[at]).end():].strip():
            continue
        for i in range(at + 1, len(lines)):
            line = lines[i]
            if i in fenced or FIELD.match(line) or (line.strip() and not line[:1].isspace() and not LIST_ITEM.match(line)):
                break
            drop.add(i)
    return "\n".join(line.rstrip() for i, line in enumerate(lines) if i not in drop and line.strip())
