"""Turns one subject's wake-ups into plain data, so a bad run can become an eval case.

It only holds what the spans hold: what woke the agent, the steps it took and what came of it.
The text the agent was given is not in the spans, so whoever writes the case has to look it up.
"""

from . import names
from .alerts import Alert
from .store import SpanRow
from .timeline import WakeUp, wake_ups


def export(subject: str, traces: list[list[SpanRow]], alerts: list[Alert]) -> dict:
    return {
        "subject": subject,
        "alerts": [{"rule": a.rule, "message": a.message} for a in alerts if a.subject == subject],
        "wake_ups": [_wake_up(w) for w in wake_ups(traces)],
    }


def _wake_up(w: WakeUp) -> dict:
    return {
        "trace_id": w.trace_id,
        "at": w.at.isoformat(),
        "trigger": w.trigger,
        "attempt": w.attempt,
        "outcome": w.outcome,
        "reason": w.reason,
        "cost_usd": round(sum(s.attributes.get(names.COST_USD, 0) for s in w.steps), 6),
        "steps": [_step(s) for s in w.steps],
    }


def _step(s: SpanRow) -> dict:
    a = s.attributes
    seconds = round((s.end_ns - s.start_ns) / 1e9, 1)
    if a[names.OPERATION] == "chat":
        step = {"model": a.get(names.RESPONSE_MODEL) or a.get(names.REQUEST_MODEL)}
    else:
        step = {"tool": a.get(names.TOOL), "input_hash": a.get(names.INPUT_HASH)}
    if s.error:
        step["error"] = a.get(names.ERROR_TYPE, "error")
    return step | {"seconds": seconds}
