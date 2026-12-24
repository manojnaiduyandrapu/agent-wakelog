"""A pretend agent that looks after one refund request for five days. No accounts, no model.

Start `wakelog collect` first, then run this with OTEL_EXPORTER_OTLP_ENDPOINT set.
"""

from datetime import UTC, datetime

import agent_wakelog as wakelog

SUBJECT = "refund-1042"
wakelog.setup("refund-agent")


def day(number: int, hour: int) -> datetime:
    return datetime(2026, 1, number, hour, tzinfo=UTC)


def wake(trigger: str, when: datetime, previous: str | None):
    return wakelog.wake_up(
        SUBJECT, trigger, agent="refund-agent", happened_at=when, previous=previous
    )


with wake("customer_email", day(5, 9), None) as w:
    with wakelog.tool("look_up_order"):
        pass
    with wakelog.model_call("example", "pretend-model") as call:
        call.usage(input_tokens=1200, output_tokens=90, cost_usd=0.003)
    w.outcome("asked_customer", "The order number does not match the name.")
    last = w.traceparent  # a real agent saves this in its database

with wake("newsletter_reply", day(6, 14), last) as w:
    w.outcome("stayed_quiet", "Not about the refund.")
    last = w.traceparent

try:
    with wake("customer_email", day(9, 11), last) as w:
        last = w.traceparent
        with wakelog.tool("issue_refund"):
            raise TimeoutError("the payment service did not answer")
except TimeoutError:
    pass

with wakelog.wake_up(
    SUBJECT,
    "customer_email",
    agent="refund-agent",
    happened_at=day(9, 11),
    previous=last,
    attempt=2,
) as w:
    with wakelog.tool("issue_refund"):
        pass
    w.outcome("refunded", "The customer sent the right order number.")
