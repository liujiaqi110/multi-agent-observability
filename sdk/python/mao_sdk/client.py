"""Tracer setup and span helpers following the MAO span schema v1 (``mao.*`` attributes)."""

from __future__ import annotations

import json
import logging
import threading
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http import Compression
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import Link, Status, StatusCode

from .redaction import redact

SCHEMA_VERSION = 1
MAX_JSON = 8000
log = logging.getLogger("mao_sdk")
_state: dict[str, Any] = {"provider": None, "tracer": None, "exporter": None}


class _CountingExporter(SpanExporter):
    """Wraps the OTLP exporter: counts outcomes and NEVER raises into the application."""

    def __init__(self, inner: SpanExporter):
        self.inner = inner
        self.lock = threading.Lock()
        self.counts = {"exported": 0, "failed_batches": 0, "failed_spans": 0}

    def export(self, spans: Sequence) -> SpanExportResult:
        try:
            res = self.inner.export(spans)
        except Exception:  # network errors etc.: drop, count, keep the app running
            log.warning("mao_sdk: export failed", exc_info=True)
            res = SpanExportResult.FAILURE
        with self.lock:
            if res == SpanExportResult.SUCCESS:
                self.counts["exported"] += len(spans)
            else:
                self.counts["failed_batches"] += 1
                self.counts["failed_spans"] += len(spans)
        return res

    def shutdown(self) -> None:
        try:
            self.inner.shutdown()
        except Exception:
            log.warning("mao_sdk: exporter shutdown failed", exc_info=True)

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


def configure(endpoint: str, token: str, *, service: str = "agents", project: str | None = None,
              export_timeout_s: float = 5.0, max_queue_size: int = 2048, batch_size: int = 256,
              schedule_delay_ms: int = 500, provider: TracerProvider | None = None) -> TracerProvider:
    """Install a tracer provider that exports to ``{endpoint}/v1/traces`` (gzip, bearer token)."""
    headers = {"authorization": f"Bearer {token}"}
    if project:
        headers["x-mao-project"] = project
    exporter = _CountingExporter(OTLPSpanExporter(endpoint=endpoint.rstrip("/") + "/v1/traces", headers=headers,
                                                  timeout=export_timeout_s, compression=Compression.Gzip))
    tp = provider or TracerProvider(resource=Resource.create({"service.name": service,
                                                              "mao.schema_version": SCHEMA_VERSION}))
    batch_size = max(1, min(batch_size, max_queue_size))  # OTel requires batch <= queue; never fail configure()
    tp.add_span_processor(BatchSpanProcessor(exporter, max_queue_size=max_queue_size, max_export_batch_size=batch_size,
                                             schedule_delay_millis=schedule_delay_ms,
                                             export_timeout_millis=int(export_timeout_s * 1000)))
    _state.update(provider=tp, tracer=tp.get_tracer("mao_sdk", "0.1.0"), exporter=exporter)
    return tp


def stats() -> dict[str, int]:
    ex = _state.get("exporter")
    return dict(ex.counts) if ex else {}


def shutdown() -> None:
    tp = _state.get("provider")
    if tp is not None:
        tp.shutdown()  # flushes the batch queue within the export timeout


def _tracer():
    if _state["tracer"] is None:  # not configured: spans go to the global (possibly no-op) provider
        return trace.get_tracer("mao_sdk")
    return _state["tracer"]


def _json(v: Any) -> str:
    t = json.dumps(redact(v), ensure_ascii=False, default=str)
    return t if len(t) <= MAX_JSON else json.dumps({"_truncated": True, "preview": t[:MAX_JSON]})


@dataclass
class SpanHandle:
    otel: Any

    def set_output(self, value: Any) -> None:
        self.otel.set_attribute("mao.output_json", _json(value))

    def set_usage(self, model: str | None, input_tokens: int | None, output_tokens: int | None) -> None:
        if model:
            self.otel.set_attribute("mao.model", model)
        if input_tokens is not None:  # unknown stays absent (never 0)
            self.otel.set_attribute("mao.input_tokens", int(input_tokens))
        if output_tokens is not None:
            self.otel.set_attribute("mao.output_tokens", int(output_tokens))

    def fail(self, error_type: str, message: str = "") -> None:
        self.otel.set_attribute("mao.error_type", error_type)
        self.otel.set_status(Status(StatusCode.ERROR, redact(message)[:500]))

    def event(self, name: str, **attrs: Any) -> None:
        self.otel.add_event(name, {k: (v if isinstance(v, (str, int, float, bool)) else _json(v))
                                   for k, v in redact(attrs).items()})

    @property
    def context(self):
        return self.otel.get_span_context()


@contextmanager
def span(kind: str, agent_id: str | None, operation: str, *, input: Any = None, links: Sequence[Any] = (),
         attributes: dict[str, Any] | None = None, parent: Any = None) -> Iterator[SpanHandle]:
    attrs = {"mao.span_kind": kind, "mao.operation": operation, "mao.schema_version": SCHEMA_VERSION}
    if agent_id:
        attrs["mao.agent_id"] = agent_id
    if input is not None:
        attrs["mao.input_json"] = _json(input)
    for k, v in (attributes or {}).items():
        attrs[k if k.startswith("mao.") else f"mao.{k}"] = v
    ctx = trace.set_span_in_context(parent) if parent is not None else None
    with _tracer().start_as_current_span(operation, context=ctx, attributes=attrs,
                                         links=[Link(c) for c in links], record_exception=False,
                                         set_status_on_exception=False) as s:
        h = SpanHandle(s)
        try:
            yield h
        except BaseException as exc:
            h.fail(type(exc).__name__, str(exc))
            raise


def run(task_id: str, **kw: Any):
    return span("run", "orchestrator", "run", attributes={"task_id": task_id}, **kw)


def agent(agent_id: str, operation: str, **kw: Any):
    return span("agent", agent_id, operation, **kw)


def tool(agent_id: str, name: str, **kw: Any):
    return span("tool", agent_id, name, **kw)


def llm(agent_id: str, purpose: str, *, model: str | None = None, **kw: Any):
    kw.setdefault("attributes", {})
    if model:
        kw["attributes"]["model"] = model
    return span("llm", agent_id, purpose if purpose.startswith("llm:") else f"llm:{purpose}", **kw)


@dataclass
class MessageRef:
    message_id: str
    sender: str
    receiver: str
    message_type: str
    send_context: Any


@contextmanager
def send(sender: str, receiver: str, message_type: str, payload: Any = None) -> Iterator[MessageRef]:
    """An explicit agent-to-agent message (a real communication edge, not inferred from timing)."""
    mid = str(uuid.uuid4())
    with span("message.send", sender, f"send:{message_type}", input={"receiver": receiver, "message_type": message_type},
              attributes={"message_id": mid, "receiver_agent_id": receiver, "message_type": message_type}) as s:
        if payload is not None:
            s.set_output(payload)
        yield MessageRef(mid, sender, receiver, message_type, s.context)


@contextmanager
def receive(receiver: str, ref: MessageRef) -> Iterator[SpanHandle]:
    with span("message.receive", receiver, f"receive:{ref.message_type}", links=[ref.send_context],
              attributes={"message_id": ref.message_id, "sender_agent_id": ref.sender}) as s:
        yield s
