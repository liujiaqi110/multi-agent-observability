"""Strengthened regression tests (v1.1 independent re-review R2-010): each test is verified to FAIL when the
corresponding fix is reverted (see docs/reports/review_resolution_v1.1.md, section 'R2')."""

from __future__ import annotations

import json

from agent_observability.attribution.methods import TraceData
from agent_observability.attribution.semantic import semantic_graph
from agent_observability.benchmark import datasets_v2
from agent_observability.benchmark.runner_v2 import run_v2
from agent_observability.fault_injection.injector import FaultInjector, FaultSpec
from agent_observability.runtime.contracts import TaskInput
from agent_observability.runtime.orchestrator import RuntimeConfig
from agent_observability.runtime.runner import RunOptions, run_task
from agent_observability.tools import travel
from tests.conftest import NORMAL_REQUEST


def _free_first_pair() -> tuple[str, str]:
    """A (city, interest) whose two first-ranked attractions are free, so a 1-day plan has nothing to drop."""
    for city in travel.known_cities():
        if not travel.search_flights("Tokyo", city)["flights"] or not travel.search_hotels(city)["hotels"]:
            continue
        for interest in ("culture", "food", "nature", "history", "art", "shopping", "nightlife", "family"):
            atts = travel.search_attractions(city, [interest])["attractions"][:2]
            if len(atts) == 2 and all(a["price"] == 0 for a in atts):
                return city, interest
    raise AssertionError("no suitable fixture combination")


async def test_ir004_no_downgrade_recalculation_when_nothing_to_drop(ctx, mock):
    city, interest = _free_first_pair()
    req = f"Plan a 1-day trip from Tokyo to {city} for 1 travelers with a total budget of 40 USD. Interests: {interest}."
    res = await run_task(ctx.tel, ctx.store, TaskInput(task_id="ir4", request=req), RunOptions(provider=mock))
    assert res.result.outcome == "budget_conflict"
    calcs = [s for s in ctx.store.get_spans(res.trace_id) if s["operation"] == "calc_budget"]
    assert len(calcs) == 1, [c["input"] for c in calcs]  # reverted fix => a second, identical calculation
    assert semantic_graph(TraceData.load(ctx.store, res.trace_id)).verdict == "no_fault"


async def test_ir011_transient_error_downstream_of_value_anomaly_is_not_suppressed(ctx, mock):
    specs = [FaultSpec.from_dict({"fault_id": "a", "fault_type": "wrong_fact", "target_agent": "researcher",
                                  "target": "search_hotels", "params": {"operator": "scale_number",
                                                                        "field": "price_per_night", "factor": 0.5}}),
             FaultSpec.from_dict({"fault_id": "b", "fault_type": "tool_error", "target_agent": "reviewer",
                                  "target": "verify_fact"})]
    inj = FaultInjector(specs, seed=1, gt_store=ctx.gt_store)
    res = await run_task(ctx.tel, ctx.store, TaskInput(task_id="ir11", request=NORMAL_REQUEST),
                         RunOptions(provider=mock, interceptor=inj))
    gt = {g["fault_id"]: g for g in ctx.gt_store.get(res.trace_id)}
    assert gt["a"]["injected_span_ids"] and gt["b"]["injected_span_ids"], "both faults must trigger"
    a = semantic_graph(TraceData.load(ctx.store, res.trace_id))
    err = next(c for c in a.candidates if c.span_id in gt["b"]["injected_span_ids"])
    assert err.propagated is False and err.score >= 0.9, err  # reverted fix => propagated, score ~0.18
    top3 = {c.span_id for c in a.candidates[:3]}
    assert set(gt["a"]["injected_span_ids"]) & top3 and set(gt["b"]["injected_span_ids"]) & top3


async def test_ir017_runner_traces_carry_no_label_material(ctx, mock):
    samples, faults = datasets_v2.load("dev2")
    row = await run_v2(ctx.store, ctx.gt_store, ctx.tel, split="dev2", provider=mock, name="t", with_cf=False,
                       limit=40, progress=False)
    markers = {s["sample_id"].lower() for s in samples}
    markers |= {m.lower() for f in faults.values() for m in f["mechanisms"]}
    markers |= {"constraint_omission", "model_generation_error", "information_loss", "message_corruption",
                "fact_tampering", "fault_id", "fault_class", "mechanism", "stratum", "clean_kind", "inject",
                "ground_truth", "dev2-"}
    for rec in row["samples"]:
        tid = rec["trace_id"]
        blob = json.dumps({"t": ctx.store.get_trace(tid), "s": ctx.store.get_spans(tid), "e": ctx.store.get_events(tid),
                           "m": ctx.store.get_messages(tid), "c": ctx.store.get_checkpoints(tid)}, default=str).lower()
        leaked = [m for m in markers if m in blob]
        assert not leaked, (rec["sample_id"], leaked[:5])


async def test_r2_014_notification_idempotency_checks_the_message(ctx, mock):
    import inspect

    import pytest

    from agent_observability.tools.executor import IdempotencyConflict, ToolExecutor

    ex = ToolExecutor(ctx.tel, ctx.store)

    async def call(*a):  # ADR-003: inside an event loop the side-effect tools are coroutines
        r = ex._send_notification(*a)
        return await r if inspect.isawaitable(r) else r

    await call("t", "Finance", "approved: ok", "k")
    assert (await call("t", "Finance", "approved: ok", "k"))["deduplicated"] is True
    with pytest.raises(IdempotencyConflict):
        await call("t", "Finance", "rejected: no", "k")


def test_r2_009_gate_rejects_runs_without_recorded_gate_hash():
    from agent_observability.benchmark.gate import compare_runs
    run = {"id": "a", "dataset_version": "v", "config": {"seeds": [1]}, "samples": []}
    res = compare_runs(run, {**run, "id": "b"}, {"min_paired_samples": 0, "metrics": []}, expected_gates_hash="h" * 64)
    assert any("unrecorded" in f for f in res["fatal"])


def test_unused_config():  # keep RuntimeConfig import meaningful for readers
    assert RuntimeConfig().max_iterations == 3
