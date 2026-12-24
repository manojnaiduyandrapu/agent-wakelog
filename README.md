# agent-wakelog

Shows what an always-on agent did, and why, across days and many wake-ups.

> **Status: work in progress.** Recording, the timeline, alerts and the dashboard work. To see what the alerts are worth, I [broke a real agent in 12 ways](#does-it-notice-when-something-breaks): they caught 5 of them every time and a sixth in 4 runs of 5. The other 6, all quieter, went by almost unnoticed.

![The dashboard with a simulated agent](docs/dashboard.png)

*A simulated agent on the [Grafana dashboard](#dashboard), which runs on your machine.*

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

`uv run wakelog export refund-1042` prints one story as JSON, to turn a bad run into an eval case.

`uv run wakelog check` looks for trouble and exits with 1 if it finds any, so a scheduled job can use it.

The example is a pretend agent. [repo-caretaker](https://github.com/manojnaiduyandrapu/repo-caretaker) is a real one that sends the same spans.

## Does it notice when something breaks?

I planted faults in [repo-caretaker](https://github.com/manojnaiduyandrapu/repo-caretaker), after two simulated weeks of normal work, five times each. It is the real agent code with a real database and real `SIGKILL`s. Only the model, the sandbox and the people are scripted. Rules, limits and guesses were committed before the first run.

<!-- faults -->
| Fault | My guess | Caught | By | When |
|---|---|---|---|---|
| The model asks for the same file over and over | caught | 5 of 5 | `tool_loop` | at once |
| The sandbox is down, so every test run fails | caught | 5 of 5 | `tool_failing` | at once |
| A draft waits and nobody answers | caught | 5 of 5 | `waiting` | after 3 days |
| One wake-up costs 10 times as much | caught | 5 of 5 | `cost_spike` | at once |
| Bad drafts: people reject 4 out of 5 | caught | 4 of 5 | `rejections` | after 2 to 7 issues |
| Killed in the middle of an investigation | caught | 5 of 5 | `unfinished` | after 10 minutes |
| Killed in the middle, then restarted and finished | quiet | 0 of 5 | - | - |
| The same loop, but each request is worded differently | missed | 0 of 5 | - | - |
| Every wake-up costs 3 times as much | missed | 1 of 5 | `cost_spike` | after 4 issues |
| File reads silently come back empty | missed | 0 of 5 | - | - |
| It stays quiet when it should answer | missed | 0 of 5 | - | - |
| Killed during its first model call | missed | 0 of 5 | - | - |
| Nothing is running, and events pile up | missed | 0 of 5 | - | - |

False alarms: 11 in 20 healthy fortnights (2,471 wake-ups): 3 `cost_spike`, 8 `rejections`.
<!-- /faults -->

What this shows:

- **Loud faults are easy.** Loops, broken tools, cost jumps and crashes in the middle of work leave a clear mark in the spans.
- **Wrong but tidy work is invisible.** An agent that reads empty files or stays quiet when it should speak looks healthy. That takes evals, which is what [caretaker-evals](https://github.com/manojnaiduyandrapu/caretaker-evals) is for.
- **An agent that sends nothing raises no alert.** Something outside it has to check that it is alive.
- **The rejected drafts rule is noisy.** It caused most of the false alarms, with people turning down one draft in five. In the one run where it missed the bad drafts, a false alarm was already on and hid them.
- **The first run found a bug here.** A worker that was killed and then finished after a restart still raised an alert, in 5 of 5 runs. That is fixed, and the table is from the run after the fix. That run also corrected two mistakes in the experiment: a clock that lagged behind the kills, and answers given to the wrong draft. The [first results](https://github.com/manojnaiduyandrapu/agent-wakelog/commit/3835359) are in the history.

These are simulated weeks, so the false alarm rate depends on my assumptions about what normal looks like. The model costs are drawn from real Claude calls. To run it yourself (about a minute, no API key):

```bash
# in a repo-caretaker checkout next to this one
docker compose up -d --wait postgres
# here
uv run --with-editable ../repo-caretaker python experiments/planted_faults.py
```

### The rules

| Rule | Alerts when |
|---|---|
| `unfinished` | a wake-up started, went silent for 10 minutes, and nothing finished after it |
| `waiting` | a person has been waited for for 3 days |
| `tool_loop` | the same tool got the same input 4 times in one wake-up |
| `tool_failing` | one tool failed 3 times in a row |
| `keeps_failing` | the newest wake-up failed and was at least the third attempt |
| `cost_spike` | a wake-up cost over 5 times the usual for its trigger, and over $0.01 |
| `rejections` | people rejected half or more of the last 10 drafts |

## Dashboard

```bash
docker compose up -d                                       # Grafana and Tempo, about 900 MB
uv run wakelog collect --forward http://localhost:4328     # cleans the spans, then passes them on
```

Open http://localhost:3300. The picture at the top shows the simulated agent from the fault test. The dashboard goes back a week at most, and only shows spans that arrive while they are fresh.

## Use it in an agent

```python
import agent_wakelog as wakelog

wakelog.setup("my-agent")

with wakelog.wake_up("ticket-7", "customer_email", agent="my-agent", previous=saved) as w:
    with wakelog.model_call("anthropic", "claude-sonnet-5-6") as call:
        message = client.messages.create(...)
        call.anthropic(message, cost_usd=cost)
    with wakelog.tool("look_up_order", {"id": 1042}) as t:  # only a hash of the input is sent
        ...
        t.failed("not_found")  # if the tool reports a problem instead of raising one
    w.outcome("stayed_quiet", "Nothing to add.", waiting_for="nothing")
    save(w.traceparent)  # pass it as `previous` next time
```

These are ordinary OpenTelemetry spans, so they also work with any other OpenTelemetry backend. The `wakelog` command reads any agent that uses the names in [names.py](src/agent_wakelog/names.py), with or without this library.

## Design decisions

- **One wake-up is one trace, linked to the one before.** A single trace that stays open for days only shows up when it ends, if it ever does.
- **A killed agent still leaves a trail.** Its wake-up span is never sent, but every finished step carries the subject, so the timeline shows them with "never finished". Tested with a real `SIGKILL`.
- **Prompts and answers are dropped by default,** in the library and again in the receiver. So are error messages, which often quote the input. Text that looks like a key, password or email address is replaced.
- **Alerts are read from stored spans,** not raised by the agent. A dead agent can't report itself.
- **Staying quiet is recorded like any other outcome,** with its reason.
- **The names follow the [OpenTelemetry GenAI conventions](https://github.com/open-telemetry/semantic-conventions-genai)** where they have one. They are still in development, so names may change.

## Known limits

- Secrets are found by pattern, so an unusual one can slip through. Don't put secrets in outcome reasons.
- An agent that skips this library and sends spans straight to another backend gets no cleaning.
- The last half second before a crash can be lost.
- The receiver is for one person on one machine. It listens on localhost only and has no login.
- The hash of a tool's input shows when two calls were the same. If the possible inputs are few, someone could guess them from it.
- Nothing runs `wakelog check` for you or sends the alerts anywhere.
- If Grafana is down, spans meant for it are dropped. The local store still has them.
- Costs are whatever the agent reports. They are not looked up.

## Development

```bash
uv run pytest
```
