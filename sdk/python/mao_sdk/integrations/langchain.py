"""LangChain / LangGraph integration (verified against langchain-core 1.8.5 / langgraph 1.2.24): a callback handler
that mirrors runs into OpenTelemetry spans following the MAO schema.

    from mao_sdk.integrations.langchain import MaoCallbackHandler
    graph.invoke(state, config={"callbacks": [MaoCallbackHandler(task_id="t-1")]})

Mapping: the outermost chain run -> run span; LangGraph node runs (``metadata.langgraph_node``) -> agent spans
(agent id = node name); chat-model / LLM runs -> llm spans (token usage when the model reports it); tool runs -> tool
spans. Parents follow LangChain's ``parent_run_id``; consecutive LangGraph nodes are NOT turned into message edges
(LangGraph passes shared state, not messages; no causality is inferred from execution order).
"""

from __future__ import annotations

import threading
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from .. import client
from ..client import _json


class MaoCallbackHandler(BaseCallbackHandler):
    raise_error = False  # never break the application because of observability

    def __init__(self, task_id: str = "langgraph-run") -> None:
        self.task_id = task_id
        self._spans: dict[UUID, Any] = {}
        self._agent: dict[UUID, str] = {}
        self._lock = threading.Lock()

    def _start(self, run_id: UUID, parent_run_id: UUID | None, name: str, attrs: dict[str, Any]) -> None:
        with self._lock:
            parent = self._spans.get(parent_run_id) if parent_run_id else None
        attrs = {"mao.schema_version": client.SCHEMA_VERSION, "mao.framework": "langgraph", **attrs}
        ctx = trace.set_span_in_context(parent) if parent is not None else None
        s = client._tracer().start_span(name, context=ctx, attributes=attrs)
        with self._lock:
            self._spans[run_id] = s

    def _agent_for(self, parent_run_id: UUID | None) -> str:
        with self._lock:
            return self._agent.get(parent_run_id, "orchestrator") if parent_run_id else "orchestrator"

    def _end(self, run_id: UUID, output: Any = None, error: BaseException | None = None) -> None:
        with self._lock:
            s = self._spans.pop(run_id, None)
            self._agent.pop(run_id, None)
        if s is None:
            return
        if output is not None:
            s.set_attribute("mao.output_json", _json(output))
        if error is not None:
            s.set_attribute("mao.error_type", type(error).__name__)
            s.set_status(Status(StatusCode.ERROR, str(error)[:300]))
        s.end()

    # ---------------------------------------------------------------- chains
    def on_chain_start(self, serialized, inputs, *, run_id, parent_run_id=None, metadata=None, **kw):
        node = (metadata or {}).get("langgraph_node")
        if parent_run_id is None:
            self._start(run_id, None, "run", {"mao.span_kind": "run", "mao.agent_id": "orchestrator",
                                              "mao.operation": "run", "mao.task_id": self.task_id,
                                              "mao.input_json": _json(inputs)})
            agent = "orchestrator"
        elif node and node not in ("__start__", "__end__"):
            self._start(run_id, parent_run_id, f"agent:{node}", {"mao.span_kind": "agent", "mao.agent_id": node,
                                                                 "mao.operation": str(node),
                                                                 "mao.input_json": _json(inputs)})
            agent = str(node)
        else:
            agent = self._agent_for(parent_run_id)
            self._start(run_id, parent_run_id, (kw.get("name") or "chain"), {
                "mao.span_kind": "internal", "mao.agent_id": agent, "mao.operation": str(kw.get("name") or "chain")})
        with self._lock:
            self._agent[run_id] = agent

    def on_chain_end(self, outputs, *, run_id, **kw):
        self._end(run_id, outputs)

    def on_chain_error(self, error, *, run_id, **kw):
        self._end(run_id, error=error)

    # ------------------------------------------------------------------ llms
    def on_chat_model_start(self, serialized, messages, *, run_id, parent_run_id=None, **kw):
        agent = self._agent_for(parent_run_id)
        model = ((kw.get("invocation_params") or {}).get("model") or (kw.get("metadata") or {}).get("ls_model_name"))
        attrs = {"mao.span_kind": "llm", "mao.agent_id": agent, "mao.operation": f"llm:{agent}",
                 "mao.input_json": _json([[getattr(m, "content", str(m)) for m in batch] for batch in messages])}
        if model:
            attrs["mao.model"] = str(model)
        self._start(run_id, parent_run_id, f"llm:{agent}", attrs)
        with self._lock:
            self._agent[run_id] = agent

    def on_llm_start(self, serialized, prompts, *, run_id, parent_run_id=None, **kw):
        agent = self._agent_for(parent_run_id)
        self._start(run_id, parent_run_id, f"llm:{agent}", {"mao.span_kind": "llm", "mao.agent_id": agent,
                                                            "mao.operation": f"llm:{agent}", "mao.input_json": _json(prompts)})

    def on_llm_end(self, response, *, run_id, **kw):
        with self._lock:
            s = self._spans.get(run_id)
        if s is not None:
            usage = (getattr(response, "llm_output", None) or {}).get("token_usage") or {}
            gens = getattr(response, "generations", None) or []
            msg = getattr(gens[0][0], "message", None) if gens and gens[0] else None
            um = getattr(msg, "usage_metadata", None) or {}
            it = um.get("input_tokens", usage.get("prompt_tokens"))
            ot = um.get("output_tokens", usage.get("completion_tokens"))
            if it is not None:
                s.set_attribute("mao.input_tokens", int(it))
            if ot is not None:
                s.set_attribute("mao.output_tokens", int(ot))
            text = getattr(gens[0][0], "text", None) if gens and gens[0] else None
            self._end(run_id, {"text": text})
            return
        self._end(run_id)

    def on_llm_error(self, error, *, run_id, **kw):
        self._end(run_id, error=error)

    # ----------------------------------------------------------------- tools
    def on_tool_start(self, serialized, input_str, *, run_id, parent_run_id=None, **kw):
        agent = self._agent_for(parent_run_id)
        name = (serialized or {}).get("name") or kw.get("name") or "tool"
        self._start(run_id, parent_run_id, f"tool:{name}", {"mao.span_kind": "tool", "mao.agent_id": agent,
                                                            "mao.operation": str(name), "mao.input_json": _json(input_str)})

    def on_tool_end(self, output, *, run_id, **kw):
        self._end(run_id, getattr(output, "content", output))

    def on_tool_error(self, error, *, run_id, **kw):
        self._end(run_id, error=error)
