"""Command line: receive spans, list subjects, print a timeline."""

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import alerts, collect, timeline
from .export import export
from .store import Store


def main() -> None:
    p = argparse.ArgumentParser(prog="wakelog", description=__doc__)
    default = Path(os.environ.get("WAKELOG_DB", "wakelog.db"))
    p.add_argument("--db", type=Path, default=default, help="where spans are kept")
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("collect", help="receive spans from agents on this machine")
    c.add_argument("--port", type=int, default=4318)
    c.add_argument("--forward", metavar="URL", help="also send the cleaned spans here")
    c.add_argument("--keep-content", action="store_true", help="also keep prompts and answers")
    sub.add_parser("subjects", help="list everything the agent has worked on")
    sub.add_parser("check", help="look for trouble. Exits with 1 if there is any")
    t = sub.add_parser("timeline", help="show everything that happened to one subject")
    t.add_argument("subject")
    x = sub.add_parser("export", help="print one subject as JSON, to make an eval case from")
    x.add_argument("subject")
    args = p.parse_args()

    if args.command == "collect":
        server = collect.server(
            Store(args.db), args.port, keep_content=args.keep_content, forward=args.forward
        )
        print(f"Set OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return
    try:
        store = Store(args.db, must_exist=True)
    except FileNotFoundError:
        sys.exit(f"{args.db} does not exist. Run `wakelog collect` first.")
    if args.command == "subjects":
        for s in store.subjects():
            print(f"{s['wake_ups']:>5}  {timeline._plain(s['subject'])}")
    elif args.command == "check":
        found = alerts.check(store.everything(), datetime.now(UTC))
        for a in found:
            print(f"{a.at:%d %b %H:%M}  {a.rule:<14} {timeline._plain(a.subject)}: {a.message}")
        if found:
            sys.exit(1)
        print("Nothing needs a look.")
    elif args.command in ("timeline", "export"):
        traces = store.traces(args.subject)
        if not traces:
            sys.exit(f"Nothing recorded about {args.subject}. Try `wakelog subjects`.")
        if args.command == "timeline":
            print(timeline.render(args.subject, traces))
        else:
            found = alerts.check(store.everything(), datetime.now(UTC))
            print(json.dumps(export(args.subject, traces, found), indent=2))


if __name__ == "__main__":
    main()
