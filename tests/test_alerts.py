from datetime import UTC, datetime, timedelta

import pytest

from agent_wakelog import alerts, names
from agent_wakelog.store import SpanRow
from agent_wakelog.timeline import wake_ups

START = datetime(2026, 1, 5, 10, tzinfo=UTC)
count = iter(range(10**6))


def ns(hours):
    return int((START + timedelta(hours=hours)).timestamp() * 1e9)


def wake(hours, *steps, finished=True, error=False, **attributes):
    trace = f"t{next(count)}"
    rows = [
        SpanRow(trace, f"s{i}", "r", "x", "svc", ns(hours), ns(hours), bad, a, [])
        for i, (a, bad) in enumerate(steps)
    ]
    if finished:
        root = {names.TRIGGER: "issue", names.OUTCOME: "done"}
        root |= {f"wakelog.{k}": v for k, v in attributes.items()}
        rows.append(SpanRow(trace, "r", None, "x", "svc", ns(hours), ns(hours), error, root, []))
    return rows


def tool(name="read", input_hash="a", error=False):
    values = {names.OPERATION: "execute_tool", names.TOOL: name, names.INPUT_HASH: input_hash}
    return values, error


def model(cost):
    return {names.OPERATION: "chat", names.COST_USD: cost}, False


def rules(traces, hours=1000):
    found = alerts.check({"a": traces}, START + timedelta(hours=hours))
    return [a.rule for a in found]


@pytest.mark.parametrize(
    ("traces", "expected"),
    [
        ([wake(0, tool(), finished=False)], ["unfinished"]),
        ([wake(0, tool(), finished=False), wake(1)], []),  # a restart finished the job
        ([wake(0, waiting_for="approval")], ["waiting"]),
        ([wake(0, waiting_for="approval"), wake(1, waiting_for="nothing")], []),
        ([wake(0, waiting_for="approval"), wake(1)], ["waiting"]),  # a "+1" changes nothing
        ([wake(0, *[tool()] * 4)], ["tool_loop"]),
        ([wake(0, *[tool()] * 3)], []),
        ([wake(0, *[tool(input_hash=str(i)) for i in range(9)])], []),
        ([wake(i, tool(input_hash=str(i), error=True)) for i in range(5)], ["tool_failing"]),
        ([wake(i, tool(input_hash=str(i), error=i != 2)) for i in range(5)], []),
        ([wake(i, model(0.004)) for i in range(5)] + [wake(9, model(0.04))], ["cost_spike"]),
        ([wake(i, model(0.004)) for i in range(4)] + [wake(9, model(0.04))], []),  # too little past
        ([wake(i, model(0.0001)) for i in range(5)] + [wake(9, model(0.004))], []),  # pennies
        ([wake(i, verdict="rejected") for i in range(9)], ["rejections"]),
        ([wake(i, verdict="rejected") for i in range(4)], []),
        ([wake(i, attempt=i + 1, error=True) for i in range(3)], ["keeps_failing"]),
        ([wake(0, attempt=3, error=True), wake(1)], []),
    ],
)
def test_rules(traces, expected):
    assert rules(traces) == expected


def test_a_retry_counts_even_though_its_event_is_older_than_the_crash():
    """The killed wake-up has no event time, only the time it really started."""
    crash, retry = wake(2, tool(), finished=False), wake(3)
    retry[0].attributes[names.HAPPENED_AT] = START.isoformat()
    assert [w.finished for w in wake_ups([retry, crash])] == [False, True]
    assert rules([retry, crash]) == []


def test_nothing_is_reported_too_early():
    assert rules([wake(0, tool(), finished=False)], hours=0.1) == []
    assert rules([wake(0, waiting_for="approval")], hours=71) == []
    assert rules([wake(0, waiting_for="approval")], hours=72) == ["waiting"]


def test_costs_are_compared_with_the_same_kind_of_wake_up():
    cheap = [wake(i, model(0.004)) for i in range(9)]
    dear = [wake(i, model(0.04), trigger="investigation") for i in range(9)]
    assert rules(cheap + dear) == []
