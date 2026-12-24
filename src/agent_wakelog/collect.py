"""A small OpenTelemetry receiver: takes spans over HTTP and saves them, cleaned, in SQLite.

It is for one person on one machine. For more, point the agent at an OpenTelemetry Collector.
"""

import logging
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.proto.common.v1.common_pb2 import AnyValue
from opentelemetry.proto.trace.v1.trace_pb2 import Status

from . import redact
from .store import SpanRow, Store

log = logging.getLogger(__name__)
MAX_BODY = 16 * 1024 * 1024


def server(store: Store, port: int, *, host: str = "127.0.0.1", keep_content: bool = False):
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
                spans = parse(ExportTraceServiceRequest.FromString(body), keep_content)
            except (DecodeError, zlib.error):
                return self._reply(400)
            store.add(spans)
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


def parse(request: ExportTraceServiceRequest, keep_content: bool = False) -> list[SpanRow]:
    clean = dict if keep_content else redact.attributes
    text = str if keep_content else redact.text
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
                        name=text(s.name),
                        service=str(about.get("service.name", "unknown")),
                        start_ns=s.start_time_unix_nano,
                        end_ns=s.end_time_unix_nano,
                        error=s.status.code == Status.STATUS_CODE_ERROR,
                        attributes=clean(_attributes(s.attributes)),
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
