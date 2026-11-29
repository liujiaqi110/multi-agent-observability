"""Trace SDK built on the OpenTelemetry Python SDK.

* Spans are real OTel spans (context propagation via contextvars => asyncio-safe).
* Platform contract fields travel as ``mao.*`` span attributes; complex values are
  JSON encoded so they survive OTLP export unchanged.
* ``StoreSpanProcessor`` persists finished spans + events into the platform store.
* Cross-agent propagation uses W3C ``traceparent`` carried in message envelopes and
  span links (see ``runtime/messaging.py``).
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import threading
import time
import weakref
from collections import defaultdict
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from opentelemetry import context as otel_context
from opentelemetry import trace as otel_trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter
from opentelemetry.trace import Link, SpanContext, SpanKind, Status, StatusCode, TraceFlags

from ..storage.store import Store
from ..utils import new_id, ns_to_iso, safe_payload

ATTR = "mao."
KIND_MAP = {
    "agent": SpanKind.INTERNAL,
    "tool": SpanKind.CLIENT,
    "llm": SpanKind.CLIENT,
    "message.send": SpanKind.PRODUCER,
    "message.receive": SpanKind.CONSUMER,
    "internal": SpanKind.INTERNAL,
    "run": SpanKind.SERVER,
}
EVENT_TYPES = {
    "agent.start",
    "agent.end",
    "handoff",
    "tool.call",
    "tool.result",
    "retry",
    "error",
    "checkpoint",
    "message.send",
    "message.receive",
    "validation.failed",
    "fact.mismatch",
    "termination",
    "decision",
}


DEFAULT_MAX_SPANS_PER_TRACE = 5000


class SpanLimitExceeded(RuntimeError):
    """A trace reached MAO_MAX_SPANS_PER_TRACE; no further span is created (the run fails explicitly)."""

    code = "span_limit_exceeded"


def hex_trace(tid: int) -> str:
    return format(tid, "032x")


def hex_span(sid: int) -> str:
    return format(sid, "016x")


def _dumps(obj: Any) -> str:
    return json.dumps(safe_payload(obj), ensure_ascii=False, default=str)


class SpanHandle:
    """Wrapper exposing platform-level helpers over an OTel span."""

    def __init__(self, tel: Telemetry, span: otel_trace.Span, agent_id: str, operation: str, kind: str):
        self._tel = tel
        self.otel = span
        self.agent_id = agent_id
        self.operation = operation
        self.kind = kind
        self.failed = False
        self.output_recorded = False
        ctx = span.get_span_context()
        self.trace_id = hex_trace(ctx.trace_id)
        self.span_id = hex_span(ctx.span_id)

    def set_output(self, output: Any) -> None:
        self.output_recorded = True
        self.otel.set_attribute(ATTR + "output_json", _dumps(output))

    def set_input(self, value: Any) -> None:
        self.otel.set_attribute(ATTR + "input_json", _dumps(value))

    def set_attr(self, key: str, value: Any) -> None:
        if isinstance(value, (str, bool, int, float)):
            self.otel.set_attribute(ATTR + key, value)
        else:
            self.otel.set_attribute(ATTR + key + "_json", _dumps(value))

    def add_dependencies(self, span_ids: Sequence[str]) -> None:
        current = list(self._tel._deps.get(self.span_id, []))
        for sid in span_ids:
            if sid and sid not in current and sid != self.span_id:
                current.append(sid)
        self._tel._deps[self.span_id] = current
        self.otel.set_attribute(ATTR + "depends_on", current)

    def set_usage(
        self,
        model: str | None,
        input_tokens: int | None,
        output_tokens: int | None,
        cost: float | None,
    ) -> None:
        # Missing values are simply not set => persisted as NULL (never fabricated as 0).
        if model:
            self.otel.set_attribute(ATTR + "model", model)
        if input_tokens is not None:
            self.otel.set_attribute(ATTR + "input_tokens", int(input_tokens))
        if output_tokens is not None:
            self.otel.set_attribute(ATTR + "output_tokens", int(output_tokens))
        if cost is not None:
            self.otel.set_attribute(ATTR + "cost", float(cost))

    def event(self, event_type: str, **attributes: Any) -> str:
        if event_type not in EVENT_TYPES:
            raise ValueError(f"unknown event type: {event_type}")
        seq = self._tel.next_sequence(self.trace_id)
        event_id = new_id()
        self.otel.add_event(
            event_type,
            attributes={
                ATTR + "event_id": event_id,
                ATTR + "sequence": seq,
                ATTR + "attrs_json": _dumps(attributes),
            },
        )
        return event_id

    def fail(self, error_type: str, message: str) -> None:
        self.failed = True
        self.otel.set_attribute(ATTR + "error_type", error_type)
        self.otel.set_attribute(ATTR + "error_message", message[:2000])
        self.otel.set_status(Status(StatusCode.ERROR, f"{error_type}: {message}"[:500]))
        self.event("error", error_type=error_type, message=message[:2000])

    def link_context(self) -> SpanContext:
        return self.otel.get_span_context()


class Telemetry:
    """Owns a private TracerProvider (not the global one) so tests and runs are isolated."""

    def __init__(
        self,
        store: Store,
        *,
        otlp_endpoint: str | None = None,
        extra_exporters: Sequence[SpanExporter] = (),
        service_name: str = "mao-runtime",
        async_writes: bool = True,
        writer_options: dict[str, Any] | None = None,
        metrics: Any = None,
        max_spans_per_trace: int | None = None,
    ):
        self.store = store
        # rc.2 resource quota: spans per trace (runaway loops / fan-out cannot grow one trace without bound).
        # 0 disables the limit. Default from MAO_MAX_SPANS_PER_TRACE (5000).
        if max_spans_per_trace is None:
            import os

            max_spans_per_trace = int(os.environ.get("MAO_MAX_SPANS_PER_TRACE") or DEFAULT_MAX_SPANS_PER_TRACE)
        self.max_spans_per_trace = max_spans_per_trace
        self.provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
        # ADR-003: inside a running event loop trace data goes to that loop's TraceWriter (async, batched); in
        # synchronous code without a loop the store is written directly (that blocks no event loop)
        self.async_writes = async_writes
        self.writer_options = writer_options or {}
        self.metrics = metrics
        self._writers: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
        self._trace_tenant: dict[str, str] = {}
        self._ckpt_seq: dict[str, itertools.count] = defaultdict(lambda: itertools.count(1))
        self.store_processor = StoreSpanProcessor(store, self)
        self.provider.add_span_processor(self.store_processor)
        self._otlp_processor = None
        if otlp_endpoint:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            self._otlp_processor = BatchSpanProcessor(OTLPSpanExporter(endpoint=otlp_endpoint))
            self.provider.add_span_processor(self._otlp_processor)
        for exp in extra_exporters:
            self.provider.add_span_processor(SimpleSpanProcessor(exp))
        self.tracer = self.provider.get_tracer("agent_observability", "1.0.0")
        self._seq_lock = threading.Lock()
        self._seq: dict[str, itertools.count] = defaultdict(lambda: itertools.count(1))
        self._open: dict[str, dict[str, SpanHandle]] = defaultdict(dict)
        self._deps: dict[str, list[str]] = {}
        self._trace_spans: dict[str, set[str]] = defaultdict(set)

    # ------------------------------------------------------------------ ADR-003 write path
    def writer(self, create: bool = True, db: Any = None):
        """The TraceWriter of the event loop running in this thread (created on first use), or None outside a loop.
        ``db``: an AsyncDB of this loop to share (one async pool per process, D-047 budget)."""
        if not self.async_writes:
            return None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        w = self._writers.get(loop)
        if w is None and create:
            from ..storage.aio import AsyncDB
            from .writer import TraceWriter

            w = TraceWriter(db or AsyncDB(self.store.url), metrics=self.metrics, **self.writer_options).start()
            self._writers[loop] = w
        return w

    def _tenant_of(self, trace_id: str) -> str:
        from ..security.context import CURRENT_TENANT

        return self._trace_tenant.get(trace_id) or CURRENT_TENANT.get()

    def _submit(self, kind: str, trace_id: str, data: Any, tenant: str | None = None) -> bool:
        w = self.writer()
        if w is None:
            return False
        from .writer import Op

        w.submit(tenant or self._tenant_of(trace_id), Op(kind, trace_id, data))
        return True

    def record_trace_start(self, row: dict[str, Any]) -> None:
        row = dict(row)
        row.setdefault("started_at", ns_to_iso(row["start_ns"]))
        self._trace_tenant[row["trace_id"]] = row.get("tenant_id") or "default"
        if not self._submit("trace", row["trace_id"], row, tenant=self._trace_tenant[row["trace_id"]]):
            self.store.create_trace(row)

    def record_trace_finish(self, trace_id: str, **values: Any) -> None:
        if "end_ns" in values and "ended_at" not in values:
            values["ended_at"] = ns_to_iso(values["end_ns"])
        if not self._submit("trace_update", trace_id, values):
            self.store.finish_trace(trace_id, **values)

    def record_message(self, row: dict[str, Any]) -> None:
        if not self._submit("message", row["trace_id"], row):
            self.store.insert_message(row)

    def record_message_received(self, message_id: str, trace_id: str, span_id: str, at: str) -> None:
        if not self._submit("message_received", trace_id, (message_id, span_id, at)):
            self.store.mark_message_received(message_id, span_id, at, trace_id=trace_id)

    def next_checkpoint_sequence(self, trace_id: str) -> int:
        """In-memory per trace (the former per-checkpoint SELECT on the checkpoints table grew with the table)."""
        with self._seq_lock:
            return next(self._ckpt_seq[trace_id])

    def record_checkpoint(self, row: dict[str, Any]) -> None:
        if not self._submit("checkpoint", row["trace_id"], row):
            self.store.insert_checkpoint(row)

    async def admit(self) -> None:
        w = self.writer(create=False)
        if w is not None:
            await w.admit()

    async def flush_trace(self, trace_id: str) -> None:
        w = self.writer(create=False)
        if w is not None:
            await w.flush_trace(trace_id)

    async def close_writer(self) -> None:
        w = self.writer(create=False)
        if w is not None:
            await w.close()
            try:
                del self._writers[asyncio.get_running_loop()]
            except (KeyError, RuntimeError):
                pass

    def next_sequence(self, trace_id: str) -> int:
        with self._seq_lock:
            return next(self._seq[trace_id])

    def open_spans(self, trace_id: str) -> list[SpanHandle]:
        return list(self._open.get(trace_id, {}).values())

    @contextmanager
    def span(
        self,
        name: str,
        *,
        agent_id: str,
        operation: str,
        kind: str = "internal",
        input: Any = None,
        call_key: str | None = None,
        depends_on: Sequence[str] = (),
        links: Sequence[tuple[SpanContext, dict[str, Any]]] = (),
        attributes: dict[str, Any] | None = None,
        new_trace: bool = False,
    ) -> Iterator[SpanHandle]:
        attrs: dict[str, Any] = {
            ATTR + "agent_id": agent_id,
            ATTR + "operation": operation,
            ATTR + "span_kind": kind,
        }
        if call_key:
            attrs[ATTR + "call_key"] = call_key
        if input is not None:
            attrs[ATTR + "input_json"] = _dumps(input)
        for k, v in (attributes or {}).items():
            attrs[ATTR + k] = v if isinstance(v, (str, bool, int, float)) else _dumps(v)
        if not new_trace and self.max_spans_per_trace:
            cur = otel_trace.get_current_span().get_span_context()
            if cur.is_valid:
                tid = hex_trace(cur.trace_id)
                if len(self._trace_spans.get(tid, ())) >= self.max_spans_per_trace:
                    if self.metrics is not None and hasattr(self.metrics, "span_limit_rejections"):
                        self.metrics.span_limit_rejections.inc()
                    raise SpanLimitExceeded(f"trace {tid} reached the span limit ({self.max_spans_per_trace})")
        otel_links = [Link(ctx, {k: str(v) for k, v in la.items()}) for ctx, la in links]
        ctx = otel_context.Context() if new_trace else None
        span = self.tracer.start_span(name, context=ctx, kind=KIND_MAP.get(kind, SpanKind.INTERNAL), attributes=attrs, links=otel_links)
        handle = SpanHandle(self, span, agent_id, operation, kind)
        if depends_on:
            handle.add_dependencies(depends_on)
        self._open[handle.trace_id][handle.span_id] = handle
        self._trace_spans[handle.trace_id].add(handle.span_id)
        mono0 = time.perf_counter_ns()
        token = otel_context.attach(otel_trace.set_span_in_context(span))
        try:
            if kind == "agent":
                handle.event("agent.start", agent_id=agent_id, operation=operation)
            yield handle
            if kind == "agent":
                handle.event("agent.end", agent_id=agent_id, status="error" if handle.failed else "ok")
            if not handle.failed:
                span.set_status(Status(StatusCode.OK))
        except asyncio.CancelledError:
            handle.fail("Cancelled", "task was cancelled")
            raise
        except BaseException as exc:  # noqa: BLE001 - re-raised
            if not handle.failed:
                handle.fail(type(exc).__name__, str(exc))
            raise
        finally:
            span.set_attribute(ATTR + "duration_ms", (time.perf_counter_ns() - mono0) / 1e6)
            otel_context.detach(token)
            self._open[handle.trace_id].pop(handle.span_id, None)
            span.end()

    def close_unfinished(self, trace_id: str, exclude: set[str] | frozenset[str] = frozenset()) -> int:
        """Force-close spans left open (abnormal termination). Returns count."""
        leftovers = [h for h in self.open_spans(trace_id) if h.span_id not in exclude]
        for h in leftovers:
            try:
                h.fail("Unclosed", "span was not closed before trace end")
            finally:
                h.otel.end()
                self._open[trace_id].pop(h.span_id, None)
        return len(leftovers)

    def forget_trace(self, trace_id: str) -> None:
        for sid in self._trace_spans.pop(trace_id, set()):
            self._deps.pop(sid, None)
        self._open.pop(trace_id, None)
        self._trace_tenant.pop(trace_id, None)
        with self._seq_lock:
            self._seq.pop(trace_id, None)
            self._ckpt_seq.pop(trace_id, None)

    def flush(self, timeout_ms: int = 10_000) -> bool:
        return self.provider.force_flush(timeout_ms)

    def shutdown(self) -> None:
        self.provider.shutdown()


# ---------------------------------------------------------------------------------------
# Conversion from OTel span (SDK ReadableSpan or OTLP proto) to platform rows
# ---------------------------------------------------------------------------------------


def _loads(value: Any) -> Any:
    if value is None:
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


def build_rows(
    *,
    trace_id: str,
    span_id: str,
    parent_span_id: str | None,
    name: str,
    start_ns: int,
    end_ns: int | None,
    status_code: str,
    status_message: str | None,
    attributes: dict[str, Any],
    events: list[tuple[str, int, dict[str, Any]]],
    links: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    a = attributes
    extra = {
        k[len(ATTR):]: v
        for k, v in a.items()
        if k.startswith(ATTR)
        and k[len(ATTR):]
        not in {
            "agent_id", "operation", "span_kind", "call_key", "input_json", "output_json", "depends_on",
            "model", "input_tokens", "output_tokens", "cost", "error_type", "error_message", "duration_ms",
        }
    }
    extra = {k: (_loads(v) if k.endswith("_json") else v) for k, v in extra.items()}
    non_mao = {k: v for k, v in a.items() if not k.startswith(ATTR)}
    if non_mao:
        extra["otel"] = {k: (list(v) if isinstance(v, tuple) else v) for k, v in non_mao.items()}
    status = {"OK": "ok", "ERROR": "error"}.get(status_code, "unset")
    error_type = a.get(ATTR + "error_type")
    if status == "error" and not error_type:
        error_type = "Error"
    row = {
        "span_id": span_id,
        "trace_id": trace_id,
        "parent_span_id": parent_span_id,
        "name": name,
        "agent_id": a.get(ATTR + "agent_id"),
        "operation": a.get(ATTR + "operation", name),
        "span_kind": a.get(ATTR + "span_kind", "internal"),
        "call_key": a.get(ATTR + "call_key"),
        "started_at": ns_to_iso(start_ns),
        "ended_at": ns_to_iso(end_ns),
        "start_ns": start_ns,
        "end_ns": end_ns,
        "duration_ms": a.get(ATTR + "duration_ms", ((end_ns - start_ns) / 1e6) if end_ns else None),
        "status": status,
        "error_type": error_type,
        "error_message": a.get(ATTR + "error_message") or (status_message if status == "error" else None),
        "model": a.get(ATTR + "model"),
        "input_tokens": a.get(ATTR + "input_tokens"),
        "output_tokens": a.get(ATTR + "output_tokens"),
        "cost": a.get(ATTR + "cost"),
        "input": _loads(a.get(ATTR + "input_json")),
        "output": _loads(a.get(ATTR + "output_json")),
        "depends_on": list(a.get(ATTR + "depends_on") or []),
        "links": links,
        "attributes": extra,
    }
    ev_rows = []
    for ev_name, ts, ev_attrs in events:
        ev_rows.append(
            {
                "event_id": ev_attrs.get(ATTR + "event_id") or new_id(),
                "trace_id": trace_id,
                "span_id": span_id,
                "event_type": ev_name,
                "timestamp": ns_to_iso(ts),
                "ts_ns": ts,
                "sequence": int(ev_attrs.get(ATTR + "sequence", 0)),
                "attributes": _loads(ev_attrs.get(ATTR + "attrs_json")) or {
                    k: v for k, v in ev_attrs.items() if not k.startswith(ATTR)
                },
            }
        )
    return row, ev_rows


def rows_from_readable(span: ReadableSpan) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    ctx = span.context
    parent = span.parent
    return build_rows(
        trace_id=hex_trace(ctx.trace_id),
        span_id=hex_span(ctx.span_id),
        parent_span_id=hex_span(parent.span_id) if parent else None,
        name=span.name,
        start_ns=span.start_time,
        end_ns=span.end_time,
        status_code=span.status.status_code.name,
        status_message=span.status.description,
        attributes=dict(span.attributes or {}),
        events=[(e.name, e.timestamp, dict(e.attributes or {})) for e in span.events],
        links=[
            {
                "trace_id": hex_trace(lk.context.trace_id),
                "span_id": hex_span(lk.context.span_id),
                "attributes": dict(lk.attributes or {}),
            }
            for lk in span.links
        ],
    )


class StoreSpanProcessor(SpanProcessor):
    """Persists each finished span: through the loop's TraceWriter (ADR-003) or, outside an event loop, directly."""

    def __init__(self, store: Store, tel: Telemetry | None = None):
        self.store = store
        self.tel = tel
        self.exported = 0
        self.failures: list[str] = []

    def on_start(self, span, parent_context=None) -> None:  # noqa: D401
        return None

    def on_end(self, span: ReadableSpan) -> None:
        try:
            row, evs = rows_from_readable(span)
            if self.tel is not None and self.tel._submit("span", row["trace_id"], (row, evs)):
                self.exported += 1
            elif self.store.insert_span(row, evs):
                self.exported += 1
        except Exception as exc:  # surfaced via /api/health and logged (IR-014)
            self.failures.append(f"{type(exc).__name__}: {exc}")
            logging.getLogger("agent_observability.telemetry").error("span persistence failed: %s", exc)

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


def context_from_ids(trace_id: str, span_id: str) -> SpanContext:
    return SpanContext(
        trace_id=int(trace_id, 16), span_id=int(span_id, 16), is_remote=True, trace_flags=TraceFlags(TraceFlags.SAMPLED)
    )
