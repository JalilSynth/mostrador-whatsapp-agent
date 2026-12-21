import pytest

from mostrador.db import Store
from mostrador.trace import Tracer


def test_spans_are_exported_with_their_parent():
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    memory, provider = InMemorySpanExporter(), TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(memory))
    store = Store()
    with Tracer(store, provider.get_tracer("t")).turn("1", input="hola") as t:
        with t.span("chat m", **{"gen_ai.request.model": "m"}):
            pass
    spans = {s.name: s for s in memory.get_finished_spans()}
    root, chat = spans["invoke_agent mostrador"], spans["chat m"]
    assert chat.parent.span_id == root.context.span_id and chat.attributes["gen_ai.request.model"] == "m"
    assert len(store.all("SELECT * FROM spans")) == 2
