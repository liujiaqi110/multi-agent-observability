"""OpenAI Agents SDK integration (verified against openai-agents 0.26.0): a ``TracingProcessor`` that mirrors the
SDK's own spans into OpenTelemetry spans following the MAO schema.

    from agents import add_trace_processor
    from mao_sdk.integrations.openai_agents import MaoTracingProcessor
    add_trace_processor(MaoTracingProcessor())

Mapping: trace -> run span; AgentSpanData -> agent; FunctionSpanData -> tool (owned by the enclosing agent);
GenerationSpanData / ResponseSpanData -> llm (usage when reported); HandoffSpanData -> message.send from
``from_agent`` to ``to_agent`` (an explicit handoff edge reported by the SDK, not inferred from timing). Parents come
from the SDK's ``parent_id``; nothing is inferred when it is missing.
"""

from __future__ import annotations

import threading
import uuid
from typing import Any

from agents.tracing import TracingProcessor
from opentelemetry import trace
from opentelemetry.trace import Link, Status, StatusCode

from .. import client
from ..client import _json


class MaoTracingProcessor(TracingProcessor):
    def __init__(self) -> None:
        self._otel: dict[str, Any] = {}
        self._agent_of: dict[str, str] = {}
        self._handoffs: dict[tuple[str, str], tuple[str, Any, str]] = {}  # (trace, to_agent) -> send side
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- traces
    def on_trace_start(self, t) -> None:
        s = client._tracer().start_span("run", attributes={"mao.span_kind": "run", "mao.agent_id": "orchestrator",
                                                           "mao.operation": "run", "mao.task_id": getattr(t, "name", ""),
                                                           "mao.schema_version": client.SCHEMA_VERSION,
                                                           "mao.framework": "openai-agents"})
        with self._lock:
            self._otel[t.trace_id] = s

    def on_trace_end(self, t) -> None:
        with self._lock:
            s = self._otel.pop(t.trace_id, None)
        if s is not None:
            s.end()

    # ----------------------------------------------------------------- spans
    def _parent(self, sp) -> Any:
        return self._otel.get(sp.parent_id) or self._otel.get(sp.trace_id)

    def on_span_start(self, sp) -> None:
        d = sp.span_data
        kind_name = getattr(d, "type", "")
        with self._lock:
            parent = self._parent(sp)
            parent_agent = self._agent_of.get(sp.parent_id or "") or "orchestrator"
        attrs: dict[str, Any] = {"mao.schema_version": client.SCHEMA_VERSION, "mao.framework": "openai-agents"}
        if kind_name == "agent":
            name = d.name
            attrs.update({"mao.span_kind": "agent", "mao.agent_id": name, "mao.operation": "run_agent"})
            op_name = f"agent:{name}"
        elif kind_name == "function":
            attrs.update({"mao.span_kind": "tool", "mao.agent_id": parent_agent, "mao.operation": d.name})
            op_name = f"tool:{d.name}"
        elif kind_name in ("generation", "response"):
            attrs.update({"mao.span_kind": "llm", "mao.agent_id": parent_agent, "mao.operation": "llm:generate"})
            op_name = "llm:generate"
        elif kind_name == "handoff":
            # the SDK fills to_agent only when the handoff span ends: receiver is set in on_span_end
            attrs.update({"mao.span_kind": "message.send", "mao.agent_id": d.from_agent or parent_agent,
                          "mao.operation": "send:handoff", "mao.message_type": "handoff",
                          "mao.message_id": str(uuid.uuid4())})
            op_name = "send:handoff"
        else:
            attrs.update({"mao.span_kind": "internal", "mao.agent_id": parent_agent, "mao.operation": kind_name or "span"})
            op_name = kind_name or "span"
        ctx = trace.set_span_in_context(parent) if parent is not None else None
        s = client._tracer().start_span(op_name, context=ctx, attributes=attrs)
        with self._lock:
            self._otel[sp.span_id] = s
            self._agent_of[sp.span_id] = attrs["mao.agent_id"] if kind_name == "agent" else parent_agent
            pending = self._handoffs.pop((sp.trace_id, d.name), None) if kind_name == "agent" else None
        if pending is not None:
            # the SDK recorded a handoff to this agent: emit the explicit receive side, linked to the send span
            mid, send_ctx, sender = pending
            r = client._tracer().start_span("receive:handoff", context=trace.set_span_in_context(s),
                                            links=[Link(send_ctx)],
                                            attributes={"mao.span_kind": "message.receive", "mao.agent_id": d.name,
                                                        "mao.operation": "receive:handoff", "mao.message_id": mid,
                                                        "mao.sender_agent_id": sender,
                                                        "mao.schema_version": client.SCHEMA_VERSION,
                                                        "mao.framework": "openai-agents"})
            r.end()

    def on_span_end(self, sp) -> None:
        with self._lock:
            s = self._otel.pop(sp.span_id, None)
            self._agent_of.pop(sp.span_id, None)
        if s is None:
            return
        d = sp.span_data
        kind_name = getattr(d, "type", "")
        try:
            if kind_name == "function":
                s.set_attribute("mao.input_json", _json(d.input))
                s.set_attribute("mao.output_json", _json(d.output))
            elif kind_name == "generation":
                if d.model:
                    s.set_attribute("mao.model", str(d.model))
                usage = d.usage or {}
                if usage.get("input_tokens") is not None:
                    s.set_attribute("mao.input_tokens", int(usage["input_tokens"]))
                if usage.get("output_tokens") is not None:
                    s.set_attribute("mao.output_tokens", int(usage["output_tokens"]))
                s.set_attribute("mao.output_json", _json(d.output))
            elif kind_name == "handoff":
                to = d.to_agent or "unknown"
                s.set_attribute("mao.receiver_agent_id", to)
                if d.to_agent:
                    with self._lock:
                        self._handoffs[(sp.trace_id, d.to_agent)] = (
                            s.attributes.get("mao.message_id"), s.get_span_context(), d.from_agent or "")
            if sp.error:
                err = sp.error if isinstance(sp.error, dict) else {"message": str(sp.error)}
                s.set_attribute("mao.error_type", str(err.get("message", "Error"))[:120])
                s.set_status(Status(StatusCode.ERROR, str(err.get("data") or err.get("message"))[:300]))
        finally:
            s.end()

    def shutdown(self) -> None:
        client.shutdown()

    def force_flush(self) -> None:
        tp = client._state.get("provider")
        if tp is not None:
            tp.force_flush()
