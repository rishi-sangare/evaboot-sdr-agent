"""OpenTelemetry tracing with no SaaS: spans go to a local JSONL file per run, and also to any
OTLP/HTTP endpoint if OTEL_EXPORTER_OTLP_TRACES_ENDPOINT is set (a self-hosted Jaeger, Phoenix or
Langfuse instance all accept OTLP)."""
import json
from pathlib import Path
from typing import Sequence

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (BatchSpanProcessor, SimpleSpanProcessor, SpanExporter,
                                            SpanExportResult)


class JsonlSpanExporter(SpanExporter):
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._f = open(path, "a")

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        for s in spans:
            ctx = s.get_span_context()
            self._f.write(json.dumps({
                "trace_id": format(ctx.trace_id, "032x"),
                "span_id": format(ctx.span_id, "016x"),
                "parent_id": format(s.parent.span_id, "016x") if s.parent else None,
                "name": s.name,
                "start_ns": s.start_time, "end_ns": s.end_time,
                "duration_ms": round((s.end_time - s.start_time) / 1e6, 1),
                "status": s.status.status_code.name,
                "attributes": dict(s.attributes or {}),
                "events": [{"name": e.name, "attributes": dict(e.attributes or {})} for e in s.events],
            }, default=str) + "\n")
        self._f.flush()
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        self._f.close()


def make_provider(trace_file: Path, otlp_endpoint: str = "") -> TracerProvider:
    provider = TracerProvider(resource=Resource.create({"service.name": "evaboot-sdr-agent"}))
    provider.add_span_processor(SimpleSpanProcessor(JsonlSpanExporter(trace_file)))
    if otlp_endpoint:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=otlp_endpoint)))
    return provider


def load_spans(trace_file: Path) -> list[dict]:
    return [json.loads(line) for line in trace_file.read_text().splitlines() if line.strip()]
