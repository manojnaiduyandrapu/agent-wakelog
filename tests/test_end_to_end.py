import json
import os
import signal
import subprocess
import sys
from pathlib import Path

from agent_wakelog import timeline


def run_agent(mode, collector):
    return subprocess.run(
        [sys.executable, Path(__file__).with_name("agent.py"), mode],
        env=os.environ | {"OTEL_EXPORTER_OTLP_ENDPOINT": collector},
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_a_story_over_several_days(store, collector):
    done = run_agent("story", collector)
    assert done.returncode == 0, done.stderr
    traces = store.traces("me/lib#5")
    text = timeline.render("me/lib#5", traces)
    # The step times are real, so only the rest is compared.
    lines = [line.split(", 0.0 s")[0] + line.partition(", 0.0 s")[2] for line in text.splitlines()]
    assert lines == [
        "me/lib#5",
        "2 wake-ups over 3 days · 1 model call · $0.012",
        "",
        "Mon 05 Jan 2026",
        "  10:00  issue_opened -> asked_approval",
        "         why: Mail [email], key [secret]",
        "         model  claude-sonnet-5-6, 1,000 tokens in (900 cached), 20 out, $0.012",
        "         tool   run_test",
        "",
        "Thu 08 Jan 2026",
        "         ... asleep for 3 days",
        "  09:30  issue_comment -> failed: ValueError",
        "         tool   read_file, FAILED: ValueError",
    ]
    first, second = traces
    links = {link for span in second for link in span.links}
    assert links == {first[0].trace_id} != {second[0].trace_id}


def test_a_story_can_be_exported_for_an_eval(store, collector, tmp_path):
    run_agent("story", collector)
    command = [sys.executable, "-m", "agent_wakelog.cli", "--db", tmp_path / "wakelog.db"]
    done = subprocess.run([*command, "export", "me/lib#5"], capture_output=True, text=True)
    story = json.loads(done.stdout)
    first, second = story["wake_ups"]
    assert (first["trigger"], first["outcome"]) == ("issue_opened", "asked_approval")
    assert first["cost_usd"] == 0.0123
    assert [s.get("tool") for s in first["steps"]] == [None, "run_test"]
    assert second["steps"][0]["error"] == "ValueError"


def test_a_killed_agent_still_shows_what_it_finished(store, collector):
    assert run_agent("killed", collector).returncode == -signal.SIGKILL
    text = timeline.render("me/lib#6", store.traces("me/lib#6"))
    assert "never finished: the process died, or is still running" in text
    assert "read_file" in text
