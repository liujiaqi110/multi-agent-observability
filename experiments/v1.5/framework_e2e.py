"""Real external-framework E2E (local Ollama qwen2.5:7b via its OpenAI-compatible endpoint; no paid API).

LangGraph (tenant acme) and OpenAI Agents SDK (tenant beta), one normal and one failing task each, exported with
mao-sdk over OTLP/HTTP to a live platform server; then ingest, query, evaluation and tenant isolation are checked
through the API. Writes experiments/v1.5/logs/framework_e2e.json.

    PYTHONPATH=src python experiments/v1.5/framework_e2e.py
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
import time
from pathlib import Path
from typing import TypedDict

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "sdk" / "python"))

import mao_sdk  # noqa: E402

from agent_observability.api.app import create_app  # noqa: E402
from agent_observability.config import Settings  # noqa: E402
from agent_observability.context import build_context  # noqa: E402
from agent_observability.security.identity import IdentityStore  # noqa: E402

OLLAMA = "http://127.0.0.1:11434/v1"
MODEL = "qwen2.5:7b"
OUT = ROOT / "experiments" / "v1.5" / "logs"


def platform():
    db = OUT / "framework_e2e.db"
    for p in (db, OUT / "framework_e2e_gt.db"):
        if p.exists():
            p.unlink()
    ctx = build_context(Settings(db_url=f"sqlite:///{db.as_posix()}",
                                 ground_truth_db_url=f"sqlite:///{(OUT / 'framework_e2e_gt.db').as_posix()}",
                                 auth_mode="token", inprocess_worker=False))
    idn = IdentityStore(ctx.store)
    toks = {}
    for t in ("acme", "beta"):
        idn.create_tenant(t)
        sa = idn.create_principal("service_account", f"{t}-agents", home_tenant_id=t)
        idn.bind(sa["id"], t, "service_account", None)
        toks[t] = idn.issue_token(sa["id"], t)[0]
        ev = idn.create_principal("service_account", f"{t}-eval", home_tenant_id=t)
        idn.bind(ev["id"], t, "evaluator", None)
        toks[t + ":eval"] = idn.issue_token(ev["id"], t)[0]
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(create_app(ctx), host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.05)
    return ctx, f"http://127.0.0.1:{port}", toks, srv


# ------------------------------------------------------------------ LangGraph
def run_langgraph(url: str, token: str) -> list[dict]:
    from langchain_core.tools import tool
    from langchain_openai import ChatOpenAI
    from langgraph.graph import END, START, StateGraph
    from mao_sdk.integrations.langchain import MaoCallbackHandler
    from opentelemetry.sdk.trace import TracerProvider

    mao_sdk.configure(url, token, service="langgraph-shop", provider=TracerProvider(), schedule_delay_ms=100)
    llm = ChatOpenAI(model=MODEL, base_url=OLLAMA, api_key="ollama", temperature=0, timeout=180)
    prices = {"apple": 3, "pear": 5, "banana": 2}

    @tool
    def lookup_price(item: str) -> str:
        """Price in USD of one fruit."""
        if item not in prices:
            raise ValueError(f"unknown item {item!r}")
        return str(prices[item])

    class S(TypedDict, total=False):
        question: str
        item: str
        price: str
        answer: str

    def extract(state: S, config) -> S:
        r = llm.invoke(f"Extract the single fruit named in this question: {state['question']}\n"
                       f"Reply with only that fruit in lowercase singular.", config=config)
        return {"item": r.content.strip().lower().strip(".")}

    def price(state: S, config) -> S:
        return {"price": lookup_price.invoke({"item": state["item"]}, config=config)}

    def answer(state: S, config) -> S:
        r = llm.invoke(f"The price of one {state['item']} is {state['price']} USD. Answer the question "
                       f"'{state['question']}' in one short sentence.", config=config)
        return {"answer": r.content}

    g = StateGraph(S)
    for n, f in (("extract", extract), ("price", price), ("answer", answer)):
        g.add_node(n, f)
    g.add_edge(START, "extract")
    g.add_edge("extract", "price")
    g.add_edge("price", "answer")
    g.add_edge("answer", END)
    app = g.compile()
    out = []
    for name, q in (("normal", "How much does an apple cost?"), ("failing", "How much does a durian cost?")):
        t0 = time.perf_counter()
        try:
            res = app.invoke({"question": q}, config={"callbacks": [MaoCallbackHandler(task_id=f"lg-{name}")]})
            out.append({"task": name, "ok": True, "answer": res.get("answer"), "s": time.perf_counter() - t0})
        except Exception as exc:  # the failing task is expected to raise from the tool
            out.append({"task": name, "ok": False, "error": f"{type(exc).__name__}: {exc}", "s": time.perf_counter() - t0})
    mao_sdk.shutdown()
    return out + [{"sdk_stats": mao_sdk.stats()}]


# -------------------------------------------------------------- OpenAI Agents
def run_openai_agents(url: str, token: str) -> list[dict]:
    from agents import Agent, OpenAIChatCompletionsModel, Runner, function_tool, set_trace_processors
    from mao_sdk.integrations.openai_agents import MaoTracingProcessor
    from openai import AsyncOpenAI
    from opentelemetry.sdk.trace import TracerProvider

    mao_sdk.configure(url, token, service="agents-desk", provider=TracerProvider(), schedule_delay_ms=100)
    set_trace_processors([MaoTracingProcessor()])  # replaces the default exporter: nothing is sent to OpenAI
    model = OpenAIChatCompletionsModel(model=MODEL, openai_client=AsyncOpenAI(base_url=OLLAMA, api_key="ollama"))

    @function_tool
    def add(a: int, b: int) -> int:
        """Add two integers."""
        return a + b

    @function_tool
    def inventory(sku: str) -> str:
        """Stock level for a SKU."""
        raise RuntimeError("inventory service unavailable")

    math_agent = Agent(name="math_agent", instructions="Use the add tool to compute sums. Reply with the number only.",
                       tools=[add], model=model)
    triage = Agent(name="triage", instructions="You route questions. Hand off every arithmetic question to math_agent.",
                   handoffs=[math_agent], model=model)
    stock = Agent(name="stock_agent", instructions="Always call the inventory tool with the SKU from the request, then "
                                                   "report the stock level.", tools=[inventory], model=model)
    out = []

    async def go():
        for name, agent, q in (("normal", triage, "What is 17 + 25?"), ("failing", stock, "Check stock for SKU-123.")):
            t0 = time.perf_counter()
            try:
                r = await Runner.run(agent, q, max_turns=4)
                out.append({"task": name, "ok": True, "answer": str(r.final_output)[:200], "s": time.perf_counter() - t0})
            except Exception as exc:
                out.append({"task": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:300],
                            "s": time.perf_counter() - t0})

    asyncio.run(go())
    mao_sdk.shutdown()
    return out + [{"sdk_stats": mao_sdk.stats()}]


def check(url: str, toks: dict) -> dict:
    rep: dict = {}
    with httpx.Client(base_url=url, timeout=60) as c:
        for t in ("acme", "beta"):
            h = {"authorization": f"Bearer {toks[t + ':eval']}"}
            items = c.get("/api/traces", headers=h).json()["items"]
            rep[t] = []
            for it in items:
                full = c.get(f"/api/traces/{it['trace_id']}", headers=h).json()
                ev = c.post(f"/api/traces/{it['trace_id']}/evaluate", json={}, headers=h).json()
                topo = c.get(f"/api/traces/{it['trace_id']}/topology", headers=h).json()
                other = "beta" if t == "acme" else "acme"
                cross = c.get(f"/api/traces/{it['trace_id']}",
                              headers={"authorization": f"Bearer {toks[other + ':eval']}"}).status_code
                rep[t].append({
                    "trace_id": it["trace_id"], "task": next((s["attributes"].get("task_id") for s in full["spans"]
                                                               if s["span_kind"] == "run"), None),
                    "framework": next((s["attributes"].get("framework") for s in full["spans"]
                                       if s["attributes"].get("framework")), None),
                    "n_spans": len(full["spans"]),
                    "kinds": sorted({s["span_kind"] for s in full["spans"]}),
                    "agents": sorted({s["agent_id"] for s in full["spans"] if s["agent_id"]}),
                    "error_spans": [(s["operation"], s["error_type"]) for s in full["spans"] if s["status"] == "error"],
                    "llm_tokens": [(s["input_tokens"], s["output_tokens"]) for s in full["spans"] if s["span_kind"] == "llm"],
                    "messages": [(m["sender_agent_id"], m["receiver_agent_id"], bool(m["receive_span_id"]))
                                 for m in full["messages"]],
                    "validation_valid": full["validation"]["valid"],
                    "evaluation": {r["metric"]: r["verdict"] for r in ev["results"]},
                    "topology_edges": [(e["source"], e["target"]) for e in topo["message_edges"]],
                    "cross_tenant_status": cross,
                })
    return rep


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    ctx, url, toks, srv = platform()
    rep = {"model": MODEL, "ollama": OLLAMA, "versions": {}}
    import agents
    import langgraph
    rep["versions"] = {"openai-agents": getattr(agents, "__version__", "0.26.0 (pip)"),
                       "langgraph": getattr(langgraph, "__version__", "1.2.24 (pip)"), "mao_sdk": mao_sdk.__version__}
    rep["langgraph_runs"] = run_langgraph(url, toks["acme"])
    rep["openai_agents_runs"] = run_openai_agents(url, toks["beta"])
    time.sleep(1)
    rep["platform"] = check(url, toks)
    srv.should_exit = True
    (OUT / "framework_e2e.json").write_text(json.dumps(rep, indent=1, default=str), encoding="utf-8")
    print(json.dumps(rep, indent=1, default=str)[:6000])


if __name__ == "__main__":
    main()
