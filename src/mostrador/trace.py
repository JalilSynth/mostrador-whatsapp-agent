"""Spans for every turn, stored in SQLite with OpenTelemetry GenAI attribute names.

Set OTEL_EXPORTER_OTLP_ENDPOINT (and install the `otel` extra) to also send them to Langfuse, Jaeger, etc.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from contextlib import contextmanager

from .db import Store


class Tracer:
    def __init__(self, store: Store, otel=None):
        self.store = store
        self.otel = otel or _otlp()

    @contextmanager
    def turn(self, wa_id: str, **attrs):
        t = Turn(wa_id)
        try:
            with t.span("invoke_agent mostrador", **{"gen_ai.operation.name": "invoke_agent", **attrs}):
                yield t
        finally:
            with self.store.tx():
                for s in t.spans:
                    self.store.run("INSERT INTO spans(trace_id,span_id,parent_id,wa_id,name,start,end,attrs) "
                                   "VALUES(?,?,?,?,?,?,?,?)", t.id, s["id"], s["parent"], wa_id, s["name"],
                                   s["start"], s["end"], json.dumps(s["attrs"], ensure_ascii=False))
            if self.otel:
                self._export(t)

    def _export(self, t: Turn) -> None:
        from opentelemetry import trace as ot
        ctx = {}
        for s in t.spans:  # parents come before children
            span = self.otel.start_span(s["name"], context=ctx.get(s["parent"]), start_time=int(s["start"] * 1e9))
            for k, v in s["attrs"].items():
                span.set_attribute(k, v if isinstance(v, (str, int, float, bool)) else json.dumps(v))
            ctx[s["id"]] = ot.set_span_in_context(span)
            span.end(end_time=int(s["end"] * 1e9))


class Turn:
    def __init__(self, wa_id: str):
        self.id, self.wa_id, self.spans, self._stack = secrets.token_hex(16), wa_id, [], []

    @contextmanager
    def span(self, name: str, **attrs):
        s = {"id": secrets.token_hex(8), "parent": self._stack[-1] if self._stack else None, "name": name,
             "start": time.time(), "end": 0.0, "attrs": dict(attrs)}
        self.spans.append(s)
        self._stack.append(s["id"])
        try:
            yield s["attrs"]
        except Exception as e:
            s["attrs"]["error.type"] = type(e).__name__
            raise
        finally:
            s["end"] = time.time()
            self._stack.pop()


def _otlp():
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return None
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    provider = TracerProvider(resource=Resource.create({"service.name": "mostrador"}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    return provider.get_tracer("mostrador")
