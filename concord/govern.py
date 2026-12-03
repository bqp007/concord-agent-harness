#!/usr/bin/env python3
"""Concord task governance, steps A1 and A2: a read-only view of Concord's records, as static pages or served live.

    python3 concord/govern.py view [--repo DIR] [--records DIR] [--at TIME] --out DIR
    python3 concord/govern.py serve [--repo DIR] [--port N] [--poll S] [--probe S]

The view projects the records Concord 3.3.0 and earlier wrote (the tickets in drift.json, the run folders, the plan
reads, the test reports) into static HTML pages: an inbox of the owner's open items, a page per task, and a page per
session with each run as an anchor on it. It renders them as they stood at a cutoff time (--at, now by default): a
fact shows only when it can be placed at or before the cutoff, by its own timestamp, by a bound, or by the capture time
of a records snapshot (--records); otherwise it shows as unknown. It writes nothing but the export folder, makes no
model call and needs nothing beyond the standard library (Python 3.9+).

serve (step A2) shows the same pages live on 127.0.0.1 with the cutoff at now, with process checks, the silent failures
and step B's decision control. It writes nothing to the records itself; its only file is the observation log, and a
decision is committed by the dispatcher.

The modules are in concordlib/view/, in this order: load (the records and the cutoff), process (the process checks and
live run states), model (the projection), html (the page frame, the style sheets and scripts), flow (a task's Flow tab),
pages, server (the loopback server), export, decide (the decision control) and live (the monitor and its pages).
"""
import argparse
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if sys.path[:1] != [str(HERE)]:
    sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True   # as concord.py: no bytecode cache of the package, which the tamper watch hashes
from concordlib.view.load import find_records, load_records
from concordlib.view.model import project
from concordlib.view.pages import render
from concordlib.view.export import MANIFEST, _guarded_by, write_export
from concordlib.view.live import serve


def parse_at(text: str) -> float:
    """--at as epoch seconds: a number, or ISO-8601 (a trailing "Z" is UTC; a time without a zone is local time).
    Raise ValueError when it is neither."""
    text = (text or "").strip()
    try:
        value = float(text)
    except ValueError:
        value = None
    if value is None:
        stamp = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            value = datetime.fromisoformat(stamp).timestamp()    # a time without a zone is local time
        except (ValueError, OverflowError, OSError):
            raise ValueError("not a time: %s" % text)
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError("not a finite time: %s" % text)
    try:
        datetime.fromtimestamp(value, timezone.utc)              # a time the pages cannot show is no time
    except (ValueError, OverflowError, OSError):
        raise ValueError("time out of range: %s" % text)
    return value


def main(argv=None) -> int:
    """`view [--repo DIR] [--records DIR] [--at TIME] --out DIR` (argparse; no subcommand, an unknown option or a
    missing --out exits 2 with the usage). --repo (default ".") and --records cannot both be given. Order, writing
    nothing until every check passed: now = time.time() (once); asked = parse_at(--at) or now (unreadable: exit 2,
    "govern.py: unreadable --at ..."); live records: find_records(--repo) (ValueError: exit 2 with its message, which
    names --repo); a snapshot: --records must be a directory (else exit 2 naming --records). --out guard (exit 2,
    naming --out): realpath(--out) must not be inside realpath of the records root, the git common dir (live), or
    the snapshot root; an existing --out must be a directory that is empty or holds MANIFEST. Then load_records,
    project(records, asked, now), render, write_export, print "govern.py: wrote N files to OUT" and exit 0."""
    top = argparse.ArgumentParser(prog="govern.py", description="Read-only views of Concord's records.")
    sub = top.add_subparsers(dest="command", metavar="{view,serve}")
    sub.required = True
    parser = sub.add_parser("view", help="render the records into static HTML pages")
    parser.add_argument("--repo", default=None, metavar="DIR", help="the checkout whose records to read (default .)")
    parser.add_argument("--records", default=None, metavar="DIR", help="a records snapshot folder instead of --repo")
    parser.add_argument("--at", default=None, metavar="TIME", help="the cutoff: epoch seconds or ISO-8601 (default now)")
    parser.add_argument("--out", required=True, metavar="DIR", help="the export folder")
    live = sub.add_parser("serve", help="serve the pages live on 127.0.0.1, kept current, with process checks")
    live.add_argument("--repo", default=None, metavar="DIR", help="the checkout whose records to read (default .)")
    live.add_argument("--port", default=0, type=int, metavar="N", help="the port (default 0: the system picks one)")
    live.add_argument("--poll", default=2.0, type=float, metavar="S", help="seconds between record reads (default 2)")
    live.add_argument("--probe", default=5.0, type=float, metavar="S",
                      help="seconds between process probes of open runs (default 5)")
    args = top.parse_args(argv)
    if args.command == "serve":
        return serve(args)
    if args.repo is not None and args.records is not None:
        parser.error("use --repo or --records, not both")

    def fail(message: str) -> int:
        print("govern.py: " + message, file=sys.stderr)
        return 2

    now = time.time()
    asked = now
    if args.at is not None:
        try:
            asked = parse_at(args.at)
        except ValueError:
            return fail("unreadable --at %s (use epoch seconds or ISO-8601)" % args.at)
    snapshot = args.records is not None
    common = None
    if snapshot:
        if not os.path.isdir(args.records):
            return fail("--records %s is not a directory" % args.records)
        root = os.path.abspath(args.records)
        guarded = [root]
    else:
        try:
            root, common = find_records(args.repo if args.repo is not None else ".")
        except ValueError as err:
            return fail(str(err))
        guarded = [root, common]
    hit = _guarded_by(args.out, guarded)
    if hit is not None:
        return fail("--out %s is inside the records or the Git metadata (%s)" % (args.out, hit))
    if os.path.lexists(args.out):
        if not os.path.isdir(args.out):
            return fail("--out %s exists and is not a directory" % args.out)
        if os.listdir(args.out) and not os.path.isfile(os.path.join(args.out, MANIFEST)):
            return fail("--out %s is not empty and holds no %s file from an earlier view" % (args.out, MANIFEST))
    records = load_records(root, snapshot, common)
    files = render(project(records, asked, now))
    try:
        write_export(args.out, files)
    except (OSError, ValueError) as err:
        print("govern.py: cannot write --out %s: %s" % (args.out, err), file=sys.stderr)
        return 1
    print("govern.py: wrote %d files to %s" % (len(files), args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
