import gzip
import threading
import time
import urllib.error
import urllib.request

import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans, ScopeSpans, Span

from agent_wakelog import collect
from agent_wakelog.collect import MAX_BODY
from agent_wakelog.store import Store

PROTOBUF = {"Content-Type": "application/x-protobuf"}


def request(**attributes):
    pairs = [KeyValue(key=k, value=AnyValue(string_value=v)) for k, v in attributes.items()]
    span = Span(trace_id=b"t" * 16, span_id=b"s" * 8, name="x", attributes=pairs)
    return ExportTraceServiceRequest(
        resource_spans=[ResourceSpans(scope_spans=[ScopeSpans(spans=[span])])]
    )


def post(url, body, headers=PROTOBUF):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, body, headers)) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


@pytest.mark.parametrize(
    ("path", "body", "headers", "status"),
    [
        ("/v1/traces", b"", PROTOBUF, 200),
        ("/v1/metrics", b"", PROTOBUF, 404),
        ("/v1/traces", b"\xff\xff", PROTOBUF, 400),
        ("/v1/traces", b"not gzip", PROTOBUF | {"Content-Encoding": "gzip"}, 400),
        # A web page can only send these types without asking first, so it can't write here.
        ("/v1/traces", b"", {"Content-Type": "text/plain"}, 415),
    ],
)
def test_replies(collector, path, body, headers, status):
    assert post(collector + path, body, headers) == status


def test_a_small_body_that_unpacks_to_a_huge_one_is_refused(collector):
    bomb = gzip.compress(b"\0" * (MAX_BODY + 1))
    assert len(bomb) < 100_000
    assert post(collector + "/v1/traces", bomb, PROTOBUF | {"Content-Encoding": "gzip"}) == 413


def test_the_same_span_sent_twice_is_kept_once(store, collector):
    body = request(**{"wakelog.subject": "a"}).SerializeToString()
    for _ in range(2):
        assert post(collector + "/v1/traces", body) == 200
    assert [len(t) for t in store.traces("a")] == [1]


@pytest.mark.parametrize("keep", [False, True])
def test_prompts_are_dropped_unless_asked_for(keep):
    message = request(**{"gen_ai.input.messages": "hello", "other": "kept"})
    if not keep:
        collect.clean(message)
    [row] = collect.parse(message)
    assert ("gen_ai.input.messages" in row.attributes) == keep
    assert row.attributes["other"] == "kept"


def test_forwarded_spans_are_cleaned_too(tmp_path, store, collector):
    """The fixture is the second receiver. A first one forwards to it."""
    first = Store(tmp_path / "first.db")
    server = collect.server(first, 0, forward=collector, keep_content=False)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    secret = "sk-" + "ant-api03-abcdefghijklmnop"
    message = request(**{"wakelog.subject": "a", "gen_ai.input.messages": "hi", "note": secret})
    message.resource_spans[0].scope_spans[0].spans[0].status.message = "hi"
    assert (
        post(f"http://127.0.0.1:{server.server_port}/v1/traces", message.SerializeToString()) == 200
    )
    for _ in range(50):
        if store.traces("a"):
            break
        time.sleep(0.05)
    for s in (first, store):
        [[row]] = s.traces("a")
        assert row.attributes == {"wakelog.subject": "a", "note": "[secret]"}
    server.shutdown()


def test_a_dead_forward_address_does_not_stop_the_receiver(tmp_path):
    store = Store(tmp_path / "a.db")
    server = collect.server(store, 0, forward="http://127.0.0.1:9")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    body = request(**{"wakelog.subject": "a"}).SerializeToString()
    assert post(f"http://127.0.0.1:{server.server_port}/v1/traces", body) == 200
    assert store.traces("a")
    server.shutdown()
