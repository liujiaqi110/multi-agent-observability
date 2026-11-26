"""v1.2: world layer, environment conditions, attribution contract, robust method, harness semantics."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_observability.attribution.contract import AttributionResult, from_legacy
from agent_observability.attribution.methods import TraceData, graph_attribution
from agent_observability.attribution.robust import RobustConfig, recovered_errors, request_mentions, robust
from agent_observability.benchmark.v3 import generator, vocab
from agent_observability.benchmark.v3.runner import Harness, _build, rerun, result_key
from agent_observability.benchmark.v3.scoring import score
from agent_observability.benchmark.v3.stats import holm, mcnemar_exact, paired_cluster_bootstrap
from agent_observability.providers.mock import MockProvider
from agent_observability.runtime.contracts import TaskInput
from agent_observability.runtime.orchestrator import RuntimeConfig
from agent_observability.runtime.runner import RunOptions, run_task
from agent_observability.world import truth
from agent_observability.world.conditions import EnvCondition, EnvironmentConditions, component_of_span
from agent_observability.world.facts import NullFactProvider, SnapshotFactProvider

REQ = "Total revenue for Aurora Lamp, North region, Q1 please."


def _task(req=REQ, wf="data", tid="t-test"):
    return TaskInput(task_id=tid, scenario_id="dataset:test", request=req, workflow=wf)


async def _run(ctx, icp=None, req=REQ, wf="data"):
    r = await run_task(ctx.tel, ctx.store, _task(req, wf), RunOptions(provider=MockProvider(), seed=1, interceptor=icp))
    return r, TraceData.load(ctx.store, r.trace_id)


def test_world_history_is_deterministic_and_partial():
    pairs = [(e, f) for e, rec in list(truth.entities().items())[:400] for f in rec if f != "id"]
    rev = [p for p in pairs if truth.revised(*p)]
    assert 0.1 < len(rev) / len(pairs) < 0.4
    for p in rev[:20]:
        assert truth.previous(*p) is not None and truth.previous(*p) != truth.current(*p)
        assert truth.previous(*p) == truth.previous(*p)


def test_vocab_split_is_disjoint_and_covers_each_category():
    dev, ev = vocab.split_mechanisms("dev3"), vocab.split_mechanisms("eval3")
    for dom in dev:
        for cat in dev[dom]:
            d = {vocab.mechanism_id(m) for m in dev[dom][cat]}
            e = {vocab.mechanism_id(m) for m in ev[dom][cat]}
            assert not d & e
            assert d and e, (dom, cat)


def test_fact_provider_merges_conflicts(tmp_path: Path):
    p = tmp_path / "r.jsonl"
    rows = [{"entity_id": "row-1", "field": "units", "value": 5, "source": "registry-A", "version": "v", "as_of": "d",
             "status": "verified"},
            {"entity_id": "row-1", "field": "units", "value": 7, "source": "registry-B", "version": "v", "as_of": "d",
             "status": "verified"},
            {"entity_id": "row-2", "field": "units", "value": 3, "source": "registry-A", "version": "v", "as_of": "d",
             "status": "uncertain"}]
    p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    fp = SnapshotFactProvider(p)
    assert fp.get("row-1", "units").status == "conflict" and len(fp.get("row-1", "units").alternatives) == 1
    assert fp.get("row-2", "units").status == "uncertain"
    assert fp.get("row-9", "units") is None
    assert fp.info()["synthetic"] is True


async def test_transient_env_condition_recovers_and_is_non_fatal_for_robust(ctx):
    env = EnvironmentConditions([EnvCondition("e1", "rate_limit", "loader", "load_rows")])
    r, d = await _run(ctx, env)
    assert r.result.outcome == "reported"
    errs = [s for s in d.spans if s["status"] == "error" and s["span_kind"] == "tool"]
    assert [s["error_type"] for s in errs] == ["ToolRateLimited"]
    assert recovered_errors(d) == {errs[0]["span_id"]}
    res = robust(d, None, RobustConfig(use_facts=False))
    assert res.attribution_status == "NON_FATAL_ONLY"
    # the v1.0 graph method claims a fault on the same trace (the v1.1 C1 failure mode)
    assert graph_attribution(d).verdict == "fault"
    # ablation without noise handling claims it too
    assert robust(d, None, RobustConfig(use_facts=False, recovery=False)).attribution_status == "ATTRIBUTED"


async def test_fatal_burst_and_outage_fail_the_task_and_are_attributed(ctx):
    for cond in (EnvCondition("e1", "db_reset", "loader", "load_rows", burst=3),
                 EnvCondition("e2", "outage", "loader", "load_rows")):
        r, d = await _run(ctx, EnvironmentConditions([cond]))
        assert r.result.outcome == "failed"
        res = robust(d, None, RobustConfig(use_facts=False))
        assert res.attribution_status in ("ATTRIBUTED", "CANDIDATE_SET")
        top = next(s for s in d.spans if s["span_id"] == res.ranked_candidates[0].span_id)
        assert top["operation"] == "load_rows" and res.ranked_candidates[0].cause_class == "environment_error"


async def test_stale_cache_changes_only_revised_values(ctx):
    rows = __import__("agent_observability.scenarios.data", fromlist=["load_rows"]).load_rows("Aurora Lamp", "North",
                                                                                              [1, 2, 3])["rows"]
    revised = [r for r in rows if truth.revised(r["id"], "revenue")]
    env = EnvironmentConditions([EnvCondition("e1", "stale_cache", "loader", "load_rows", params={"fields": ["revenue"]})])
    r, d = await _run(ctx, env)
    applied = env.details["e1"]
    if not revised:
        assert applied == []
        return
    changed = {c["item_id"] for c in applied[0]["changed"]}
    assert changed == {x["id"] for x in revised}
    assert all(c["new"] == truth.previous(c["item_id"], "revenue") for c in applied[0]["changed"])


def test_contract_rejects_invalid_status_and_maps_legacy():
    with pytest.raises(ValueError):
        AttributionResult("m", "v", "MAYBE", [], None)
    from agent_observability.attribution.methods import Attribution, Candidate

    leg = from_legacy(Attribution("graph", "g", "fault", [Candidate("s1", "a", "op", 1.2)]),
                      [{"span_id": "s1", "span_kind": "llm"}])
    assert leg.attribution_status == "ATTRIBUTED" and leg.confidence == 1.0
    assert leg.ranked_candidates[0].cause_class == "agent_reasoning"


def test_request_mentions_skip_sentence_initial_and_small_numbers():
    nums, toks = request_mentions("Can Finance spend $2,400 on software with vendor Kestrel Partners? Thanks.")
    assert nums == [2400.0]
    assert toks == ["Finance", "Kestrel", "Partners"]


async def test_generic_coverage_flags_dropped_region(ctx):
    from agent_observability.fault_injection.injector import FaultInjector, FaultSpec

    inj = FaultInjector([FaultSpec("f1", "model_error", "planner", "llm:data_plan", params={"operator": "drop_field",
                                                                                            "field": "region"})], seed=1,
                        gt_store=None)
    _, d = await _run(ctx, inj)
    res = robust(d, NullFactProvider(), RobustConfig(use_facts=False))
    assert res.attribution_status == "ATTRIBUTED"
    top = next(s for s in d.spans if s["span_id"] == res.ranked_candidates[0].span_id)
    assert top["operation"] == "llm:data_plan" and res.ranked_candidates[0].cause_class == "omission"
    # with the generic coverage switched off the omission is invisible
    assert robust(d, None, RobustConfig(use_facts=False, generic_coverage=False)).attribution_status == "NO_FAULT"


def test_scoring_semantics():
    gt = {"task_class": "faulty", "roots": ["f1"], "anomalies": [
        {"id": "f1", "applied_spans": ["s1"], "class": "data_error", "origin": "injected"},
        {"id": "e1", "applied_spans": ["s9"], "class": "environment_error", "origin": "environment"}]}
    att = {"attribution_status": "ATTRIBUTED", "ranked_candidates": [{"span_id": "s1", "cause_class": "data_error"}]}
    sc = score(att, gt)
    assert sc["hit1"] and sc["recall"] == 1.0 and sc["pred_hits"] == 1
    unk = score({**att, "attribution_status": "UNKNOWN"}, gt)
    assert not unk["hit1"] and unk["abstain"] and unk["top3"] is False
    nf = score(att, {**gt, "task_class": "nonfatal", "roots": []})
    assert nf["misattr"] and nf["localised"]  # s1 is an applied (non-fatal) anomaly span
    nf2 = score({**att, "ranked_candidates": [{"span_id": "s5"}]}, {**gt, "task_class": "nonfatal", "roots": []})
    assert nf2["misattr"] and not nf2["localised"]
    cs = score({"attribution_status": "CANDIDATE_SET", "ranked_candidates": [{"span_id": "s9"}, {"span_id": "s1"}],
                "candidate_set": ["s9", "s1"]}, gt)
    assert not cs["hit1"] and cs["top3"] and cs["n_pred"] == 2 and cs["pred_hits"] == 1


def test_stats_cluster_bootstrap_and_holm():
    rows = [{"template_id": f"t{i % 5}", "a": 1.0 if i % 3 else 0.0, "b": 0.0} for i in range(60)]
    r = paired_cluster_bootstrap(rows, lambda x: x["a"], lambda x: x["b"], reps=2000)
    assert r["n_clusters"] == 5 and r["ci95"][0] > 0 and r["p_cluster_bootstrap"] < 0.05
    same = paired_cluster_bootstrap(rows, lambda x: x["b"], lambda x: x["b"], reps=500)
    assert same["diff"] == 0 and same["p_cluster_bootstrap"] == 1.0
    assert mcnemar_exact(0, 0) == 1.0 and mcnemar_exact(10, 0) < 0.01
    h = holm({"a": 0.01, "b": 0.04, "c": 0.03})
    assert h == {"a": 0.03, "c": 0.06, "b": 0.06}


async def test_intervention_repairs_only_the_named_component(tmp_path: Path):
    h = Harness(tmp_path / "h.db")
    plan = {"injected": [], "environment": [{"cond_id": "e1", "kind": "outage", "target_agent": "loader",
                                             "target": "load_rows"}]}
    task = _task()
    cfg = RuntimeConfig()
    twin = await run_task(h.tel, h.store, task, RunOptions(provider=MockProvider(), seed=1))
    twin_key = result_key("data", h.store.get_trace(twin.trace_id)["output"])
    assert await rerun(h, task, MockProvider(), cfg, 1, plan, [], "c") != twin_key  # C: persistent outage stays
    assert await rerun(h, task, MockProvider(), cfg, 1, plan, [("analyst", "aggregate")], "d") != twin_key  # placebo
    assert await rerun(h, task, MockProvider(), cfg, 1, plan, [("loader", "load_rows")], "a") == twin_key  # repair
    assert await rerun(h, task, MockProvider(), cfg, 1, plan, [("loader", "*")], "a2") == twin_key  # agent-level
    transient = {"injected": [], "environment": [{"cond_id": "e2", "kind": "upstream_503", "target_agent": "loader",
                                                  "target": "load_rows", "burst": 3}]}
    assert await rerun(h, task, MockProvider(), cfg, 1, transient, [], "c2") == twin_key  # transient not re-applied


def test_component_keys_match_fault_targets():
    assert component_of_span({"span_kind": "message.send", "agent_id": "loader", "operation": "send:dataset"}) == \
        ("loader", "dataset")
    assert component_of_span({"span_kind": "llm", "agent_id": "planner", "operation": "llm:data_plan"}) == \
        ("planner", "llm:data_plan")
    assert component_of_span({"span_kind": "agent", "agent_id": "x", "operation": "y"}) == ("x", "*")


def test_build_composes_environment_and_injection():
    icp, inj, env = _build([{"fault_id": "f", "fault_type": "tool_error", "target_agent": "a", "target": "t"}],
                           [{"cond_id": "e", "kind": "timeout", "target_agent": "a", "target": "t"}], 1, None)
    assert icp is not None and inj is not None and env is not None
    assert _build([], [], 1, None) == (None, None, None)


def test_generated_dev3_isolation_properties():
    samples, faults = generator.load("dev3")
    assert len(samples) == 150 and len({s["task_id"] for s in samples}) == 150
    assert all(s["task_id"].startswith("t-") and len(s["task_id"]) == 14 for s in samples)
    assert all(set(s) == {"sample_id", "task_id", "split", "workflow", "template_id", "request", "expected"}
               for s in samples)
    assert {f["category"] for f in faults.values()} >= {"normal", "env_transient_recovered", "multi_root"}


def test_harness_runs_start_without_side_effects(tmp_path: Path):
    h = Harness(tmp_path / "h2.db")
    h.store.put_side_effect({"idempotency_key": "t:notify", "trace_id": "x", "tool": "send_notification",
                             "request": {"recipient": "a", "message": "m1"}, "result": {}})
    assert h.store.count_side_effects() == 1
    h.reset_side_effects()
    assert h.store.count_side_effects() == 0


async def test_blind_annotation_api_hides_labels_and_attributions(ctx, tmp_path: Path):
    from fastapi.testclient import TestClient

    from agent_observability.api.app import create_app
    from agent_observability.fault_injection.injector import FaultInjector, FaultSpec

    inj = FaultInjector([FaultSpec("LEAKCHECK-FID", "tool_error", "loader", "load_rows", persistent=True)], seed=1,
                        gt_store=ctx.gt_store)
    r, d = await _run(ctx, inj)
    ctx.store.insert_attribution({"trace_id": r.trace_id, "method": "graph", "method_version": "g", "verdict": "fault",
                                  "candidates": [{"span_id": "SECRET-RANK"}], "details": {}})
    with TestClient(create_app(ctx)) as c:
        assert c.get(f"/api/traces/{r.trace_id}/ground-truth").status_code == 403
        b = c.post("/api/annotation/batches", json={"batch_id": "b1", "trace_ids": [r.trace_id],
                                                    "reference_split": "dev3"}).json()
        assert b["n_items"] == 1
        item = c.get("/api/annotation/queue", params={"annotator": "ann-a"}).json()["pending"][0]
        assert item.startswith("ann-") and r.trace_id not in item
        view = c.get(f"/api/annotation/items/{item}").json()
        blob = json.dumps(view)
        for forbidden in ("SECRET-RANK", "tool_error", "LEAKCHECK-FID", "injected", "ground_truth", "experiment", "split",
                          r.trace_id):
            assert forbidden not in blob, forbidden
        span_ids = [s["span_id"] for s in view["spans"]]
        root = next(s["span_id"] for s in view["spans"] if s["status"] == "error" and s["span_kind"] == "tool")
        bad = c.post(f"/api/annotation/items/{item}/labels", json={"annotator": "ann-a", "status": "single_root",
                                                                    "root_span_ids": [], "confidence": 4,
                                                                    "rationale": "x"})
        assert bad.status_code == 422
        bad2 = c.post(f"/api/annotation/items/{item}/labels", json={"annotator": "ann-a", "status": "single_root",
                                                                     "root_span_ids": ["nope"], "confidence": 4,
                                                                     "rationale": "x"})
        assert bad2.status_code == 422
        ok = c.post(f"/api/annotation/items/{item}/labels", json={"annotator": "ann-a", "status": "environment",
                                                                   "root_span_ids": [root], "confidence": 4,
                                                                   "evidence_span_ids": span_ids[:1],
                                                                   "rationale": "503 on every attempt"})
        assert ok.status_code == 200
        assert c.post(f"/api/annotation/items/{item}/labels", json={"annotator": "ann-a", "status": "no_fault",
                                                                     "confidence": 1, "rationale": "y"}).status_code == 409
        assert c.get("/api/annotation/queue", params={"annotator": "ann-a"}).json()["pending"] == []
        # one annotator only -> agreement is NOT RUN, never a synthetic kappa
        ag = c.get("/api/annotation/agreement").json()
        assert ag["status"] == "NOT RUN"


def test_kappa_and_set_agreement():
    from agent_observability.evaluation.blind import agreement, cohen_kappa

    assert cohen_kappa(["a", "a", "b", "b"], ["a", "a", "b", "b"]) == 1.0
    assert abs(cohen_kappa(["a", "b", "a", "b"], ["a", "a", "b", "b"])) < 1e-9
    labs = [{"item_id": "i1", "annotator": "x", "status": "single_root", "root_span_ids": ["s1"]},
            {"item_id": "i1", "annotator": "y", "status": "single_root", "root_span_ids": ["s1"]},
            {"item_id": "i2", "annotator": "x", "status": "multi_root", "root_span_ids": ["s1", "s2"]},
            {"item_id": "i2", "annotator": "y", "status": "single_root", "root_span_ids": ["s2"]}]
    ag = agreement(labs)["pairs"][0]
    assert ag["n_common"] == 2 and ag["status_agreement"] == 0.5 and ag["root_set_mean_jaccard"] == 0.75
    assert ag["disagreements"] == ["i2"]
