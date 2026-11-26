"""Runtime integration: all dev scenarios, determinism, retries, contracts, attribution, replay."""

from __future__ import annotations

import pytest

from agent_observability.attribution.methods import TraceData, earliest_error, graph_attribution
from agent_observability.benchmark import datasets
from agent_observability.benchmark.scoring import score_attribution
from agent_observability.evaluation.engine import evaluate_trace
from agent_observability.fault_injection.injector import FaultInjector, FaultSpec
from agent_observability.replay.engine import (
    _fingerprint,
    counterfactual,
    event_replay,
    recorded_replay,
    reexecute,
)
from agent_observability.runtime.contracts import TaskInput
from agent_observability.runtime.orchestrator import RuntimeConfig
from agent_observability.runtime.runner import RunOptions, run_task
from agent_observability.telemetry.validation import validate_trace
from tests.conftest import NORMAL_REQUEST

DEV = datasets.load_samples("dev")
PLANS = datasets.load_fault_plans("dev")


async def _run(ctx, provider, sample, seed=1, faults=True):
    specs = [FaultSpec.from_dict(f) for f in PLANS[sample["sample_id"]]] if faults else []
    inj = FaultInjector(specs, seed=seed, gt_store=ctx.gt_store) if specs else None
    return await run_task(ctx.tel, ctx.store, TaskInput(task_id=sample["sample_id"], request=sample["request"]),
                          RunOptions(provider=provider, seed=seed, interceptor=inj))


@pytest.mark.parametrize("sample", [s for s in DEV if not PLANS[s["sample_id"]]], ids=lambda s: s["sample_id"])
async def test_fault_free_dev_samples_reach_expected_outcome(ctx, mock, sample):
    res = await _run(ctx, mock, sample)
    assert res.result.outcome == sample["expected"]["outcome"]
    v = validate_trace(ctx.store, res.trace_id)
    assert v["valid"], v["problems"]


async def test_five_roles_and_parallel_research(ctx, mock):
    res = await run_task(ctx.tel, ctx.store, TaskInput(task_id="t1", request=NORMAL_REQUEST), RunOptions(provider=mock))
    spans = ctx.store.get_spans(res.trace_id)
    agents = {s["agent_id"] for s in spans if s["span_kind"] == "agent"}
    assert agents == {"supervisor", "researcher", "budget", "planner", "reviewer"}
    searches = [s for s in spans if s["operation"].startswith("search_")]
    assert len(searches) == 3
    # parallel: every search was started before any search returned. Asserted on the trace's event sequence
    # (exact), not on wall-clock timestamps, whose Windows granularity made this flaky (D-024: 2/300 runs).
    ids = {s["span_id"] for s in searches}
    evs = [e for e in ctx.store.get_events(res.trace_id) if e["span_id"] in ids]
    calls = [e["sequence"] for e in evs if e["event_type"] == "tool.call"]
    results = [e["sequence"] for e in evs if e["event_type"] == "tool.result"]
    assert len(calls) == len(results) == 3 and max(calls) < min(results)
    msgs = ctx.store.get_messages(res.trace_id)
    assert all(m["receive_span_id"] for m in msgs)
    assert len(ctx.store.get_checkpoints(res.trace_id)) >= 4


async def test_runs_are_deterministic(ctx, mock):
    a = await _run(ctx, mock, DEV[0])
    b = await _run(ctx, mock, DEV[0])
    ta, tb = ctx.store.get_trace(a.trace_id), ctx.store.get_trace(b.trace_id)
    # identical apart from side-effect metadata: the 2nd run's hold is deduplicated by idempotency key
    assert _fingerprint(ta["output"]) == _fingerprint(tb["output"])
    assert ta["output"]["hold"]["deduplicated"] is False and tb["output"]["hold"]["deduplicated"] is True
    ops = lambda t: [(s["agent_id"], s["operation"], s["status"]) for s in sorted(  # noqa: E731
        ctx.store.get_spans(t), key=lambda x: (x["call_key"] or x["name"]))]
    assert ops(a.trace_id) == ops(b.trace_id)


async def test_bounded_retry_and_termination(ctx, mock):
    sample = next(s for s in DEV if s["scenario_id"] == "tool_timeout_persistent")
    res = await _run(ctx, mock, sample)
    assert res.result.outcome == "failed" and res.result.reason == "research_tool_failure"
    spans = ctx.store.get_spans(res.trace_id)
    attempts = [s for s in spans if s["operation"] == "search_flights"]
    assert len(attempts) == RuntimeConfig().max_tool_attempts
    assert all(s["error_type"] == "TimeoutError" for s in attempts)
    assert sum(e["event_type"] == "retry" for e in ctx.store.get_events(res.trace_id)) == 2
    assert ctx.store.get_trace(res.trace_id)["status"] == "failed"


async def test_max_iterations_bound(ctx, mock):
    sample = next(s for s in DEV if s["scenario_id"] == "normal")
    spec = FaultSpec.from_dict({"fault_id": "x", "fault_type": "corrupt_message", "target_agent": "budget",
                                "target": "plan_request", "persistent": True})
    inj = FaultInjector([spec], seed=1, gt_store=ctx.gt_store)
    res = await run_task(ctx.tel, ctx.store, TaskInput(task_id="it", request=sample["request"]),
                         RunOptions(provider=mock, interceptor=inj, config=RuntimeConfig(max_iterations=2)))
    assert res.result.outcome == "failed" and res.result.reason == "max_iterations_exceeded"
    assert sum(1 for s in ctx.store.get_spans(res.trace_id) if s["agent_id"] == "reviewer" and s["span_kind"] == "agent") == 2


@pytest.mark.parametrize("sample", [s for s in DEV if PLANS[s["sample_id"]]], ids=lambda s: s["sample_id"])
async def test_graph_attribution_on_dev_faults(ctx, mock, sample):
    """Dev-set behaviour (the set used to design the method -- NOT a generalisation claim)."""
    res = await _run(ctx, mock, sample)
    data = TraceData.load(ctx.store, res.trace_id)
    gt = ctx.gt_store.get(res.trace_id)
    agents = {s["span_id"]: s["agent_id"] for s in data.spans}
    sc = score_attribution(graph_attribution(data).as_dict(), gt, agents)
    assert sc["top1"], sc


async def test_attribution_no_fault_on_clean_runs(ctx, mock):
    for sample in [s for s in DEV if not PLANS[s["sample_id"]]]:
        res = await _run(ctx, mock, sample)
        data = TraceData.load(ctx.store, res.trace_id)
        assert graph_attribution(data).verdict == "no_fault"
        assert earliest_error(data).verdict == "no_fault"


async def test_evaluation_separates_outcome_and_trajectory(ctx, mock):
    sample = next(s for s in DEV if s["scenario_id"] == "duplicate_call")
    res = await _run(ctx, mock, sample)
    ev = await evaluate_trace(ctx.store, res.trace_id, sample["expected"])
    by = {r["metric"]: r for r in ev["results"]}
    assert by["task_success"]["verdict"] == "pass"  # final answer fine ...
    assert by["duplicate_calls"]["verdict"] == "fail"  # ... but the trajectory is not
    assert all(r["evaluation_status"] == "provisional" and r["human_approved"] is False for r in ev["results"])
    assert by["retry_policy"]["verdict"] == "not_applicable"


async def test_wrong_fact_detected_by_outcome_metrics_when_unrecovered(ctx, mock):
    sample = next(s for s in DEV if s["scenario_id"] == "normal")
    spec = FaultSpec.from_dict({"fault_id": "x", "fault_type": "wrong_fact", "target_agent": "researcher",
                                "target": "search_hotels"})
    # disable the reviewer's chance to recover by limiting iterations to 1
    inj = FaultInjector([spec], seed=1, gt_store=ctx.gt_store)
    res = await run_task(ctx.tel, ctx.store, TaskInput(task_id="wf", request=sample["request"]),
                         RunOptions(provider=mock, interceptor=inj, config=RuntimeConfig(max_iterations=1)))
    assert res.result.outcome == "failed"
    ev = await evaluate_trace(ctx.store, res.trace_id, sample["expected"])
    assert {r["metric"]: r["verdict"] for r in ev["results"]}["task_success"] == "fail"


async def test_replay_modes(ctx, mock):
    sample = next(s for s in DEV if s["scenario_id"] == "wrong_fact")
    res = await _run(ctx, mock, sample)
    ev = event_replay(ctx.store, res.trace_id)
    assert ev["executes_anything"] is False and ev["steps"]
    assert [s["step"] for s in ev["steps"]] == list(range(1, len(ev["steps"]) + 1))
    before = ctx.store.count_side_effects()
    rr = await recorded_replay(ctx.tel, ctx.store, res.trace_id)
    assert rr["outputs_equal"] and rr["external_side_effects"] == 0 and not rr["unconsumed_recorded_calls"]
    assert ctx.store.count_side_effects() == before
    replayed = ctx.store.get_spans(rr["new_trace_id"])
    assert all(s["input_tokens"] is None for s in replayed if s["span_kind"] == "llm")
    rx = await reexecute(ctx.tel, ctx.store, res.trace_id, mock)
    assert rx["real_reexecution"] and rx["replay_symptoms"]["fact_mismatch"] == 0  # fault-free re-execution
    assert validate_trace(ctx.store, rx["new_trace_id"])["valid"]


async def test_reexecution_does_not_duplicate_side_effects(ctx, mock):
    sample = next(s for s in DEV if s["scenario_id"] == "normal")
    res = await _run(ctx, mock, sample, faults=False)
    n = ctx.store.count_side_effects()
    rx = await reexecute(ctx.tel, ctx.store, res.trace_id, mock)
    assert rx["new_side_effects"] == 0 and rx["hold_deduplicated"] is True
    assert ctx.store.count_side_effects() == n


async def test_resume_from_checkpoint(ctx, mock):
    sample = next(s for s in DEV if s["scenario_id"] == "normal")
    res = await _run(ctx, mock, sample, faults=False)
    cp = next(c for c in ctx.store.get_checkpoints(res.trace_id) if c["stage"] == "research")
    rx = await reexecute(ctx.tel, ctx.store, res.trace_id, mock, cp["checkpoint_id"])
    assert rx["outputs_equal"]
    new_spans = ctx.store.get_spans(rx["new_trace_id"])
    assert not any(s["operation"].startswith("search_") for s in new_spans)  # research skipped
    assert not any(s["operation"] == "llm:parse_request" for s in new_spans)


async def test_strict_recorded_replay_reports_divergence(ctx, mock):
    sample = next(s for s in DEV if s["scenario_id"] == "normal")
    res = await _run(ctx, mock, sample, faults=False)
    # remove one recorded call -> strict replay must not silently call the live tool
    with ctx.store.engine.begin() as c:
        from sqlalchemy import update

        from agent_observability.storage import schema
        c.execute(update(schema.spans).where(schema.spans.c.trace_id == res.trace_id)
                  .where(schema.spans.c.operation == "calc_budget").values(call_key=None))
    rr = await recorded_replay(ctx.tel, ctx.store, res.trace_id)
    assert rr["replay_outcome"] == "failed" and "ReplayDivergence" in (rr["divergence"] or "")


async def test_counterfactual_distinguishes_root_from_bystander(ctx, mock):
    sample = next(s for s in DEV if s["scenario_id"] == "corrupt_message")
    res = await _run(ctx, mock, sample)
    root = ctx.gt_store.get(res.trace_id)[0]["root_span_id"]
    cf_root = await counterfactual(ctx.tel, ctx.store, res.trace_id, root, mock)
    assert cf_root["symptoms_resolved"]
    bystander = next(s for s in ctx.store.get_spans(res.trace_id) if s["operation"] == "check_constraints")
    cf_b = await counterfactual(ctx.tel, ctx.store, res.trace_id, bystander["span_id"], mock)
    assert not cf_b["symptoms_improved"]


@pytest.mark.parametrize("attempts", [1, 3])
async def test_budget_tool_failure_terminates_explicitly(ctx, mock, attempts):
    """Regression (D-007): an exhausted calc_budget failure must end with a termination event, not a crash."""
    sample = next(s for s in DEV if s["scenario_id"] == "normal")
    spec = FaultSpec.from_dict({"fault_id": "x", "fault_type": "invalid_args", "target_agent": "budget",
                                "target": "calc_budget", "persistent": True})
    inj = FaultInjector([spec], seed=1, gt_store=ctx.gt_store)
    res = await run_task(ctx.tel, ctx.store, TaskInput(task_id=f"bf{attempts}", request=sample["request"]),
                         RunOptions(provider=mock, interceptor=inj, config=RuntimeConfig(max_tool_attempts=attempts)))
    assert res.result.outcome == "failed"
    assert res.result.reason == "budget_tool_failure:ToolArgumentError"
    events = ctx.store.get_events(res.trace_id)
    assert sum(e["event_type"] == "termination" for e in events) == 1
    ev = await evaluate_trace(ctx.store, res.trace_id, sample["expected"])
    assert {r["metric"]: r["verdict"] for r in ev["results"]}["termination"] == "pass"


async def test_counterfactual_never_creates_side_effects(ctx, mock):
    """Regression (D-008): a counterfactual that changes the chosen hotel must not place a real hold."""
    sample = next(s for s in DEV if s["scenario_id"] == "corrupt_message")
    res = await _run(ctx, mock, sample)
    n = ctx.store.count_side_effects()
    root = ctx.gt_store.get(res.trace_id)[0]["root_span_id"]
    cf = await counterfactual(ctx.tel, ctx.store, res.trace_id, root, mock)
    assert cf["symptoms_resolved"]
    assert ctx.store.count_side_effects() == n
    hold = (ctx.store.get_trace(cf["new_trace_id"])["output"] or {}).get("hold") or {}
    assert hold.get("dry_run") is True
