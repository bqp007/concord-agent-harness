"""Route records (--route): the action the session sent a ticket's problem to, its reason and, when known, its
outcome, one JSON line each in <runs root>/routes.jsonl. The routes are the rows of /concord:run's routing table."""
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from .base import die, read_plan, repo_root, runs_root, ticket_id
from .records import read_jsonl
from .store import append_record, decision_lock

ROUTES = ("direct", "repair", "ask", "needs-decision", "plan")
OUTCOMES = ("delivered", "withheld", "rerouted", "stopped")


def cmd_route(args):
    """--route ACTION --note REASON [--outcome OUTCOME] [--model MODEL], for the ticket of --plan or, without a plan,
    --label; MODEL is the model that implemented the ticket. The plan's report also lists the routes recorded without a
    plan under the ticket's name (PLAN_<name>.md) or, given with --plan, under --label: a direct ticket that grew into a
    plan keeps its earlier routes. A needs-decision route that ends delivered exits 2: the workflow withholds a
    candidate while the owner's decision is open."""
    repo = repo_root(args.repo or os.getcwd())
    reason = (args.note or "").strip()
    if not reason:
        die('--route needs its reason: --note "<why this route>"')
    if args.route == "needs-decision" and args.outcome == "delivered":
        die("--route needs-decision cannot end delivered: a candidate made while the owner's decision is open is "
            "withheld (--outcome withheld); once the owner decides, record the route the answer led to")
    label = (args.label or "").strip() or None
    if args.plan_given:
        _plan, plan_rel, _text = read_plan(repo, args.plan)
        ticket = ticket_id(repo, plan_rel)[0]
    elif label:
        plan_rel, ticket = None, label
    else:
        die("--route needs its ticket: --plan PLAN_<ticket>.md, or --label <ticket> for a ticket without a plan")
    rec = {"v": 1, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "route": args.route,
           "ticket": ticket, "plan": plan_rel, "label": label, "reason": reason, "outcome": args.outcome,
           "model": args.model}
    root = runs_root(repo)
    with decision_lock(root):
        append_record(root / "routes.jsonl", rec)
    linked = f", linked to {label}" if plan_rel and label else ""
    print(f"route recorded: {args.route} for {plan_rel or ticket}{linked}"
          + (f", outcome {args.outcome}" if args.outcome else "") + (f", implemented by {args.model}" if args.model else ""))
    return 0


def report_section(root, tid, plan_rel):
    """The test report's `## Routes` section, in the order the routes were recorded: the ticket's routes and those
    recorded without a plan under the ticket's name (`<name>` of its plan file PLAN_<name>.md) or under a label that
    one of its routes links to it."""
    every = read_jsonl(root / "routes.jsonl")
    labels = {r["label"] for r in every if r.get("ticket") == tid and r.get("label")}
    labels |= set(re.findall(r"^PLAN_(.+)\.md$", Path(plan_rel).name))
    rows = [r for r in every if r.get("ticket") == tid or (not r.get("plan") and r.get("ticket") in labels)]
    return ["", "## Routes", ""] + ([f"- {r.get('route')}: {r.get('reason')}"
                                     + (f" (outcome: {r['outcome']})" if r.get("outcome") else "") for r in rows]
                                    or ["none recorded"])
