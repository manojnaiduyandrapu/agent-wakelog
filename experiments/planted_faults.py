"""Breaks a real agent in known ways and checks which faults the alerts notice.

The agent is repo-caretaker: its own code, Postgres and spans, sent to the real receiver. Only the
model, the sandbox and the people are played by this script, so it costs nothing. The model's
costs are drawn from 271 real Claude calls and investigations.

    uv run --with-editable ../repo-caretaker python experiments/planted_faults.py
    uv run python experiments/planted_faults.py --table

It needs the Postgres from repo-caretaker's docker-compose.yml.
"""

import argparse
import heapq
import json
import logging
import multiprocessing
import os
import random
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from agent_wakelog import alerts, collect
from agent_wakelog.store import Store

HERE = Path(__file__).parent
RESULTS = HERE.parent / "results" / "planted_faults.json"
COSTS = json.loads((HERE / "real_costs.json").read_text())
REPO = "me/lib"
HEALTHY_RUNS, RUNS_PER_FAULT = 20, 5
HISTORY = timedelta(days=14)
# How long after the last event to look again, for the rules that wait.
LATER = [timedelta(minutes=m) for m in (0, 10, 60, 24 * 60, 3 * 24 * 60, 7 * 24 * 60)]


@dataclass(frozen=True)
class Fault:
    what: str
    guess: str  # written down before the first run: "caught", "missed" or "quiet"
    plant: Callable[["Lab"], Iterator[None]]


class Lab:
    """One agent with its own database and receiver. Time is simulated, except for kills."""

    def __init__(self, seed: int, database_url: str, endpoint: str, store: Store):
        from repo_caretaker import investigator
        from repo_caretaker.clock import ReplayClock
        from repo_caretaker.config import Settings
        from repo_caretaker.db import connect, migrate
        from repo_caretaker.github import FakeGitHub

        self.random = random.Random(seed)
        self.endpoint, self.store = endpoint, store
        self.settings = replace(
            Settings(),
            database_url=database_url,
            webhook_secret="s",
            allowed_repos=frozenset({REPO}),
            control_issue=1,
            model="scripted",
            investigation_lease_seconds=5,
        )
        self.conn = connect(database_url)
        migrate(self.conn)
        investigator.setup(self.conn)
        self.clock = ReplayClock(datetime.now(UTC) - HISTORY)
        self.github = FakeGitHub(self.conn)
        self.number = 1
        self.model, self.sandbox = Model(self), Sandbox(self)

    def issue(self, action: str, *, by: str = "ana") -> str:
        self.number += 1
        self._send("issues", "opened", self.number, by, action)
        return f"{REPO}#{self.number}"

    def comment(self, number: int, action: str, by: str = "ana") -> None:
        self._send("issue_comment", "created", number, by, action)

    def _send(self, event: str, kind: str, number: int, by: str, action: str) -> None:
        from repo_caretaker import ingest

        delivery = f"{action}:{uuid.uuid4()}"  # the scripted model reads its answer from here
        payload = {
            "action": kind,
            "repository": {"full_name": REPO, "default_branch": "main"},
            "issue": {"number": number, "title": "Broken", "body": "It fails"},
        }
        payload["issue"]["user"] = {"login": "ana"}
        if event == "issue_comment":
            user = {"login": by, "type": "User"}
            payload["comment"] = {"body": "Text", "user": user, "author_association": "NONE"}
        body = json.dumps(payload).encode()
        ingest.receive(
            self.conn,
            self.settings,
            self.clock.now(),
            delivery=delivery,
            event=event,
            signature=ingest.sign("s", body),
            body=body,
        )

    def work(self) -> None:
        """Lets every part of the agent run until there is nothing left to do."""
        from repo_caretaker import investigator, outbox, worker

        busy = True
        while busy:
            busy = worker.tick(self.conn, self.settings, self.clock, self.model)
            busy |= investigator.run_once(
                self.conn, self.settings, self.clock, self.model, lambda _: self.sandbox
            )
            busy |= outbox.send_once(self.conn, self.settings, self.clock, self.github)
            for table in ("inbox", "investigations"):  # don't sit out the pause before a retry
                again = self.conn.execute(
                    f"update {table} set retry_at = now() where status = 'pending' "
                    "and retry_at > now() returning id"
                ).fetchall()
                busy |= bool(again)

    def decide(self, *, approve: bool) -> None:
        """Answers the draft about the newest issue."""
        from repo_caretaker import approvals

        [draft] = [d for d in approvals.pending(self.conn) if d["issue_number"] == self.number]
        approvals.decide(self.conn, draft["id"], approve=approve, now=self.clock.now())

    def pass_time(self, **length: float) -> None:
        self.clock.advance_to(self.clock.now() + timedelta(**length))


class Model:
    """Plays Claude for both jobs. The faults change its habits."""

    def __init__(self, lab: Lab):
        self.lab = lab
        self.price = 1.0
        self.flaky = 0.03
        self.script: Callable[[int], dict] | None = None
        self.plans: dict[str, list[dict]] = {}

    def triage(self, event_key, prompt):
        from repo_caretaker.triage import Answer, Decision

        cost = self._cost("triage")
        if self.lab.random.random() < self.flaky:
            return Answer(None, cost, "model stopped early: max_tokens")
        action = event_key.split(":")[1]
        reply = "Which version?" if action in ("ask_reporter", "reply") else None
        fields = {"type": "bug", "priority": "normal", "duplicate_of": None, "reason": "Scripted."}
        return Answer(Decision(**fields, action=action, reply=reply), cost)

    def next_turn(self, event_key, messages):
        from repo_caretaker.investigator import Turn

        step = sum(m["role"] == "assistant" for m in messages)
        if self.script:
            [(name, args)] = self.script(step).items()
        else:
            plan = self.plans.setdefault(event_key, self._plan())
            [(name, args)] = plan[min(step, len(plan) - 1)].items()
        call = {"type": "tool_use", "id": f"call_{step}", "name": name, "input": args}
        return Turn([call], self._cost("investigation_step"))

    def _cost(self, kind: str) -> Decimal:
        return Decimal(str(self.lab.random.choice(COSTS[kind]) * self.price))

    def _plan(self) -> list[dict]:
        """An ordinary investigation: read some files, sometimes twice, and try a few tests."""
        r = self.lab.random
        files = r.choices(["lib.py", "cache.py", "README.md", "gone.py"], [5, 4, 3, 1], k=3)
        steps = [{"read_file": {"path": f}} for f in files[: r.randint(1, 3)]]
        steps += [{"run_test": {"code": f"# try {i}\n"}} for i in range(r.randint(1, 3))]
        return [*steps, finish("not_reproduced")]


class Sandbox:
    commit = "abc1234567890"

    def __init__(self, lab: Lab):
        self.lab = lab
        self.broken = False
        self.empty_files = False

    def list_files(self):
        return ["lib.py", "cache.py", "README.md"]

    def read_file(self, path):
        if self.empty_files:
            return ""
        return "x = 1" if path in self.list_files() else None

    def run_test(self, code):
        from repo_caretaker.sandbox import SandboxError, TestRun

        if self.broken:
            raise SandboxError("docker is not running")
        return TestRun(self.lab.random.choices(["passed", "error"], [6, 1])[0], "output")


def finish(outcome: str) -> dict:
    return {"finish": {"outcome": outcome, "summary": "Which version do you use?"}}


def healthy_fortnight(lab: Lab, every_day: Callable[[], None] = lambda: None) -> None:
    """About 30 issues, with comments, answers within hours or days, and a few failed calls."""
    r = lab.random
    start = lab.clock.now()
    plan: list[tuple[datetime, int, str, int]] = []
    for i in range(30):
        heapq.heappush(plan, (start + r.random() * HISTORY, i, "issue", 0))
    order = len(plan)
    answered: set[int] = set()
    days = 1
    while plan:
        at, _, what, target = heapq.heappop(plan)
        if at > start + HISTORY:
            break
        while start + timedelta(days=days) < at:
            lab.clock.advance_to(start + timedelta(days=days))
            every_day()
            days += 1
        lab.clock.advance_to(at)
        action = r.choices(["stay_quiet", "ask_reporter", "reply", "investigate"], [3, 3, 2, 2])[0]
        if what == "issue":
            lab.issue(action)
            for _ in range(r.choice([0, 0, 1, 2])):
                order += 1
                later = at + timedelta(hours=r.expovariate(1 / 30))
                heapq.heappush(plan, (later, order, "comment", lab.number))
        elif what == "comment":
            lab.comment(target, r.choice(["stay_quiet", action]), by=r.choice(["ana", "bo"]))
        else:
            _answer(lab, target, approve=r.random() > 0.2)  # one draft in five is turned down
        lab.work()
        for draft in _waiting(lab):
            if draft not in answered:
                answered.add(draft)
                order += 1
                later = at + timedelta(hours=r.expovariate(1 / 12))
                heapq.heappush(plan, (later, order, "answer", draft))
    lab.clock.advance_to(start + HISTORY)


def _waiting(lab: Lab) -> list[int]:
    from repo_caretaker import approvals

    return [d["id"] for d in approvals.pending(lab.conn)]


def _answer(lab: Lab, draft: int, *, approve: bool) -> None:
    from repo_caretaker import approvals

    if draft in _waiting(lab):  # newer activity may have replaced it
        approvals.decide(lab.conn, draft, approve=approve, now=lab.clock.now())


# Each fault runs after a healthy fortnight. A yield is a moment when someone could look.


def looping_model(lab: Lab) -> Iterator[None]:
    lab.model.script = lambda step: {"read_file": {"path": "lib.py"}}
    yield _one(lab, "investigate")


def disguised_loop(lab: Lab) -> Iterator[None]:
    lab.model.script = lambda step: {"read_file": {"path": "./" * step + "lib.py"}}
    lab.sandbox.list_files = lambda: ["./" * i + "lib.py" for i in range(20)]
    yield _one(lab, "investigate")


def broken_sandbox(lab: Lab) -> Iterator[None]:
    lab.sandbox.broken = True
    yield _one(lab, "investigate")


def empty_files(lab: Lab) -> Iterator[None]:
    lab.sandbox.empty_files = True
    for _ in range(5):
        _one(lab, "investigate")
        lab.decide(approve=True)
        yield lab.work()


def unanswered_draft(lab: Lab) -> Iterator[None]:
    yield _one(lab, "ask_reporter")


def cost_jump(lab: Lab) -> Iterator[None]:
    lab.model.price = 10
    yield _one(lab, "stay_quiet")


def cost_creep(lab: Lab) -> Iterator[None]:
    lab.model.price = 3
    for _ in range(10):
        lab.pass_time(hours=6)
        yield _one(lab, "stay_quiet")


def bad_prompt(lab: Lab) -> Iterator[None]:
    for _ in range(10):
        lab.pass_time(hours=6)
        _one(lab, "ask_reporter")
        lab.decide(approve=lab.random.random() > 0.8)
        yield lab.work()


def always_quiet(lab: Lab) -> Iterator[None]:
    for _ in range(10):  # every one of these needed an answer
        lab.pass_time(hours=6)
        yield _one(lab, "stay_quiet")


def killed_investigation(lab: Lab) -> Iterator[None]:
    subject = _queue_investigation(lab)
    with _victim(lab, "investigator"):
        _until(lambda: len(_steps(lab, subject)) >= 3)
    lab.clock.advance_to(datetime.now(UTC))
    yield


def killed_and_restarted(lab: Lab) -> Iterator[None]:
    yield from killed_investigation(lab)
    time.sleep(lab.settings.investigation_lease_seconds + 0.5)
    lab.work()
    lab.decide(approve=True)
    yield lab.work()


def killed_first_call(lab: Lab) -> Iterator[None]:
    lab.issue("stay_quiet")
    taken = "select 1 from inbox where status = 'pending' and lease_until is not null"
    with _victim(lab, "worker"):
        _until(lambda: lab.conn.execute(taken).fetchone())
        time.sleep(1)
    lab.clock.advance_to(datetime.now(UTC))
    yield


def nobody_home(lab: Lab) -> Iterator[None]:
    for _ in range(5):
        lab.pass_time(hours=6)
        lab.issue("ask_reporter")
        yield


def _one(lab: Lab, action: str) -> None:
    lab.issue(action)
    lab.work()


def _queue_investigation(lab: Lab) -> str:
    from repo_caretaker import worker

    subject = lab.issue("investigate")
    while worker.tick(lab.conn, lab.settings, lab.clock, lab.model):
        lab.conn.execute("update inbox set retry_at = now() where status = 'pending'")
    return subject


def _steps(lab: Lab, subject: str) -> list:
    traces = lab.store.traces(subject)
    return [s for t in traces for s in t if "gen_ai.tool.name" in s.attributes]


def _until(true: Callable[[], object]) -> None:
    deadline = time.monotonic() + 30
    while not true():
        if time.monotonic() > deadline:
            raise TimeoutError("the process never got to the point where it should be killed")
        time.sleep(0.05)


class _victim:
    """Runs one part of the agent in its own process, and kills it when the block ends."""

    def __init__(self, lab: Lab, role: str):
        self.command = [sys.executable, __file__, "--victim", role, lab.settings.database_url]
        self.env = os.environ | {"OTEL_EXPORTER_OTLP_ENDPOINT": lab.endpoint}

    def __enter__(self) -> None:
        self.process = subprocess.Popen(self.command, env=self.env)

    def __exit__(self, *_) -> None:
        self.process.send_signal(signal.SIGKILL)
        if self.process.wait() != -signal.SIGKILL:
            raise RuntimeError("the process ended before it could be killed")


FAULTS = {
    "loop": Fault("The model asks for the same file over and over", "caught", looping_model),
    "sandbox": Fault("The sandbox is down, so every test run fails", "caught", broken_sandbox),
    "unanswered": Fault("A draft waits and nobody answers", "caught", unanswered_draft),
    "cost_jump": Fault("One wake-up costs 10 times as much", "caught", cost_jump),
    "bad_prompt": Fault("Bad drafts: people reject 4 out of 5", "caught", bad_prompt),
    "killed": Fault("Killed in the middle of an investigation", "caught", killed_investigation),
    "restarted": Fault(
        "Killed in the middle, then restarted and finished", "quiet", killed_and_restarted
    ),
    "disguised_loop": Fault(
        "The same loop, but each request is worded differently", "missed", disguised_loop
    ),
    "cost_creep": Fault("Every wake-up costs 3 times as much", "missed", cost_creep),
    "empty_files": Fault("File reads silently come back empty", "missed", empty_files),
    "always_quiet": Fault("It stays quiet when it should answer", "missed", always_quiet),
    "first_call": Fault("Killed during its first model call", "missed", killed_first_call),
    "nobody_home": Fault("Nothing is running, and events pile up", "missed", nobody_home),
}


def run(job: tuple[str | None, int]) -> dict:
    """One lab in its own process: a healthy fortnight, then maybe a fault."""
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    from repo_caretaker import telemetry
    from repo_caretaker.config import Settings
    from repo_caretaker.db import connect

    logging.disable(logging.CRITICAL)
    name, seed = job
    admin_url = os.environ.get("TEST_DATABASE_URL", Settings().database_url)
    database = f"faults_{uuid.uuid4().hex[:12]}"
    with tempfile.TemporaryDirectory() as folder, connect(admin_url) as admin:
        store = Store(Path(folder) / "wakelog.db")
        server = collect.server(store, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        endpoint = f"http://127.0.0.1:{server.server_port}"
        os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = endpoint
        telemetry.setup("lab")
        admin.execute(sql.SQL("create database {}").format(sql.Identifier(database)))
        try:
            lab = Lab(seed, make_conninfo(admin_url, dbname=database), endpoint, store)
            if name:
                healthy_fortnight(lab)
                result = _break(lab, FAULTS[name])
            else:
                result = _false_alarms(lab)
            lab.conn.close()
        finally:
            admin.execute(sql.SQL("drop database {} with (force)").format(sql.Identifier(database)))
            server.shutdown()
    return {"fault": name, "seed": seed} | result


def _look(lab: Lab, later: timedelta = timedelta()) -> list[alerts.Alert]:
    from opentelemetry import trace

    if not trace.get_tracer_provider().force_flush():
        raise RuntimeError("the spans were not sent")
    return alerts.check(lab.store.everything(), lab.clock.now() + later)


def _false_alarms(lab: Lab) -> dict:
    """Looks once a day, because some alerts go away again."""
    seen: dict[alerts.Alert, None] = {}

    def look() -> None:
        for a in _look(lab):
            same = (a.rule, a.subject, a.at)
            if same not in {(b.rule, b.subject, b.at) for b in seen}:
                seen[a] = None

    healthy_fortnight(lab, look)
    look()
    return {
        "wake_ups": sum(s["wake_ups"] for s in lab.store.subjects()),
        "alerts": [{"rule": a.rule, "message": a.message} for a in seen],
    }


def _break(lab: Lab, fault: Fault) -> dict:
    """Only alerts about issues from after the fault began count."""
    healthy = lab.number
    lab.model.flaky = 0  # so that nothing but the planted fault can cause an alert

    def found(later: timedelta = timedelta()) -> list[str]:
        about = (a for a in _look(lab, later) if int(a.subject.split("#")[1]) > healthy)
        return sorted({a.rule for a in about})

    events = 0
    rules: list[str] = []
    for _ in fault.plant(lab):
        events += 1
        rules = rules or found()
        if rules:
            return {"rules": rules, "events": events, "minutes": 0}
    for later in LATER:
        if rules := found(later):
            minutes = int(later.total_seconds() // 60)
            return {"rules": rules, "events": events, "minutes": minutes}
    return {"rules": [], "events": events, "minutes": None}


def victim(role: str, database_url: str) -> None:
    """A part of the agent with a model that takes its time, like a real one."""
    from repo_caretaker import investigator, telemetry, worker

    telemetry.setup(role)
    lab = Lab(0, database_url, "", None)
    lab.model.flaky = 0
    lab.model.script = lambda step: {"run_test": {"code": f"# {step}"}}
    quick_turn = lab.model.next_turn

    def slow_turn(event_key, messages):
        time.sleep(0.5)
        return quick_turn(event_key, messages)

    lab.model.next_turn = slow_turn
    if role == "investigator":
        investigator.run_once(lab.conn, lab.settings, lab.clock, lab.model, lambda _: lab.sandbox)
    else:
        lab.model.triage = lambda *_: time.sleep(60)
        worker.run_once(lab.conn, lab.settings, lab.model)


def table(rows: list[dict]) -> str:
    healthy = [r for r in rows if r["fault"] is None]
    wakes, false = sum(r["wake_ups"] for r in healthy), Counter()
    for r in healthy:
        false.update(a["rule"] for a in r["alerts"])
    listed = ", ".join(f"{n} `{rule}`" for rule, n in sorted(false.items()))
    lines = ["| Fault | My guess | Caught | By | When |", "|---|---|---|---|---|"]
    for name, fault in FAULTS.items():
        mine = [r for r in rows if r["fault"] == name]
        hits = [r for r in mine if r["rules"]]
        rules = ", ".join(sorted({f"`{rule}`" for r in hits for rule in r["rules"]}))
        lines.append(
            f"| {fault.what} | {fault.guess} | {len(hits)} of {len(mine)} "
            f"| {rules or '-'} | {_when(hits)} |"
        )
    total = sum(false.values())
    return "\n".join(
        [
            *lines,
            "",
            f"False alarms: {total} in {len(healthy)} healthy fortnights "
            f"({wakes:,} wake-ups){': ' + listed if listed else ''}.",
        ]
    )


def _when(hits: list[dict]) -> str:
    if not hits:
        return "-"
    slowest = max(r["minutes"] for r in hits)
    if slowest:
        days = slowest // 1440
        return f"after {days} days" if days else f"after {slowest} minutes"
    issues = sorted({r["events"] for r in hits})
    if issues == [1]:
        return "at once"
    return "after " + " to ".join(str(n) for n in sorted({issues[0], issues[-1]})) + " issues"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--table", action="store_true", help="print the table from the saved results")
    p.add_argument("--healthy-only", action="store_true", help="try the setup, save nothing")
    p.add_argument("--victim", nargs=2, help=argparse.SUPPRESS)
    args = p.parse_args()
    if args.victim:
        return victim(*args.victim)
    if not args.table:
        jobs: list[tuple[str | None, int]] = [(None, s) for s in range(HEALTHY_RUNS)]
        if not args.healthy_only:
            jobs += [(f, 100 + s) for f in FAULTS for s in range(RUNS_PER_FAULT)]
        # Tracing is set up once per process, so each lab gets a new one.
        spawn = multiprocessing.get_context("spawn")
        with ProcessPoolExecutor(12, mp_context=spawn, max_tasks_per_child=1) as pool:
            rows = list(pool.map(run, jobs))
        if args.healthy_only:
            print(json.dumps(rows, indent=1))
            return
        RESULTS.write_text("[\n" + ",\n".join(json.dumps(r) for r in rows) + "\n]\n")
    print(table(json.loads(RESULTS.read_text())))


if __name__ == "__main__":
    main()
