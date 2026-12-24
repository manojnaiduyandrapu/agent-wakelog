"""Keeps spans in one SQLite file."""

import json
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path

from .names import CONVERSATION, SUBJECT, TRIGGER

SCHEMA = """
create table if not exists spans (
    trace_id text not null, span_id text not null, parent_id text, name text not null,
    service text not null, subject text, trigger text, start_ns integer not null,
    end_ns integer not null, error integer not null, attributes text not null,
    links text not null, primary key (trace_id, span_id)
);
create index if not exists spans_subject on spans (subject);
"""


@dataclass(frozen=True)
class SpanRow:
    trace_id: str
    span_id: str
    parent_id: str | None
    name: str
    service: str
    start_ns: int
    end_ns: int
    error: bool
    attributes: dict
    links: list[str]  # trace IDs


class Store:
    def __init__(self, path: Path, *, must_exist: bool = False):
        if must_exist and not path.exists():
            raise FileNotFoundError(path)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._db.execute("pragma journal_mode = wal")
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    def add(self, spans: list[SpanRow]) -> None:
        rows = [
            (
                *(s.trace_id, s.span_id, s.parent_id, s.name, s.service),
                s.attributes.get(SUBJECT) or s.attributes.get(CONVERSATION),
                s.attributes.get(TRIGGER),
                *(s.start_ns, s.end_ns, s.error),
                *(json.dumps(s.attributes), json.dumps(s.links)),
            )
            for s in spans
        ]
        with self._lock, self._db:  # the sender may retry, so the same span can arrive twice
            self._db.executemany(f"insert or ignore into spans values ({'?, ' * 11}?)", rows)

    def subjects(self) -> list[sqlite3.Row]:
        return self._db.execute(
            """select subject, count(distinct trace_id) as wake_ups, max(end_ns) as last_ns
               from spans where subject is not null group by subject order by last_ns desc"""
        ).fetchall()

    def everything(self) -> dict[str, list[list[SpanRow]]]:
        return {s["subject"]: self.traces(s["subject"]) for s in self.subjects()}

    def traces(self, subject: str) -> list[list[SpanRow]]:
        """Every trace about this subject, each with its spans in order."""
        rows = self._db.execute(
            """select * from spans where trace_id in (select trace_id from spans where subject = ?)
               order by start_ns, span_id""",
            (subject,),
        )
        traces: dict[str, list[SpanRow]] = {}
        for r in rows:
            values = {k: r[k] for k in r.keys() if k not in ("subject", "trigger")}
            values |= {
                "error": bool(r["error"]),
                "attributes": json.loads(r["attributes"]),
                "links": json.loads(r["links"]),
            }
            traces.setdefault(r["trace_id"], []).append(SpanRow(**values))
        return list(traces.values())
