"""Real-model smoke tests. Skipped by default (pytest -m real_model to run).

Requires DEEPSEEK_API_KEY. Results are recorded separately from mock results and are
never counted as part of the default (offline) suite.
"""

from __future__ import annotations

import pytest

from agent_observability.config import Settings
from agent_observability.evaluation.engine import evaluate_trace
from agent_observability.evaluation.judge import PlanQualityJudge
from agent_observability.providers import make_provider
from agent_observability.runtime.contracts import TaskInput
from agent_observability.runtime.runner import RunOptions, run_task
from agent_observability.telemetry.validation import validate_trace
from tests.conftest import NORMAL_REQUEST

pytestmark = pytest.mark.real_model


@pytest.fixture()
def deepseek():
    s = Settings.from_env()
    if not s.deepseek_api_key:
        pytest.skip("DEEPSEEK_API_KEY not configured")
    return make_provider(s, "deepseek")


async def test_deepseek_end_to_end(ctx, deepseek):
    res = await run_task(ctx.tel, ctx.store, TaskInput(task_id="real-1", request=NORMAL_REQUEST),
                         RunOptions(provider=deepseek))
    assert validate_trace(ctx.store, res.trace_id)["valid"]
    llm = [s for s in ctx.store.get_spans(res.trace_id) if s["span_kind"] == "llm"]
    assert llm and all(s["input_tokens"] is not None and s["output_tokens"] is not None for s in llm)
    assert res.result.outcome == "plan", res.result
    c = res.result.constraints
    assert (c.origin, c.destination, c.days, c.travelers, int(c.budget)) == ("Shanghai", "Kyoto", 4, 2, 3000)
    ev = await evaluate_trace(ctx.store, res.trace_id, None, judges=[PlanQualityJudge(deepseek)])
    judge = next(r for r in ev["results"] if r["metric"] == "plan_quality_judge")
    assert judge["judge"]["parse_status"] in ("ok", "ok_extracted")
    assert judge["judge"]["self_evaluation"] is False or judge["judge"]["model"]  # recorded either way


@pytest.fixture()
def ollama():
    import httpx

    s = Settings.from_env()
    try:
        tags = httpx.get(f"{s.ollama_base_url}/api/tags", timeout=5).json()
    except Exception:  # noqa: BLE001
        pytest.skip("Ollama not reachable")
    if not any(m.get("name") == s.ollama_model for m in tags.get("models", [])):
        pytest.skip(f"Ollama model {s.ollama_model} not pulled")
    return make_provider(s, "ollama")


async def test_ollama_end_to_end_travel_and_rag(ctx, ollama):
    from agent_observability.scenarios import rag

    res = await run_task(ctx.tel, ctx.store, TaskInput(task_id="ol-1", request=NORMAL_REQUEST), RunOptions(provider=ollama))
    assert validate_trace(ctx.store, res.trace_id)["valid"]
    llm = [s for s in ctx.store.get_spans(res.trace_id) if s["span_kind"] == "llm"]
    assert llm and all(s["model"].startswith("qwen2.5:7b@") and s["input_tokens"] for s in llm)
    assert res.result.outcome == "plan", res.result
    c = list(rag.kb()["companies"].values())[50]
    res2 = await run_task(ctx.tel, ctx.store, TaskInput(task_id="ol-2", workflow="rag",
                                                        request=f"When was {c['name']} founded and how many employees does it have?"),
                          RunOptions(provider=ollama))
    assert validate_trace(ctx.store, res2.trace_id)["valid"]
    assert res2.result.outcome == "answered" and res2.result.artifact["founded"] == c["founded"]
    print("ollama outcomes:", res.result.outcome, res.result.reason, "|", res2.result.outcome, res2.result.artifact)
