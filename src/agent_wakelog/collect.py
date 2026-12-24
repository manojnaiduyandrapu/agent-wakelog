"""A small OpenTelemetry receiver: takes spans over HTTP and saves them, cleaned, in SQLite.

It is for one person on one machine. For more, point the agent at an OpenTelemetry Collector.
"""

import logging
import queue
import threading
import urllib.error
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.trace.v1.trace_pb2 import Status

from . import redact
from .names import CONTENT
from .store import SpanRow, Store

log = logging.getLogger(__name__)
MAX_BODY = 16 * 1024 * 1024


def server(
    store: Store,
    port: int,
    *,
    host: str = "127.0.0.1",
    keep_content: bool = False,
    forward: str | None = None,
) -> ThreadingHTTPServer:
    onward = _forwarder(forward) if forward else None

    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def do_POST(self) -> None:
            if self.path != "/v1/traces":
                return self._reply(404)
            if self.headers.get("Content-Type", "").split(";")[0] != "application/x-protobuf":
                return self._reply(415)
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self._reply(411)
            if not 0 <= length <= MAX_BODY:
                return self._reply(413)
            body = self.rfile.read(length)
            try:
                if self.headers.get("Content-Encoding") == "gzip":
                    unzip = zlib.decompressobj(wbits=31)
                    body = unzip.decompress(body, MAX_BODY)  # a small body can hide a huge one
                    if unzip.unconsumed_tail:
                        return self._reply(413)
                request = ExportTraceServiceRequest.FromString(body)
            except (DecodeError, zlib.error):
                return self._reply(400)
            if not keep_content:
                clean(request)
            store.add(parse(request))
            if onward:
                onward(request.SerializeToString())
            self._reply(200, ExportTraceServiceResponse().SerializeToString())

        def _reply(self, status: int, body: bytes = b"") -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/x-protobuf")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:
            log.debug(format, *args)

    return ThreadingHTTPServer((host, port), Handler)


def _forwarder(url: str):
    """Passes requests on in the background. If the other side is down, they are dropped."""
    waiting: queue.Queue[bytes] = queue.Queue(maxsize=1000)
    target = url.rstrip("/") + "/v1/traces"

    def run() -> None:
        while True:
            body = waiting.get()
            headers = {"Content-Type": "application/x-protobuf"}
            try:
                urllib.request.urlopen(
                    urllib.request.Request(target, body, headers), timeout=10
                ).close()
            except (OSError, urllib.error.URLError) as e:
                log.warning("could not forward spans to %s: %s", target, e)

    threading.Thread(target=run, daemon=True).start()

    def send(body: bytes) -> None:
        try:
            waiting.put_nowait(body)
        except queue.Full:
            log.warning("too many spans are waiting to be forwarded, dropping some")

    return send


def clean(request: ExportTraceServiceRequest) -> None:
    """Applies the same rules as the library, in place, for agents that don't use it."""
    for resource in request.resource_spans:
        for scope in resource.scope_spans:
            for span in scope.spans:
                span.name = redact.text(span.name)
                span.status.message = ""  # it usually repeats the error message
                _clean_pairs(span.attributes)
                for part in (*span.events, *span.links):
                    _clean_pairs(part.attributes)
                for event in span.events:
                    event.name = redact.text(event.name)


def _clean_pairs(pairs) -> None:
    kept = [p for p in pairs if p.key not in CONTENT]
    for p in kept:
        _clean_value(p.value)
    copies = [KeyValue.FromString(p.SerializeToString()) for p in kept]
    del pairs[:]
    pairs.extend(copies)


def _clean_value(v: AnyValue) -> None:
    kind = v.WhichOneof("value")
    if kind == "string_value":
        v.string_value = redact.text(v.string_value)
    elif kind == "bytes_value":
        v.string_value = "[bytes]"
    elif kind == "array_value":
        for x in v.array_value.values:
            _clean_value(x)
    elif kind == "kvlist_value":
        _clean_pairs(v.kvlist_value.values)


def parse(request: ExportTraceServiceRequest) -> list[SpanRow]:
    rows = []
    for resource in request.resource_spans:
        about = _attributes(resource.resource.attributes)
        for scope in resource.scope_spans:
            for s in scope.spans:
                rows.append(
                    SpanRow(
                        trace_id=s.trace_id.hex(),
                        span_id=s.span_id.hex(),
                        parent_id=s.parent_span_id.hex() or None,
                        name=s.name,
                        service=str(about.get("service.name", "unknown")),
                        start_ns=s.start_time_unix_nano,
                        end_ns=s.end_time_unix_nano,
                        error=s.status.code == Status.STATUS_CODE_ERROR,
                        attributes=_attributes(s.attributes),
                        links=[link.trace_id.hex() for link in s.links],
                    )
                )
    return rows


def _attributes(pairs) -> dict:
    return {p.key: _value(p.value) for p in pairs}


def _value(v: AnyValue):
    kind = v.WhichOneof("value")
    if kind == "array_value":
        return [_value(x) for x in v.array_value.values]
    if kind == "kvlist_value":
        return _attributes(v.kvlist_value.values)
    if kind == "bytes_value":
        return "[bytes]"
    return getattr(v, kind) if kind else None
