"""OpenTelemetry tracing: one trace per report, one span per step.

    soilx.extract                    file hash, method, model, result counts
      layout.load                    pages, OCR pages, hidden words
        layout.page                  per page: source, words, rows
      redact                         masked words by kind
      extract.rules                  candidates
      extract.llm
        llm.page                     per page: chunks
          llm.call                   per model call: model, tokens, cache hit, seconds
      combine                        agreement: both readers / model only / rules only
      validate                       proposed, needs review, issue counts

**Spans never carry report text**: only counts, ids, hashes, timings and issue
names. A trace can go to any backend without becoming a copy of a grower's report.

Export: JSON lines in `.cache/traces/` by default (read them with
`python -m soilx trace`), plus OTLP over HTTP when OTEL_EXPORTER_OTLP_ENDPOINT is set
(Jaeger, Grafana Tempo, Honeycomb, Langfuse...). Attribute names follow the
OpenTelemetry GenAI conventions where they exist (gen_ai.*).
"""
from __future__ import annotations

import json
import os
from collections.abc import Sequence
from contextlib import contextmanager
from pathlib import Path

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult

VERSION = "0.2.0"
TRACE_DIR = Path(os.environ.get("SOILX_TRACES", ".cache/traces"))
_configured = False


class JsonlExporter(SpanExporter):
    """Writes each finished span as one JSON line, one file per trace."""

    def __init__(self, directory: Path):
        self.dir = directory

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        self.dir.mkdir(parents=True, exist_ok=True)
        for s in spans:
            rec = {
                "trace_id": f"{s.context.trace_id:032x}", "span_id": f"{s.context.span_id:016x}",
                "parent_id": f"{s.parent.span_id:016x}" if s.parent else None,
                "name": s.name, "start": s.start_time, "end": s.end_time,
                "status": s.status.status_code.name, "attributes": dict(s.attributes or {}),
                "events": [{"name": e.name, "attributes": dict(e.attributes or {})} for e in s.events],
            }
            with open(self.dir / f"{rec['trace_id']}.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        pass


def setup() -> None:
    """Install the tracer provider once per process. Safe to call repeatedly."""
    global _configured
    if _configured:
        return
    _configured = True
    provider = TracerProvider(resource=Resource.create({"service.name": "soilx", "service.version": VERSION}))
    if os.environ.get("SOILX_TRACES", "") != "off":
        provider.add_span_processor(SimpleSpanProcessor(JsonlExporter(TRACE_DIR)))
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)


def tracer() -> trace.Tracer:
    setup()
    return trace.get_tracer("soilx", VERSION)


@contextmanager
def span(name: str, **attrs):
    """A span with attributes; None values are skipped (OpenTelemetry rejects them)."""
    with tracer().start_as_current_span(name) as s:
        set_attrs(s, **attrs)
        yield s


def set_attrs(s, **attrs) -> None:
    for k, v in attrs.items():
        if v is not None:
            s.set_attribute(k.replace("__", "."), v)


def current_trace_id() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    return f"{ctx.trace_id:032x}" if ctx.is_valid else None


def flush() -> None:
    p = trace.get_tracer_provider()
    if hasattr(p, "force_flush"):
        p.force_flush()


def summary(directory: Path = TRACE_DIR) -> str:
    """Monitoring view over every stored trace: the signals DESIGN.md section 8 watches."""
    roots, calls = [], []
    for f in directory.glob("*.jsonl"):
        for line in f.read_text(encoding="utf-8").splitlines():
            s = json.loads(line)
            if s["name"] == "soilx.extract":
                roots.append(s)
            elif s["name"] == "llm.call":
                calls.append(s)
    if not roots:
        return "no traces yet"

    def pct(xs, q):
        xs = sorted(xs)
        return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else 0.0

    a = [r["attributes"] for r in roots]
    total = sum(x.get("soilx.measurements", 0) for x in a)
    review = sum(x.get("soilx.needs_review", 0) for x in a)
    secs = [(r["end"] - r["start"]) / 1e9 for r in roots]
    fresh = [c["attributes"].get("soilx.model_seconds", 0) for c in calls if not c["attributes"].get("soilx.cache_hit")]
    model = [c["attributes"].get("soilx.model_seconds", 0) for c in calls]
    errors = sum(r["status"] == "ERROR" for r in roots + calls)
    lines = [
        f"reports                {len(roots)}   (errors: {errors})",
        "methods                " + ", ".join(f"{m}: {sum(x.get('soilx.method') == m for x in a)}" for m in sorted({x.get('soilx.method') for x in a})),
        f"measurements           {total}, needs review {review} ({review / total:.0%})" if total else "measurements           0",
        f"report time            p50 {pct(secs, .5):.1f} s, p95 {pct(secs, .95):.1f} s",
        f"model calls            {len(calls)}, cache hits {len(calls) - len(fresh)} ({(len(calls) - len(fresh)) / len(calls):.0%})" if calls else "model calls            0",
        f"model compute / call   p50 {pct(model, .5):.0f} s, p95 {pct(model, .95):.0f} s",
        f"tokens                 in {sum(c['attributes'].get('gen_ai.usage.input_tokens', 0) for c in calls)}, "
        f"out {sum(c['attributes'].get('gen_ai.usage.output_tokens', 0) for c in calls)}",
        f"unredacted model calls {sum(not c['attributes'].get('soilx.redacted') for c in calls)}",
        f"reports with hidden text            {sum(x.get('soilx.hidden_words', 0) > 0 for x in a)}",
        f"reports with instruction-like rows  {sum(x.get('soilx.instruction_like_rows', 0) > 0 for x in a)}",
        f"photo uploads (OCR)                 {sum(x.get('soilx.file_type') != '.pdf' for x in a)}",
    ]
    return "\n".join(lines)


def render(trace_id: str | None = None, directory: Path = TRACE_DIR) -> str:
    """The span tree of one trace (the latest if no id is given), with durations and attributes."""
    files = sorted(directory.glob("*.jsonl"), key=lambda f: f.stat().st_mtime)
    if not files:
        return "no traces yet"
    f = directory / f"{trace_id}.jsonl" if trace_id else files[-1]
    spans = [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line.strip()]
    kids: dict[str | None, list[dict]] = {}
    for s in spans:
        kids.setdefault(s["parent_id"], []).append(s)
    lines = [f"trace {spans[0]['trace_id']}"]

    def walk(parent, depth):
        for s in sorted(kids.get(parent, []), key=lambda s: s["start"]):
            ms = (s["end"] - s["start"]) / 1e6
            attrs = " ".join(f"{k}={v}" for k, v in s["attributes"].items())
            flag = "" if s["status"] != "ERROR" else "  ERROR"
            lines.append(f"{'  ' * depth}{s['name']:<{max(1, 28 - 2 * depth)}} {ms:>9.1f} ms  {attrs}{flag}")
            walk(s["span_id"], depth + 1)

    walk(None, 0)
    return "\n".join(lines)
