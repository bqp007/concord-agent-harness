"""What every page is built from: escaped elements, facts with their source, the page frame and its
Content-Security-Policy, the live context, and the style sheets and scripts of assets/."""
import contextvars
import html
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from .load import fmt_time, iso
from .model import elapsed_text, Fact, Projection


CSP = "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
VOID = frozenset(("br", "hr", "input", "link", "meta", "wbr"))


class Raw(str):
    """Markup that is already safe: built by h(), page() or the helpers below, never from record text."""


def esc(text) -> str:
    """Record text as plain text: every character with a meaning in HTML is escaped, quotes included."""
    return html.escape("" if text is None else str(text), quote=True)


def h(tag: str, attrs: Optional[dict] = None, *children) -> Raw:
    """One element. `tag` and the attribute names are constants of this file; attribute values and string children
    are escaped, Raw children are kept, None is skipped. Every page element is built with this."""
    pairs = "".join(' %s="%s"' % (name, esc(value)) for name, value in (attrs or {}).items() if value is not None)
    if tag in VOID:
        return Raw("<%s%s>" % (tag, pairs))
    inner = "".join(c if isinstance(c, Raw) else esc(c) for c in children if c is not None)
    return Raw("<%s%s>%s</%s>" % (tag, pairs, inner, tag))


def join(*parts) -> Raw:
    """Raw parts side by side; strings are escaped, None is skipped."""
    return Raw("".join(p if isinstance(p, Raw) else esc(p) for p in parts if p is not None))


def src_link(path: str, field_name: str = "") -> Raw:
    """The source link of a fact: a file:// URI of the record (percent-encoded), labeled with its file name and
    field."""
    label = os.path.basename(path.rstrip("/")) + (" · " + field_name if field_name else "")
    ctx = live_ctx()
    if ctx is None:
        return h("a", {"class": "src", "href": Path(os.path.abspath(path)).as_uri()}, label)
    key = ctx.evidence.get(os.path.abspath(path))
    if key:
        return h("a", {"class": "src", "href": "/evidence/%s/%s" % (ctx.task_id, key)}, label)
    return h("span", {"class": "src"}, label)


def fact_html(fact: Fact) -> Raw:
    """<div class="fact" data-fact=NAME>: the label, one value, the source link, then the placement."""
    ctx = live_ctx()
    if ctx is not None and fact.observed:
        when = h("span", {"class": "when"},
                 h("span", {"class": "observed", "data-observed": iso(ctx.observed)},
                   "observed at " + fmt_time(ctx.observed)),
                 ("; " + fact.when) if fact.when else None)
    else:
        when = h("span", {"class": "when"}, fact.when) if fact.when else None
    value = h("span", {"class": "v"}, fact.value)
    if ctx is not None and fact.elapsed is not None:
        started, estimate = fact.elapsed
        value = h("span", {"class": "v", "data-elapsed-since": format(started, ".3f"),
                           "data-estimate": "" if estimate is None else format(estimate, "g")},
                  elapsed_text(ctx.now - started, estimate))
    return h("div", {"class": "fact", "data-fact": fact.name},
             h("span", {"class": "k"}, fact.label), " ", value, " ",
             src_link(fact.source, fact.field), when)


def cutoff_banner(proj: Projection) -> Raw:
    """<p class="cutoff" data-cutoff=...>: the cutoff on every page. The horizon is named (data-horizon) for a
    snapshot or when the cutoff moved back to it; otherwise it is the time of this view, which a page of live records
    at a past cutoff never holds, so that the same records and cutoff give the same pages."""
    ctx = live_ctx()
    if ctx is not None:
        return live_banner(ctx)
    snap = proj.records.snapshot and proj.records.captured is not None
    attrs = {"class": "cutoff", "data-cutoff": iso(proj.cutoff)}
    if snap or proj.moved:
        attrs["data-horizon"] = iso(proj.horizon)
    if proj.moved:
        attrs["data-moved"] = "yes"
    text = ["Records as they stood at %s." % fmt_time(proj.cutoff)]
    if snap:
        text.append("The horizon is the snapshot's capture time, %s: a fact with no time of its own is known only "
                    "there." % fmt_time(proj.horizon))
    else:
        text.append("The horizon is the time of this view: a fact with no time of its own is known only there.")
    if proj.moved:
        text.append("The cutoff asked for, %s, is later than the horizon, so the view shows the horizon."
                    % fmt_time(proj.asked))
    return h("p", attrs, " ".join(text))


def page(title: str, depth: int, banner: Raw, body: Raw, wide: bool = False) -> str:
    """A whole page: language, viewport, the content security policy (scripts only from the page's own origin: the
    static view includes none, a live page only its context's script: /assets/live.js, or /assets/decide.js on
    the control page), the stylesheet at `depth` folders up, a skip link,
    the cutoff banner and the main landmark (class wide: the full window width, for the flow map and the board)."""
    rel = "../" * depth
    ctx = live_ctx()
    head = join(h("meta", {"charset": "utf-8"}),
                h("meta", {"name": "viewport", "content": "width=device-width, initial-scale=1"}),
                h("meta", {"http-equiv": "Content-Security-Policy", "content": CSP}),
                h("meta", {"name": "referrer", "content": "no-referrer"}),
                h("title", None, title), h("link", {"rel": "stylesheet", "href": rel + "assets/govern.css"}),
                h("script", {"src": ctx.script, "defer": "defer"}) if ctx is not None else None)
    attrs = None if ctx is None else {"data-version": str(ctx.version), "data-poll-ms": str(ctx.poll_ms)}
    body_el = h("body", attrs, h("a", {"class": "skip", "href": "#main"}, "Skip to content"), banner,
                h("main", {"id": "main", "class": "wide" if wide else None}, body))
    return "<!DOCTYPE html>\n" + h("html", {"lang": "en"}, h("head", None, head), body_el) + "\n"


ASSETS = Path(__file__).resolve().parent / "assets"


def asset(name: str) -> str:
    """The text of a style sheet or script of assets/."""
    return (ASSETS / name).read_text(encoding="utf-8")


# A script uses no innerHTML, eval or markup built from strings: record text reaches the page as text nodes.
GOVERN_CSS, FLOW_CSS = asset("govern.css"), asset("flow.css")
LIVE_CSS, LIVE_JS = asset("live.css"), asset("live.js")
DECIDE_CSS, DECIDE_JS = asset("decide.css"), asset("decide.js")
SESSION_PAGE = "sessions/unknown/index.html"
PLAN_FIELDS = ("Executor", "Risk", "Size", "Files", "Follow-through")


def _run_href(anchor: str) -> str:
    return SESSION_PAGE + "#" + anchor


def _folder_source(proj: Projection, run_id: str) -> str:
    """The record file a PR review links: its folder's meta.json (the PR gate's record), else the first file, else
    the folder."""
    for folder in proj.records.pr_folders:
        if folder.run_id == run_id:
            if "meta.json" in folder.files:
                return folder.files["meta.json"]
            return folder.files[sorted(folder.files)[0]] if folder.files else folder.path
    return proj.records.root


def live_badge() -> Optional[Raw]:
    return h("span", {"class": "live-badge"}, h("span", {"class": "pulse"}), "LIVE") if live_ctx() is not None else None


@dataclass
class LiveContext:
    """What a live page needs beyond the projection. LiveApp sets it (LIVE.set, then LIVE.reset) only while it
    renders one page; with no context (the static view) every render function gives A1's output unchanged."""
    task_id: str                  # the task whose registered records the page may link ("_inbox" for the inbox)
    evidence: Dict[str, str]      # {absolute path: key} of the records registered for task_id
    version: int
    poll_ms: int                  # int(poll * 1000)
    observed: float
    probed: Optional[float]
    now: float                    # time.time() when the page is rendered (elapsed facts)
    root: str                     # the records root
    decisions: List[dict] = field(default_factory=list)   # the task's decisions, on its task page only
    script: str = "/assets/live.js"   # the page's one script; the control page's is /assets/decide.js (step B)
    ticket: Optional["TicketRef"] = None   # step B: the task takes decisions (resolve_ticket)
    assignments: Optional[List["AssignmentView"]] = None   # step B: the task page's assignment tree


LIVE = contextvars.ContextVar("govern_live", default=None)


def live_ctx() -> Optional[LiveContext]:
    """The LiveContext of the page being rendered in this thread; None for the static view."""
    return LIVE.get()


LIVE_TONE = {"closing": "amber", "holder-unverified": "amber", "opened-unverified": "amber", "unknown": "amber",
             "abort-recorded-end-unverified": "amber", "holder-gone": "red", "ended-not-recorded": "red",
             "close-incomplete": "red", "abort-recorded-executor-running": "red"}


def live_banner(ctx: LiveContext) -> Raw:
    """<p class="live" data-version=V>Live view: records <span class="observed" data-observed=ISO>observed at
    TIME</span>, processes probed at <span class="probed">TIME</span>. This page updates itself every N s.</p>,
    TIME by fmt_time (the probed span holds "not yet" when ctx.probed is None), ISO by iso(ctx.observed), N =
    format(ctx.poll_ms / 1000, "g"). Built with h() and join(). On a page whose script is not live.js (step B's
    control page) the last sentence is instead: This page does not update itself, so nothing you type is lost;
    reload it to see newer records."""
    if ctx.script == "/assets/live.js":
        tail = ". This page updates itself every %s s." % format(ctx.poll_ms / 1000, "g")
    else:
        tail = ". This page does not update itself, so nothing you type is lost; reload it to see newer records."
    return h("p", {"class": "live", "data-version": str(ctx.version)},
             "Live view: records ",
             h("span", {"class": "observed", "data-observed": iso(ctx.observed)}, "observed at " + fmt_time(ctx.observed)),
             ", processes probed at ",
             h("span", {"class": "probed"}, fmt_time(ctx.probed) if ctx.probed is not None else "not yet"),
             tail)
