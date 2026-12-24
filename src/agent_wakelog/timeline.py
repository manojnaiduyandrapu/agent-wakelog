"""Prints everything that happened to one subject, across days, and why."""

import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from . import names
from .store import SpanRow

DIED = "never finished: the process died, or is still running"
QUIET_GAP = timedelta(hours=1)


@dataclass
class WakeUp:
    trace_id: str
    at: datetime
    order: int
    trigger: str
    outcome: str
    reason: str
    attempt: int
    steps: list[SpanRow]
    finished: bool
    failed: bool
    last_sign: datetime  # when anything was last heard from it
    waiting_for: str
    verdict: str


def wake_ups(traces: list[list[SpanRow]]) -> list[WakeUp]:
    found = []
    for spans in traces:
        root = next((s for s in spans if names.TRIGGER in s.attributes), None)
        steps = [s for s in spans if s.attributes.get(names.OPERATION) in ("chat", "execute_tool")]
        first = root or spans[0]
        a = root.attributes if root else {}
        outcome = a.get(names.OUTCOME) or ("no outcome recorded" if root else DIED)
        if root and root.error:
            outcome = f"failed: {a.get(names.ERROR_TYPE, 'error')}"
        found.append(
            WakeUp(
                trace_id=first.trace_id,
                at=_when(first),
                order=first.start_ns,
                trigger=a.get(names.TRIGGER, "unknown"),
                outcome=outcome,
                reason=a.get(names.REASON, ""),
                attempt=a.get(names.ATTEMPT, 1),
                steps=steps,
                finished=root is not None,
                failed=bool(root and root.error),
                last_sign=datetime.fromtimestamp(max(s.end_ns for s in spans) / 1e9, UTC),
                waiting_for=a.get(names.WAITING_FOR, ""),
                verdict=a.get(names.VERDICT, ""),
            )
        )
    # A killed wake-up only has its real start time. The retry has the time of the event, which is
    # earlier. Without this, the retry would come before the crash that caused it.
    for w in found:
        if not w.finished:
            w.at = min([w.at, *(o.at for o in found if o.finished and o.order > w.order)])
    return sorted(found, key=lambda w: (w.at, w.order))


def _when(span: SpanRow) -> datetime:
    """The agent's own clock if it gave one, since an event can wait before it is handled."""
    try:
        at = datetime.fromisoformat(span.attributes.get(names.HAPPENED_AT, ""))
        return at if at.tzinfo else at.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return datetime.fromtimestamp(span.start_ns / 1e9, UTC)


def render(subject: str, traces: list[list[SpanRow]]) -> str:
    wakes = wake_ups(traces)
    steps = [s for w in wakes for s in w.steps]
    calls = [s for s in steps if s.attributes[names.OPERATION] == "chat"]
    cost = sum(s.attributes.get(names.COST_USD, 0) for s in calls)
    summary = [_count(len(wakes), "wake-up")]
    if len(wakes) > 1:
        summary[0] += f" over {_length(wakes[-1].at - wakes[0].at)}"
    summary += [_count(len(calls), "model call"), f"${cost:.3f}"]
    lines = [_plain(subject), " · ".join(summary)]
    before = None
    for w in wakes:
        if before is None or w.at.astimezone(UTC).date() != before.astimezone(UTC).date():
            lines += ["", f"{w.at.astimezone(UTC):%a %d %b %Y}"]
        if before and w.at - before >= QUIET_GAP:
            lines.append(f"         ... asleep for {_length(w.at - before)}")
        again = f" (attempt {w.attempt})" if w.attempt > 1 else ""
        lines.append(
            f"  {w.at.astimezone(UTC):%H:%M}  {_plain(w.trigger)}{again} -> {_plain(w.outcome)}"
        )
        if w.reason:
            lines.append(f"         why: {_plain(w.reason)}")
        lines += [f"         {_step(s)}" for s in w.steps]
        before = w.at
    return "\n".join(lines)


def _step(s: SpanRow) -> str:
    a = s.attributes
    seconds = f"{(s.end_ns - s.start_ns) / 1e9:.1f} s"
    if a[names.OPERATION] == "execute_tool":
        parts = [f"tool   {a.get(names.TOOL, '?')}", seconds]
    else:
        parts = [
            f"model  {a.get(names.RESPONSE_MODEL) or a.get(names.REQUEST_MODEL, '?')}",
            seconds,
        ]
        if names.INPUT_TOKENS in a:
            cached = a.get(names.CACHE_READ_TOKENS)
            note = f" ({cached:,} cached)" if cached else ""
            parts.append(f"{a[names.INPUT_TOKENS]:,} tokens in{note}")
            parts.append(f"{a.get(names.OUTPUT_TOKENS, 0):,} out")
        if names.COST_USD in a:
            parts.append(f"${a[names.COST_USD]:.3f}")
    if s.error:
        parts.append(f"FAILED: {a.get(names.ERROR_TYPE, 'error')}")
    return _plain(", ".join(parts))


def _count(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


def _length(d: timedelta) -> str:
    minutes = round(d.total_seconds() / 60)
    if minutes >= 2 * 24 * 60:
        return f"{round(minutes / 60 / 24)} days"
    if minutes >= 120:
        return f"{round(minutes / 60)} hours"
    return _count(minutes, "minute")


def _plain(value: object) -> str:
    """Drops control characters, which could move the cursor or hide lines in the terminal."""
    return "".join(c if unicodedata.category(c)[0] != "C" else " " for c in str(value))
