"""Offline contract test of the LangGraph adapter (real langgraph/langchain-core, fake chat model, in-memory OTel
exporter). The real-model runs of both frameworks are in experiments/v1.5/framework_e2e.py (local Ollama)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TypedDict

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk" / "python"))
pytest.importorskip("langgraph")


def test_langgraph_callback_mapping_normal_and_failing():
    import mao_sdk
    from langchain_core.language_models.fake_chat_models import FakeListChatModel
    from langchain_core.tools import tool
    from langgraph.graph import END, START, StateGraph
    from mao_sdk import client
    from mao_sdk.integrations.langchain import MaoCallbackHandler
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    mem = InMemorySpanExporter()
    tp = TracerProvider()
    tp.add_span_processor(SimpleSpanProcessor(mem))
    client._state.update(provider=tp, tracer=tp.get_tracer("t"), exporter=None)
    llm = FakeListChatModel(responses=["apple", "durian"])

    @tool
    def lookup(item: str) -> str:
        """price"""
        if item != "apple":
            raise ValueError("unknown item")
        return "3"

    class S(TypedDict, total=False):
        q: str
        item: str
        price: str

    def extract(state, config):
        return {"item": llm.invoke(state["q"], config=config).content}

    def price(state, config):
        return {"price": lookup.invoke({"item": state["item"]}, config=config)}

    g = StateGraph(S)
    g.add_node("extract", extract)
    g.add_node("price", price)
    g.add_edge(START, "extract")
    g.add_edge("extract", "price")
    g.add_edge("price", END)
    app = g.compile()
    assert app.invoke({"q": "x"}, config={"callbacks": [MaoCallbackHandler("ok")]})["price"] == "3"
    ok_spans = mem.get_finished_spans()
    mem.clear()
    with pytest.raises(ValueError):
        app.invoke({"q": "y"}, config={"callbacks": [MaoCallbackHandler("bad")]})
    bad_spans = mem.get_finished_spans()

    def kinds(spans):
        return sorted(s.attributes.get("mao.span_kind") for s in spans if s.attributes.get("mao.span_kind") != "internal")

    assert kinds(ok_spans) == ["agent", "agent", "llm", "run", "tool"]
    by = {s.attributes["mao.span_kind"]: s for s in ok_spans if s.attributes.get("mao.span_kind") != "internal"}
    run = by["run"]
    agents = [s for s in ok_spans if s.attributes.get("mao.span_kind") == "agent"]
    assert {a.attributes["mao.agent_id"] for a in agents} == {"extract", "price"}
    assert all(a.parent is not None and a.parent.trace_id == run.context.trace_id for a in agents)
    tool_span = by["tool"]
    assert tool_span.attributes["mao.agent_id"] == "price"  # owned by the enclosing LangGraph node
    errs = [s for s in bad_spans if s.status.status_code.name == "ERROR"]
    assert {s.attributes.get("mao.span_kind") for s in errs} >= {"tool", "agent", "run"}
    assert all(s.attributes.get("mao.error_type") == "ValueError" for s in errs)
    tp.shutdown()
    mao_sdk.client._state.update(provider=None, tracer=None, exporter=None)
