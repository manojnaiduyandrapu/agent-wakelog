"""A small agent in its own process, sending spans the normal way. Tests can kill it."""

import os
import signal
import sys
import time
from datetime import UTC, datetime
from types import SimpleNamespace as Obj

import agent_wakelog as wakelog

provider = wakelog.setup("test-agent")
mode = sys.argv[1]
monday, thursday = datetime(2026, 1, 5, 10, tzinfo=UTC), datetime(2026, 1, 8, 9, 30, tzinfo=UTC)

if mode == "story":
    with wakelog.wake_up("me/lib#5", "issue_opened", agent="demo", happened_at=monday) as w:
        with wakelog.model_call("anthropic", "claude-sonnet-5-6") as call:
            usage = Obj(
                input_tokens=100,
                output_tokens=20,
                cache_read_input_tokens=900,
                cache_creation_input_tokens=None,
            )
            message = Obj(usage=usage, model="claude-sonnet-5-6", stop_reason="tool_use")
            call.anthropic(message, cost_usd=0.0123)
        with wakelog.tool("run_test"):
            pass
        w.outcome("asked_approval", "Mail ana@example.com, key sk-" + "ant-api03-abcdefghijkl")
        previous = w.traceparent
    try:
        with wakelog.wake_up(
            "me/lib#5", "issue_comment", agent="demo", happened_at=thursday, previous=previous
        ):
            with wakelog.tool("read_file"):
                raise ValueError("the secret prompt text")
    except ValueError:
        pass
elif mode == "killed":
    with wakelog.wake_up("me/lib#6", "issue_opened", agent="demo"):
        with wakelog.tool("read_file"):
            pass
        time.sleep(1.5)
        os.kill(os.getpid(), signal.SIGKILL)
