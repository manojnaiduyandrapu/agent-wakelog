"""Command line: receive spans, list subjects, print a timeline."""

import argparse
import os
import sys
from pathlib import Path

from . import collect, timeline
from .store import Store


def main() -> None:
    p = argparse.ArgumentParser(prog="wakelog", description=__doc__)
    default = Path(os.environ.get("WAKELOG_DB", "wakelog.db"))
    p.add_argument("--db", type=Path, default=default, help="where spans are kept")
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("collect", help="receive spans from agents on this machine")
    c.add_argument("--port", type=int, default=4318)
    c.add_argument("--keep-content", action="store_true", help="also keep prompts and answers")
    sub.add_parser("subjects", help="list everything the agent has worked on")
    t = sub.add_parser("timeline", help="show everything that happened to one subject")
    t.add_argument("subject")
    args = p.parse_args()

    if args.command == "collect":
        server = collect.server(Store(args.db), args.port, keep_content=args.keep_content)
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
    elif args.command == "timeline":
        traces = store.traces(args.subject)
        if not traces:
            sys.exit(f"Nothing recorded about {args.subject}. Try `wakelog subjects`.")
        print(timeline.render(args.subject, traces))


if __name__ == "__main__":
    main()
