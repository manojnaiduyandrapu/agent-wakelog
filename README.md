# agent-wakelog

Shows what an always-on agent did, and why, across days and many wake-ups.

> **Status: work in progress.** Recording, the local receiver and the timeline work and are tested. Dashboards, alerts and a test with planted faults come next.

Normal tracing is built for a request that starts and ends. An always-on agent handles one issue or customer over days: it wakes up, does something small, and sleeps again. This project turns those scattered wake-ups into one readable story:

```
refund-1042
4 wake-ups over 4 days · 1 model call · $0.003

Mon 05 Jan 2026
  09:00  customer_email -> asked_customer
         why: The order number does not match the name.
         tool   look_up_order, 0.0 s
         model  pretend-model, 0.0 s, 1,200 tokens in, 90 out, $0.003

Tue 06 Jan 2026
         ... asleep for 29 hours
  14:00  newsletter_reply -> stayed_quiet
         why: Not about the refund.

Fri 09 Jan 2026
         ... asleep for 3 days
  11:00  customer_email -> failed: TimeoutError
         tool   issue_refund, 0.0 s, FAILED: TimeoutError
  11:00  customer_email (attempt 2) -> refunded
         why: The customer sent the right order number.
         tool   issue_refund, 0.0 s
```

## Try it

You need [uv](https://docs.astral.sh/uv/). No accounts, no Docker.

```bash
uv sync
uv run wakelog collect        # leave this running
```

In a second terminal:

```bash
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 uv run python examples/refund_agent.py
uv run wakelog subjects
uv run wakelog timeline refund-1042
```

The example is a pretend agent. [repo-caretaker](https://github.com/manojnaiduyandrapu/repo-caretaker) is a real one that sends the same spans.

## Use it in an agent

```python
import agent_wakelog as wakelog

wakelog.setup("my-agent")

with wakelog.wake_up("ticket-7", "customer_email", agent="my-agent", previous=saved) as w:
    with wakelog.model_call("anthropic", "claude-sonnet-5-6") as call:
        message = client.messages.create(...)
        call.anthropic(message, cost_usd=cost)
    with wakelog.tool("look_up_order"):
        ...
    w.outcome("stayed_quiet", "Nothing to add.")
    save(w.traceparent)  # pass it as `previous` next time
```

These are ordinary OpenTelemetry spans, so they also work with any other OpenTelemetry backend. The `wakelog` command reads any agent that uses the names in [names.py](src/agent_wakelog/names.py), with or without this library.

## Design decisions

- **One wake-up is one trace, linked to the one before.** A single trace that stays open for days only shows up when it ends, if it ever does.
- **A killed agent still leaves a trail.** Its wake-up span is never sent, but every finished step carries the subject, so the timeline shows them with "never finished". Tested with a real `SIGKILL`.
- **Prompts and answers are dropped by default,** in the library and again in the receiver. So are error messages, which often quote the input. Text that looks like a key, password or email address is replaced.
- **Staying quiet is recorded like any other outcome,** with its reason.
- **The names follow the [OpenTelemetry GenAI conventions](https://github.com/open-telemetry/semantic-conventions-genai)** where they have one. They are still in development, so names may change.

## Known limits

- Secrets are found by pattern, so an unusual one can slip through. Don't put secrets in outcome reasons.
- An agent that skips this library and sends spans straight to another backend gets no cleaning.
- The last half second before a crash can be lost.
- The receiver is for one person on one machine. It listens on localhost only and has no login.
- Costs are whatever the agent reports. They are not looked up.

## Development

```bash
uv run pytest
```
