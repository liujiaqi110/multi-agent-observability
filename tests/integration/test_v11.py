"""v1.1: regression tests for the independent-review findings (IR-xxx) and new features."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient

from agent_observability.api.app import create_app
from agent_observability.attribution.methods import TraceData
from agent_observability.attribution.semantic import SemanticConfig, semantic_graph
from agent_observability.benchmark import datasets_v2
from agent_observability.benchmark.audit_v2 import run_audit_v2, transitive_imports
from agent_observability.benchmark.gate import compare_runs
from agent_observability.benchmark.runner_v2 import run_v2
from agent_observability.benchmark.scoring import score_attribution
from agent_observability.benchmark.stats import wilson_ci
from agent_observability.config import Settings
from agent_observability.context import build_context
from agent_observability.evaluation.engine import TraceBundle, evaluate_trace, retry_policy
from agent_observability.fault_injection.injector import FaultInjector, FaultSpec
from agent_observability.replay.engine import counterfactual, recorded_replay
from agent_observability.runtime.contracts import TaskInput
from agent_observability.runtime.orchestrator import RuntimeConfig
from agent_observability.runtime.runner import RunOptions, run_task
from agent_observability.scenarios import rag
from agent_observability.telemetry.validation import validate_trace
from agent_observability.tools.executor import EnvironmentNoise, IdempotencyConflict
from tests.conftest import NORMAL_REQUEST

DEV2, FAULTS2 = datasets_v2.load("dev2")


def spec(**kw):
    return FaultSpec.from_dict({"fault_id": "f1", **kw})


async def run(ctx, mock, request=NORMAL_REQUEST, workflow="travel", specs=(), cfg=None, task_id="t", noise=None, seed=1):
    inj = FaultInjector(list(specs), seed=seed, gt_store=ctx.gt_store) if specs else None
    return await run_task(ctx.tel, ctx.store, TaskInput(task_id=task_id, request=request, workflow=workflow),
                          RunOptions(provider=mock, interceptor=inj, config=cfg or RuntimeConfig(), noise=noise, seed=seed))


# ----------------------------------------------------------------------------- scenarios
@pytest.mark.parametrize("sample", [s for s in DEV2 if FAULTS2[s["sample_id"]]["stratum"] == "clean"],
                         ids=lambda s: s["sample_id"])
async def test_clean_dev2_tasks_succeed_with_valid_traces(ctx, mock, sample):
    res = await run(ctx, mock, sample["request"], sample["workflow"], task_id=sample["task_id"])
    assert validate_trace(ctx.store, res.trace_id)["valid"]
    ev = await evaluate_trace(ctx.store, res.trace_id, sample["expected"])
    v = {r["metric"]: r["verdict"] for r in ev["results"]}
    assert v["task_success"] == "pass", (sample["sample_id"], res.result)
    assert v["termination"] == "pass" and v["handoff_compliance"] in ("pass", "not_applicable")


async def test_new_workflows_have_distinct_roles(ctx, mock):
    c = list(rag.kb()["companies"].values())[0]
    res = await run(ctx, mock, f"When was {c['name']} founded and where is it headquartered?", "rag")
    agents = {s["agent_id"] for s in ctx.store.get_spans(res.trace_id) if s["span_kind"] == "agent"}
    assert agents == {"supervisor", "planner", "retriever", "synthesizer", "verifier"}
    assert ctx.store.get_trace(res.trace_id)["workflow"] == "rag"


# --------------------------------------------------------------------------- IR fixes
async def test_ir002_injected_invalid_args_are_recorded(ctx, mock):
    res = await run(ctx, mock, specs=[spec(fault_type="invalid_args", target_agent="budget", target="calc_budget")])
    first = next(s for s in ctx.store.get_spans(res.trace_id) if s["call_key"] == "budget/calc_budget#1")
    assert first["input"]["nights"] == -1 and first["error_type"] == "ToolArgumentError"


async def test_ir001_counterfactual_respects_persistent_environment(ctx, mock):
    s = spec(fault_type="tool_error", target_agent="researcher", target="search_hotels", persistent=True)
    res = await run(ctx, mock, specs=[s])
    first = next(x for x in ctx.store.get_spans(res.trace_id) if x["call_key"] == "researcher/search_hotels#1")
    no_env = await counterfactual(ctx.tel, ctx.store, res.trace_id, first["span_id"], mock, persist=False)
    env = FaultInjector([s], seed=1, gt_store=None)
    with_env = await counterfactual(ctx.tel, ctx.store, res.trace_id, first["span_id"], mock, persist=False,
                                    environment=env)
    assert no_env["symptoms_resolved"] is True  # transient assumption
    assert with_env["symptoms_resolved"] is False and with_env["after"]["status"] == "failed"


async def test_ir003_iterations_bound_observed_from_trace(ctx, mock):
    s = spec(fault_type="corrupt_message", target_agent="budget", target="plan_request", persistent=True)
    res = await run(ctx, mock, specs=[s], cfg=RuntimeConfig(max_iterations=2))
    assert res.result.reason == "max_iterations_exceeded" and res.result.iterations == 2
    b = TraceBundle.load(ctx.store, res.trace_id)
    from agent_observability.evaluation.engine import termination
    assert termination(b, None).evidence["checks"]["iterations_bounded"] is True
    # tamper: claim more iterations were observed than allowed -> detected
    b.events.append({"event_type": "checkpoint", "attributes": {"iteration": 9}})
    assert termination(b, None).evidence["checks"]["iterations_bounded"] is False


async def test_ir004_no_identical_recalculation_without_paid_attractions(ctx, mock):
    req = ("Plan a 2-day trip from London to Rome for 4 travelers with a total budget of 300 USD. "
           "Interests: nature. Hotel at least 5 stars.")
    res = await run(ctx, mock, req)
    calcs = [s for s in ctx.store.get_spans(res.trace_id) if s["operation"] == "calc_budget"]
    assert len({json.dumps(s["input"], sort_keys=True) for s in calcs}) == len(calcs)


def test_ir007_gate_pairs_by_task_not_seed():
    def rec(i, seed, ok):
        return {"sample_id": f"s{i}", "seed": seed, "duration_ms": 1.0, "cost": None,
                "metrics": {"task_success": {"verdict": "pass" if ok else "fail"}}, "attribution": {}}
    base = {"id": "a", "dataset_version": "v", "config": {"seeds": [1, 2, 3]},
            "samples": [rec(i, s, i >= 2) for i in range(7) for s in (1, 2, 3)]}
    cand = {"id": "b", "dataset_version": "v", "config": {"seeds": [1, 2, 3]},
            "samples": [rec(i, s, True) for i in range(7) for s in (1, 2, 3)]}
    g = {"min_paired_samples": 20, "metrics": [{"metric": "task_success", "role": "non_target", "max_regression": 0.05}]}
    res = compare_runs(base, cand, g)
    assert res["paired_tasks"] == 7 and res["fatal"]  # 7 tasks < 20, seeds do not count
    assert "task_success" not in res["claims"]


def test_ir008_wilson_interval_is_not_degenerate():
    ci = wilson_ci([1.0] * 24)
    assert ci["mean"] == 1.0 and 0.85 < ci["lo"] < 0.87 and ci["hi"] == pytest.approx(1.0)


def test_ir012_scoring_requires_fault_verdict():
    gt = [{"fault_id": "f", "fault_type": "timeout", "injected_span_ids": ["x"], "root_span_id": "x"}]
    att = {"verdict": "unknown", "candidates": [{"span_id": "x"}]}
    sc = score_attribution(att, gt, {"x": "a"})
    assert sc["top1"] is False and sc["rank"] is None and sc["rank_lenient"] == 1


async def test_ir013_ground_truth_written_on_cancellation(ctx, mock):
    s = spec(fault_type="timeout", target_agent="researcher", target="search_hotels", params={"delay_s": 30})
    inj = FaultInjector([s], seed=1, gt_store=ctx.gt_store)
    cfg = RuntimeConfig(tool_timeout_s=60)
    task = asyncio.create_task(run_task(ctx.tel, ctx.store, TaskInput(task_id="c", request=NORMAL_REQUEST),
                                        RunOptions(provider=mock, interceptor=inj, config=cfg)))
    await asyncio.sleep(0.3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    t = ctx.store.list_traces(limit=1)[0]
    assert t["status"] == "cancelled"
    assert ctx.gt_store.get(t["trace_id"])[0]["injected_span_ids"]


async def test_ir016_idempotency_key_conflict(ctx, mock):
    from agent_observability.tools.executor import ToolExecutor
    ex = ToolExecutor(ctx.tel, ctx.store)
    ex._place_hold("t", "h1", 2, 2, "k1")
    assert ex._place_hold("t", "h1", 2, 2, "k1")["deduplicated"] is True
    with pytest.raises(IdempotencyConflict):
        ex._place_hold("t", "h1", 5, 2, "k1")


async def test_ir018_retry_with_unchanged_rejected_args_is_a_violation(ctx, mock):
    res = await run(ctx, mock, specs=[spec(fault_type="invalid_args", target_agent="budget", target="calc_budget")])
    b = TraceBundle.load(ctx.store, res.trace_id)
    assert retry_policy(b, None).verdict == "pass"  # retry used corrected args
    calcs = [s for s in b.spans if s["operation"] == "calc_budget"]
    calcs[1]["input"] = calcs[0]["input"]  # pretend the agent retried the identical rejected call
    assert retry_policy(b, None).verdict == "fail"


async def test_ir021_truncated_recording_is_a_divergence(ctx, mock):
    res = await run(ctx, mock)
    from sqlalchemy import update

    from agent_observability.storage import schema
    with ctx.store.engine.begin() as c:
        c.execute(update(schema.spans).where(schema.spans.c.trace_id == res.trace_id)
                  .where(schema.spans.c.operation == "search_hotels").values(output={"_truncated": True, "preview": "x"}))
    rr = await recorded_replay(ctx.tel, ctx.store, res.trace_id)
    assert rr["divergence"] and "truncated" in rr["divergence"]


def test_ir009_audit_v2_checks_texts_entities_and_imports():
    a = run_audit_v2()
    assert a["passed"], a["findings"]
    assert transitive_imports() == []


async def test_ir017_runner_path_leaves_no_label_markers(ctx, mock):
    row = await run_v2(ctx.store, ctx.gt_store, ctx.tel, split="dev2", provider=mock, name="t", with_cf=False, limit=12,
                       progress=False)
    for rec in row["samples"]:
        tid = rec["trace_id"]
        blob = json.dumps({"t": ctx.store.get_trace(tid), "s": ctx.store.get_spans(tid), "e": ctx.store.get_events(tid),
                           "m": ctx.store.get_messages(tid)}, default=str).lower()
        for marker in ("fault", "inject", "ground_truth", "dev2-", "stratum", "mechanism"):
            assert marker not in blob, (rec["sample_id"], marker)


# ------------------------------------------------------------------- semantic attribution
@pytest.mark.parametrize("mechanism", ["model_error|synthesizer|llm:rag_answer|scale_number",
                                       "model_error|planner|llm:rag_plan|drop_list_item",
                                       "corrupt_message|retriever|synthesize_request|drop_list_item",
                                       "wrong_fact|retriever|search_docs|scale_number"])
async def test_semantic_graph_localises_silent_rag_faults(ctx, mock, mechanism):
    m = next(x for x in datasets_v2.MECHANISMS_DEV["rag"] if datasets_v2.mechanism_id(x) == mechanism)
    c = list(rag.kb()["companies"].values())[5]
    # a question needing BOTH documents, so list-dropping mechanisms have something to drop
    q = f"When was {c['name']} founded and how many employees does it have?"
    res = await run(ctx, mock, q, "rag", specs=[FaultSpec.from_dict({**m, "fault_id": "f"})])
    gt = ctx.gt_store.get(res.trace_id)
    assert gt[0]["injected_span_ids"], "fault must trigger"
    a = semantic_graph(TraceData.load(ctx.store, res.trace_id))
    assert a.verdict == "fault" and a.candidates[0].span_id in gt[0]["injected_span_ids"], a.as_dict()["candidates"][:3]


async def test_semantic_graph_no_false_alarm_on_clean_approval(ctx, mock):
    res = await run(ctx, mock, "Please approve a software purchase of $1,200 from Acme Supplies for the Finance team.",
                    "approval")
    assert semantic_graph(TraceData.load(ctx.store, res.trace_id)).verdict == "no_fault"


async def test_ir011_independent_root_downstream_of_error_is_not_suppressed(ctx, mock):
    specs = [spec(fault_type="tool_error", target_agent="researcher", target="search_attractions"),
             FaultSpec.from_dict({"fault_id": "f2", "fault_type": "model_error", "target_agent": "planner",
                                  "target": "llm:plan_summary", "params": {"operator": "text_number", "factor": 0.7}})]
    res = await run(ctx, mock, specs=specs)
    a = semantic_graph(TraceData.load(ctx.store, res.trace_id), SemanticConfig())
    llm = next(c for c in a.candidates if c.operation == "llm:plan_summary")
    assert llm.propagated is False


# ------------------------------------------------------------------------- environment noise
async def test_noise_is_deterministic_and_labelled_separately(ctx, mock):
    n1 = EnvironmentNoise(0.5, seed=3, gt_store=ctx.gt_store)
    r1 = await run(ctx, mock, noise=n1, task_id="n")
    n2 = EnvironmentNoise(0.5, seed=3, gt_store=None)
    r2 = await run(ctx, mock, noise=n2, task_id="n")
    sig = lambda t: sorted((s["call_key"], s["status"]) for s in ctx.store.get_spans(t) if s["span_kind"] == "tool")  # noqa: E731
    assert sig(r1.trace_id) == sig(r2.trace_id)
    rows = ctx.gt_store.get(r1.trace_id)
    assert rows and all(r["fault_type"] == "environment_noise" for r in rows)
    errs = [s for s in ctx.store.get_spans(r1.trace_id) if s["status"] == "error" and s["span_kind"] == "tool"]
    assert errs and all("503" in (s["error_message"] or "") for s in errs)


# ------------------------------------------------------------------------------- API
@pytest.fixture()
def secured(tmp_path):
    c = build_context(Settings(db_url=f"sqlite:///{(tmp_path / 'm.db').as_posix()}",
                               ground_truth_db_url=f"sqlite:///{(tmp_path / 'g.db').as_posix()}", api_token="s3cret"))
    with TestClient(create_app(c)) as cl:
        yield cl, c


def test_auth_required_when_token_configured(secured):
    cl, _ = secured
    assert cl.get("/api/health").status_code == 200
    assert cl.get("/api/traces").status_code == 401
    assert cl.get("/api/traces", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert cl.get("/api/traces", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    assert cl.get("/api/traces", headers={"X-API-Key": "s3cret"}).status_code == 200
    assert cl.post("/v1/traces", content=b"", headers={"content-type": "application/x-protobuf"}).status_code == 401


def test_retention_blanks_or_deletes_old_traces(secured):
    cl, c = secured
    h = {"X-API-Key": "s3cret"}
    tid = cl.post("/api/runs", json={"request": NORMAL_REQUEST}, headers=h).json()["trace_id"]
    assert cl.post("/api/admin/retention", params={"older_than_days": 1}, headers=h).json() == {"traces": 0}
    r = cl.post("/api/admin/retention", params={"older_than_days": 0}, headers=h).json()
    assert r["traces"] == 1 and all(s["output"] is None for s in c.store.get_spans(tid))
    cl.post("/api/admin/retention", params={"older_than_days": 0, "mode": "delete"}, headers=h)
    assert c.store.get_trace(tid) is None and c.store.get_spans(tid) == []


def test_jobs_survive_restart(tmp_path):
    s = Settings(db_url=f"sqlite:///{(tmp_path / 'm.db').as_posix()}",
                 ground_truth_db_url=f"sqlite:///{(tmp_path / 'g.db').as_posix()}")
    c1 = build_context(s)
    job = c1.store.create_job("benchmark", {"split": "dev", "seeds": [1], "provider": "mock", "limit": 3})
    c1.store.claim_next_job()  # process "dies" while running
    assert c1.store.get_job(job["id"])["status"] == "running"
    c2 = build_context(s)
    with TestClient(create_app(c2)) as cl:
        for _ in range(300):
            j = cl.get(f"/api/jobs/{job['id']}").json()
            if j["status"] == "done":
                break
            time.sleep(0.1)
    assert j["status"] == "done" and j["attempts"] == 2 and j["result"]["run_id"]


def test_ir019_cost_compared_only_on_tasks_where_both_runs_know_it():
    def rec(i, cost):
        return {"sample_id": f"s{i}", "seed": 1, "duration_ms": 1.0, "cost": cost, "metrics": {}, "attribution": {}}
    base = {"id": "a", "dataset_version": "v", "config": {"seeds": [1]}, "samples": [rec(i, 1.0) for i in range(30)]}
    # candidate doubles the cost, but half of its tasks have unknown cost
    cand = {"id": "b", "dataset_version": "v", "config": {"seeds": [1]},
            "samples": [rec(i, 2.0 if i < 15 else None) for i in range(30)]}
    res = compare_runs(base, cand, {"min_paired_samples": 20, "metrics": [], "cost": {"max_ratio": 1.2}})
    c = next(x for x in res["checks"] if x["metric"] == "cost")
    assert c["n"] == 15 and c["ratio"] == 2.0 and c["status"] == "FAIL"
    cand2 = {**cand, "config": {"seeds": [1], "gates_sha256": "x" * 64}}
    assert compare_runs(base, cand2, {"min_paired_samples": 20, "metrics": []}, expected_gates_hash="y" * 64)["fatal"]


async def test_ir020_judge_inconsistent_verdict_is_inconclusive(ctx, mock):
    from agent_observability.evaluation.judge import PlanQualityJudge
    from agent_observability.providers.base import ModelResponse

    class Inconsistent:
        name, model, is_mock = "fake", "fake-judge", True

        async def complete(self, **_):
            return ModelResponse(text='{"verdict": "pass", "score": 0.1, "rationale": "x"}', model="fake-judge")

    res = await run(ctx, mock)
    r = await PlanQualityJudge(Inconsistent()).evaluate(TraceBundle.load(ctx.store, res.trace_id), None)
    assert r.verdict == "inconclusive" and r.judge["parse_status"] == "verdict_score_inconsistent"
