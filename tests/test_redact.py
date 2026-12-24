import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent_wakelog import RedactingExporter, redact

# Built from parts, so secret scanners don't report this file.
FAKE = [
    "sk-" + "ant-api03-abcdefghijklmnop",
    "github_" + "pat_11ABCDEFG0abcdefghijkl_xyz",
    "gh" + "p_abcdefghijklmnopqrstuvwxyz0123456789",
    "AKIA" + "ABCDEFGHIJKLMNOP",
    "Bearer " + "abc.def-ghi_jkl.mno",
    "password: " + "hunter2hunter2",
    'api_key="' + 'abcdef123456"',
    "-----BEGIN RSA " + "PRIVATE KEY-----\nabc\ndef",
    "ana.b+c@mail.example.com",
]


@pytest.mark.parametrize("secret", FAKE)
def test_secrets_are_removed(secret):
    cleaned = redact.text(f"before {secret} after")
    assert cleaned.startswith("before [")
    for part in secret.split()[-1:]:
        assert part.strip('"') not in cleaned


def test_a_password_in_an_address():
    assert redact.text("postgres://me:hunter2@db/x") == "postgres://[secret]@db/x"


@pytest.mark.parametrize(
    "harmless", ["It returned 1,204 tokens: fine", "me/lib#5", "The task-list is empty", "a@b"]
)
def test_ordinary_text_is_left_alone(harmless):
    assert redact.text(harmless) == harmless


def test_a_secret_at_the_cut_is_not_left_half():
    assert "sk-" not in redact.text("x" * 290 + " " + FAKE[0])


def test_nothing_uncleaned_is_exported():
    kept = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(RedactingExporter(kept)))
    with pytest.raises(ValueError):
        with provider.get_tracer("t").start_as_current_span(FAKE[0]) as span:
            span.set_attributes({"gen_ai.input.messages": "the prompt", "list": [FAKE[1], "ok"]})
            span.add_event("note", {"a": FAKE[2]})
            raise ValueError("the prompt " + FAKE[0])
    [span] = kept.get_finished_spans()
    everything = span.to_json()
    assert "the prompt" not in everything
    assert not any(secret in everything for secret in FAKE)
    assert span.attributes["list"] == ("[secret]", "ok") or span.attributes["list"] == [
        "[secret]",
        "ok",
    ]
    assert span.status.is_ok is False
