"""Rules that say when an agent needs a look. They only use what is in the recorded spans.

Each rule compares the agent with fixed limits or with its own past. None of them can tell
whether an answer was right, and none can notice an agent that sends nothing at all.
"""

from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median

from . import names
from .store import SpanRow
from .timeline import WakeUp, wake_ups


@dataclass(frozen=True)
class Limits:
    unfinished_after: timedelta = timedelta(minutes=10)
    waiting_after: timedelta = timedelta(days=3)
    same_call: int = 4  # the same tool with the same input, in one wake-up
    failed_calls: int = 3  # the same tool, in a row
    failed_attempts: int = 3
    cost_factor: float = 5  # times the usual cost of a wake-up with this trigger
    cost_history: int = 5  # wake-ups needed before "usual" means anything
    cost_floor_usd: float = 0.01
    verdicts: int = 10  # how many recent decisions by a person to look at
    min_verdicts: int = 5
    rejected_share: float = 0.5


@dataclass(frozen=True)
class Alert:
    rule: str
    subject: str
    at: datetime
    message: str


def check(
    by_subject: dict[str, list[list[SpanRow]]], now: datetime, limits: Limits | None = None
) -> list[Alert]:
    limits = limits or Limits()
    stories = {subject: wake_ups(traces) for subject, traces in by_subject.items()}
    everything = sorted(
        ((subject, w) for subject, wakes in stories.items() for w in wakes),
        key=lambda pair: (pair[1].at, pair[1].order),
    )
    alerts = [
        *_unfinished(stories, now, limits),
        *_waiting(stories, now, limits),
        *_keeps_failing(stories, limits),
        *_loops(everything, limits),
        *_failing_tools(everything, limits),
        *_cost_spikes(everything, limits),
        *_rejections(everything, limits),
    ]
    return sorted(alerts, key=lambda a: a.at)


def _unfinished(stories, now: datetime, limits: Limits) -> Iterator[Alert]:
    for subject, wakes in stories.items():
        for i, w in enumerate(wakes):
            # If it finished later, a restart already took care of it.
            recovered = any(later.finished for later in wakes[i + 1 :])
            if not w.finished and not recovered and now - w.last_sign >= limits.unfinished_after:
                message = "A wake-up started and never finished. The process may have died."
                yield Alert("unfinished", subject, w.last_sign, message)


def _waiting(stories, now: datetime, limits: Limits) -> Iterator[Alert]:
    for subject, wakes in stories.items():
        since = None
        for w in wakes:
            if w.waiting_for == "nothing":
                since = None
            elif w.waiting_for and since is None:
                since = w
        if since and now - since.at >= limits.waiting_after:
            days = (now - since.at).days
            message = f"Waiting for {since.waiting_for} for {days} days."
            yield Alert("waiting", subject, since.at, message)


def _keeps_failing(stories, limits: Limits) -> Iterator[Alert]:
    for subject, wakes in stories.items():
        if wakes and wakes[-1].failed and wakes[-1].attempt >= limits.failed_attempts:
            message = f"{wakes[-1].trigger} failed {wakes[-1].attempt} times."
            yield Alert("keeps_failing", subject, wakes[-1].at, message)


def _tool_calls(w: WakeUp) -> list[SpanRow]:
    return [s for s in w.steps if s.attributes[names.OPERATION] == "execute_tool"]


def _loops(everything: list[tuple[str, WakeUp]], limits: Limits) -> Iterator[Alert]:
    for subject, w in everything:
        calls = Counter(
            (s.attributes.get(names.TOOL), s.attributes[names.INPUT_HASH])
            for s in _tool_calls(w)
            if names.INPUT_HASH in s.attributes
        )
        for (tool, _), n in calls.items():
            if n >= limits.same_call:
                message = f"Called {tool} {n} times with the same input."
                yield Alert("tool_loop", subject, w.at, message)


def _failing_tools(everything, limits: Limits) -> Iterator[Alert]:
    in_a_row: dict[str, int] = defaultdict(int)
    for subject, w in everything:
        for s in _tool_calls(w):
            tool = s.attributes.get(names.TOOL, "?")
            in_a_row[tool] = in_a_row[tool] + 1 if s.error else 0
            if in_a_row[tool] == limits.failed_calls:  # once per streak
                message = f"{tool} failed {limits.failed_calls} times in a row."
                yield Alert("tool_failing", subject, w.at, message)


def _cost_spikes(everything, limits: Limits) -> Iterator[Alert]:
    past: dict[str, list[float]] = defaultdict(list)
    for subject, w in everything:
        cost = sum(s.attributes.get(names.COST_USD, 0) for s in w.steps)
        if not cost:
            continue
        history = past[w.trigger][-50:]
        if len(history) >= limits.cost_history and cost > limits.cost_floor_usd:
            usual = median(history)
            if cost > limits.cost_factor * usual:
                message = f"{w.trigger} cost ${cost:.3f}. It is usually ${usual:.3f}."
                yield Alert("cost_spike", subject, w.at, message)
        past[w.trigger].append(cost)


def _rejections(everything, limits: Limits) -> Iterator[Alert]:
    verdicts: list[bool] = []
    alerting = False
    for subject, w in everything:
        if w.verdict not in ("approved", "rejected"):
            continue
        verdicts.append(w.verdict == "rejected")
        recent = verdicts[-limits.verdicts :]
        share = sum(recent) / len(recent)
        too_many = len(recent) >= limits.min_verdicts and share >= limits.rejected_share
        if too_many and not alerting:  # once per bad stretch
            message = f"People rejected {sum(recent)} of the last {len(recent)} drafts."
            yield Alert("rejections", subject, w.at, message)
        alerting = too_many
