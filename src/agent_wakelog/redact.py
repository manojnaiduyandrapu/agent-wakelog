"""Removes prompts, secrets and email addresses. On by default, wherever spans are kept or sent."""

import re
from collections.abc import Mapping, Sequence

from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import Link, Status

from .names import CONTENT

MAX_TEXT = 300
SECRETS = re.compile(
    r"""
      sk-[\w-]{16,}                                       # OpenAI, Anthropic
    | (?:gh[pousr]|github_pat)_\w{20,}                    # GitHub
    | (?:AKIA|ASIA)[A-Z0-9]{16}                           # AWS
    | AIza[\w-]{30,}                                      # Google
    | xox[a-z]-[\w-]{10,}                                 # Slack
    | eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]*                   # JWT
    | -----BEGIN[ ][A-Z ]*PRIVATE[ ]KEY-----.*            # the rest of the text goes too
    | (?<=://)[^\s/:@]*:[^\s/@]+(?=@)                     # user:password@ in a URL
    | (?i:bearer)\s+[\w.~+/=-]{12,}
    | (?i:(?:api[_-]?key|password|passwd|secret|token)["']?\s*[:=]\s*)["']?[^\s"',;]{6,}
    """,
    re.VERBOSE | re.DOTALL,
)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def text(value: str) -> str:
    # Secrets go before the cut, so half a key can't be left at the end.
    value = EMAIL.sub("[email]", SECRETS.sub("[secret]", value))
    return value if len(value) <= MAX_TEXT else value[:MAX_TEXT] + "…"


def attributes(values: Mapping | None) -> dict:
    return {k: _clean(v) for k, v in (values or {}).items() if k not in CONTENT}


def _clean(value):
    if isinstance(value, str):
        return text(value)
    if isinstance(value, Mapping):
        return attributes(value)
    if isinstance(value, Sequence) and not isinstance(value, bytes):
        return [_clean(v) for v in value]
    return "[bytes]" if isinstance(value, bytes) else value


class RedactingExporter(SpanExporter):
    """Wraps another exporter, so nothing leaves the process uncleaned."""

    def __init__(self, inner: SpanExporter):
        self._inner = inner

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self._inner.export([_clean_span(s) for s in spans])

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return self._inner.force_flush(timeout_millis)


def _clean_span(s: ReadableSpan) -> ReadableSpan:
    return ReadableSpan(
        name=text(s.name),
        context=s.context,
        parent=s.parent,
        resource=s.resource,
        attributes=attributes(s.attributes),
        events=[Event(text(e.name), attributes(e.attributes), e.timestamp) for e in s.events],
        links=[Link(link.context, attributes(link.attributes)) for link in s.links],
        kind=s.kind,
        status=Status(s.status.status_code),  # its description repeats the error message
        start_time=s.start_time,
        end_time=s.end_time,
        instrumentation_scope=s.instrumentation_scope,
    )
