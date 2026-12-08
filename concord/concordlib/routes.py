"""Route records (--route): the action the session sent a ticket's problem to, its reason and, when known, its
outcome, one JSON line each in <runs root>/routes.jsonl. The routes are the rows of /concord:run's routing table."""
import os
from datetime import datetime, timezone

from .base import die, read_plan, repo_root, runs_root, ticket_id
from .records import read_jsonl
from .store import append_record, decision_lock

ROUTES = ("direct", "repair", "ask", "needs-decision", "plan")
OUTCOMES = ("delivered", "withheld", "rerouted", "stopped")


def cmd_route(args):
    """--route ACTION --note REASON [--outcome OUTCOME], for the ticket of --plan or, without a plan, --label."""
    repo = repo_root(args.repo or os.getcwd())
    reason = (args.note or "").strip()
    if not reason:
        die('--route needs its reason: --note "<why this route>"')
    if args.plan_given:
        _plan, plan_rel, _text = read_plan(repo, args.plan)
        ticket = ticket_id(repo, plan_rel)[0]
    elif (args.label or "").strip():
        plan_rel, ticket = None, args.label.strip()
    else:
        die("--route needs its ticket: --plan PLAN_<ticket>.md, or --label <ticket> for a ticket without a plan")
    rec = {"v": 1, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "route": args.route,
           "ticket": ticket, "plan": plan_rel, "reason": reason, "outcome": args.outcome}
    root = runs_root(repo)
    with decision_lock(root):
        append_record(root / "routes.jsonl", rec)
    print(f"route recorded: {args.route} for {plan_rel or ticket}" + (f", outcome {args.outcome}" if args.outcome else ""))
    return 0


def report_section(root, tid):
    """The test report's `## Routes` section: the ticket's routes in the order they were recorded."""
    rows = [r for r in read_jsonl(root / "routes.jsonl") if r.get("ticket") == tid]
    return ["", "## Routes", ""] + ([f"- {r.get('route')}: {r.get('reason')}"
                                     + (f" (outcome: {r['outcome']})" if r.get("outcome") else "") for r in rows]
                                    or ["none recorded"])
