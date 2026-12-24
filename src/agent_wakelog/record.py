"""Helpers for the agent itself. They make ordinary OpenTelemetry spans, so any backend works."""

import hashlib
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Link, Span, SpanKind, Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from . import names
from .redact import RedactingExporter

_tracer = trace.get_tracer("agent_wakelog")
_subject: ContextVar[str | None] = ContextVar("wakelog_subject", default=None)


def setup(service: str) -> TracerProvider | None:
    """Sends spans to OTEL_EXPORTER_OTLP_ENDPOINT. Does nothing if that is not set."""
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return None
    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    # A killed process loses what it has not sent yet, so don't wait the usual 5 seconds.
    exporter = RedactingExporter(OTLPSpanExporter())
    provider.add_span_processor(BatchSpanProcessor(exporter, schedule_delay_millis=500))
    trace.set_tracer_provider(provider)
    return provider


class Wake:
    def __init__(self, span: Span):
        self._span = span

    def outcome(
        self, name: str, reason: str = "", *, waiting_for: str = "", verdict: str = ""
    ) -> None:
        """What came of this wake-up. Staying quiet is an outcome too.

        waiting_for says who has to act next, such as "approval". Say "nothing" when that is over.
        verdict is "approved" or "rejected", when this wake-up brings a person's decision.
        """
        self._span.set_attribute(names.OUTCOME, name)
        if reason:
            self._span.set_attribute(names.REASON, reason)
        if waiting_for:
            self._span.set_attribute(names.WAITING_FOR, waiting_for)
        if verdict:
            self._span.set_attribute(names.VERDICT, verdict)

    @property
    def traceparent(self) -> str:
        """Save this, and pass it as `previous` the next time this subject wakes the agent."""
        carrier: dict[str, str] = {}
        TraceContextTextMapPropagator().inject(carrier, trace.set_span_in_context(self._span))
        return carrier.get("traceparent", "")


@contextmanager
def wake_up(
    subject: str,
    trigger: str,
    *,
    agent: str,
    happened_at: datetime | None = None,
    previous: str | None = None,
    attempt: int = 1,
) -> Iterator[Wake]:
    """One wake-up is one trace. Traces about the same subject are linked, not merged.

    A single trace that stays open for days would only show up once it ends, if ever.
    """
    attributes = {
        names.OPERATION: "invoke_agent",
        names.AGENT: agent,
        names.CONVERSATION: subject,
        names.SUBJECT: subject,
        names.TRIGGER: trigger,
        names.ATTEMPT: attempt,
    }
    if happened_at:
        attributes[names.HAPPENED_AT] = happened_at.isoformat()
    links = []
    if previous:
        carrier = {"traceparent": previous}
        found = trace.get_current_span(TraceContextTextMapPropagator().extract(carrier, Context()))
        if found.get_span_context().is_valid:
            links = [Link(found.get_span_context(), {"wakelog.link": "previous"})]
    token = _subject.set(subject)
    try:
        # An empty context makes this the start of a new trace, whatever else is running.
        with _span(f"invoke_agent {agent}", attributes, context=Context(), links=links) as span:
            yield Wake(span)
    finally:
        _subject.reset(token)


class ModelCall:
    def __init__(self, span: Span):
        self._span = span

    def usage(
        self,
        *,
        input_tokens: int,
        output_tokens: int,
        cache_read: int = 0,
        cache_write: int = 0,
        cost_usd: float | None = None,
    ) -> None:
        """input_tokens is the total, with cached tokens included."""
        self._span.set_attribute(names.INPUT_TOKENS, input_tokens)
        self._span.set_attribute(names.OUTPUT_TOKENS, output_tokens)
        if cache_read:
            self._span.set_attribute(names.CACHE_READ_TOKENS, cache_read)
        if cache_write:
            self._span.set_attribute(names.CACHE_WRITE_TOKENS, cache_write)
        if cost_usd is not None:
            self._span.set_attribute(names.COST_USD, float(cost_usd))

    def anthropic(self, message, cost_usd: float | None = None) -> None:
        """Records a message from the Anthropic SDK, which counts cached tokens separately."""
        u = message.usage
        read, write = u.cache_read_input_tokens or 0, u.cache_creation_input_tokens or 0
        self.usage(
            input_tokens=u.input_tokens + read + write,
            output_tokens=u.output_tokens,
            cache_read=read,
            cache_write=write,
            cost_usd=cost_usd,
        )
        self._span.set_attribute(names.RESPONSE_MODEL, message.model)
        if message.stop_reason:
            self._span.set_attribute(names.FINISH_REASONS, [message.stop_reason])


@contextmanager
def model_call(provider: str, model: str) -> Iterator[ModelCall]:
    attributes = {
        names.OPERATION: "chat",
        names.PROVIDER: provider,
        names.REQUEST_MODEL: model,
    }
    with _span(f"chat {model}", _with_subject(attributes), kind=SpanKind.CLIENT) as span:
        yield ModelCall(span)


class ToolCall:
    def __init__(self, span: Span):
        self._span = span

    def failed(self, kind: str) -> None:
        """For a tool that reports a problem in its answer instead of raising an error."""
        self._span.set_attribute(names.ERROR_TYPE, kind)
        self._span.set_status(Status(StatusCode.ERROR))


@contextmanager
def tool(name: str, input: object = None) -> Iterator["ToolCall"]:
    """The input itself is not recorded. Only a short hash is, to notice repeated calls."""
    attributes = {names.OPERATION: "execute_tool", names.TOOL: name}
    if input is not None:
        text = json.dumps(input, sort_keys=True, default=str)
        attributes[names.INPUT_HASH] = hashlib.sha256(text.encode()).hexdigest()[:16]
    with _span(f"execute_tool {name}", _with_subject(attributes)) as span:
        yield ToolCall(span)


def _with_subject(attributes: dict) -> dict:
    # Every span names its subject. If the process dies, the wake-up's own span is never sent,
    # and this is what still ties its finished steps to the right story.
    subject = _subject.get()
    return attributes | ({names.CONVERSATION: subject} if subject else {})


@contextmanager
def _span(name: str, attributes: dict, **options) -> Iterator[Span]:
    options |= {"record_exception": False, "set_status_on_exception": False}
    with _tracer.start_as_current_span(name, attributes=attributes, **options) as span:
        try:
            yield span
        except BaseException as e:
            # Only the type: messages often quote the input.
            span.set_attribute(names.ERROR_TYPE, type(e).__qualname__)
            span.set_status(Status(StatusCode.ERROR))
            raise
