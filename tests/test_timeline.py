import subprocess
import sys

from agent_wakelog import names, timeline
from agent_wakelog.store import SpanRow

BASE = 1_767_607_200 * 10**9  # Mon 5 Jan 2026, 10:00 UTC


def wake(minutes, **attributes):
    start = BASE + minutes * 60 * 10**9
    values = {names.TRIGGER: "issue_comment", names.OUTCOME: "stayed_quiet"} | attributes
    return [SpanRow(f"{minutes}", "s", None, "x", "svc", start, start, False, values, [])]


def test_order_follows_when_things_happened():
    early = {names.HAPPENED_AT: "2026-01-04T08:00:00+00:00", names.OUTCOME: "first"}
    text = timeline.render("a", [wake(0), wake(5, **early)])
    assert text.index("first") < text.index("stayed_quiet")


def test_short_gaps_are_not_called_sleep():
    assert "asleep" not in timeline.render("a", [wake(0), wake(20)])
    assert "asleep for 90 minutes" in timeline.render("a", [wake(0), wake(90)])


def test_hostile_text_cannot_control_the_terminal():
    hostile = "ok\x1b[2J\x1b]0;x\x07\u202egnp\nforged line"
    text = timeline.render("a", [wake(0, **{names.REASON: hostile})])
    assert not set(text) & set("\x1b\x07\u202e")
    assert not any(line.startswith("forged") for line in text.splitlines())


def test_bad_time_falls_back_to_the_span():
    assert "10:00" in timeline.render("a", [wake(0, **{names.HAPPENED_AT: "yesterday"})])


def test_command_line_says_what_to_do_first(tmp_path):
    run = [sys.executable, "-m", "agent_wakelog.cli", "--db", tmp_path / "no.db", "subjects"]
    done = subprocess.run(run, capture_output=True, text=True)
    assert done.returncode == 1 and "wakelog collect" in done.stderr
    assert not (tmp_path / "no.db").exists()
