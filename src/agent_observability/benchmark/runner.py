"""Benchmark execution: run a split under fixed seeds, evaluate, attribute, score, summarise."""

from __future__ import annotations

import json
import platform
import subprocess
import sys
import time
from typing import Any

from ..attribution.methods import (
    Attribution,
    Candidate,
    TraceData,
    earliest_error,
    graph_attribution,
    last_error,
)
from ..config import PROJECT_ROOT
from ..evaluation.engine import evaluate_trace
from ..fault_injection.injector import FaultInjector, FaultSpec
from ..providers.base import ModelProvider
from ..replay.engine import counterfactual
from ..runtime.contracts import TaskInput
from ..runtime.orchestrator import RuntimeConfig
from ..runtime.runner import RunOptions, run_task
from ..storage.store import GroundTruthStore, Store
from ..telemetry.core import Telemetry
from ..utils import new_id, stable_hash
from . import datasets
from .scoring import aggregate, score_attribution
from .stats import bootstrap_ci, percentile, wilson_ci

ATTRIBUTION_METHODS = ["graph", "earliest_error", "last_error"]


def git_sha() -> str | None:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=10)
        sha = out.stdout.strip() or None
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=PROJECT_ROOT, capture_output=True, text=True,
                               timeout=10).stdout.strip()
        return f"{sha}{'-dirty' if dirty else ''}" if sha else None
    except (OSError, subprocess.SubprocessError):
        return None


async def graph_with_counterfactual(tel: Telemetry, store: Store, trace_id: str, provider: ModelProvider,
                                    top_n: int = 3) -> Attribution:
    """Re-rank the graph method's top-N candidates by counterfactual re-execution.

    Candidates whose intervention removes (or reduces) the observed symptoms are moved
    first. This performs REAL re-execution of the intervened calls (tools + model).
    """
    base = graph_attribution(TraceData.load(store, trace_id))
    if not base.candidates:
        return Attribution("graph_cf", "graph-cf-v1", base.verdict, [], {"cf": []})
    checked = []
    for c in base.candidates[:top_n]:
        cf = await counterfactual(tel, store, trace_id, c.span_id, provider, persist=False)
        checked.append((c, cf))
    def key(item: tuple[Candidate, dict[str, Any]]) -> tuple:
        c, cf = item
        return (-(2 if cf.get("symptoms_resolved") else 1 if cf.get("symptoms_improved") else 0), -c.score)
    ranked = [c for c, _ in sorted(checked, key=key)] + base.candidates[top_n:]
    cands = [Candidate(c.span_id, c.agent_id, c.operation, c.score, c.signals, c.propagated) for c in ranked]
    return Attribution("graph_cf", "graph-cf-v1", base.verdict, cands,
                       {"cf": [{"span_id": c.span_id, "resolved": cf.get("symptoms_resolved"),
                                "improved": cf.get("symptoms_improved"), "applicable": cf.get("applicable"),
                                "cf_trace": cf.get("new_trace_id")} for c, cf in checked]})


async def run_benchmark(
    store: Store,
    gt_store: GroundTruthStore,
    tel: Telemetry,
    *,
    split: str,
    provider: ModelProvider,
    seeds: list[int],
    name: str,
    config: RuntimeConfig | None = None,
    with_counterfactual: bool = False,
    judges: list[Any] = (),
    limit: int | None = None,
    gates_hash: str | None = None,
    progress: bool = False,
    tenant_id: str = "default",  # D-054: traces and the run row belong to the submitting tenant
) -> dict[str, Any]:
    config = config or RuntimeConfig()
    samples = datasets.load_samples(split)[: limit or None]
    plans = datasets.load_fault_plans(split)
    run_id = f"bm-{time.strftime('%Y%m%dT%H%M%S')}-{new_id()[:6]}"
    records: list[dict[str, Any]] = []
    methods = ATTRIBUTION_METHODS + (["graph_cf"] if with_counterfactual else [])
    for seed in seeds:
        for s in samples:
            inj = FaultInjector([FaultSpec.from_dict(f) for f in plans.get(s["sample_id"], [])], seed=seed,
                                gt_store=gt_store)
            # scenario names reveal fault types, so traces only get an opaque label (isolation)
            task = TaskInput(task_id=f"{run_id}:{s['sample_id']}:s{seed}", scenario_id=f"dataset:{split}",
                             request=s["request"], session_id=run_id)
            t0 = time.perf_counter()
            res = await run_task(tel, store, task, RunOptions(provider=provider, config=config, seed=seed,
                                                             experiment_id=run_id, interceptor=inj,
                                                             attributes={"sample_id": s["sample_id"], "split": split},
                                                             tenant_id=tenant_id))
            wall = (time.perf_counter() - t0) * 1000
            ev = await evaluate_trace(store, res.trace_id, s["expected"], judges=list(judges))
            spans = store.get_spans(res.trace_id)
            span_agent = {x["span_id"]: x["agent_id"] for x in spans}
            gt_rows = gt_store.get(res.trace_id)  # benchmark-side only; never passed to attribution
            data = TraceData.load(store, res.trace_id)
            attrs = {"graph": graph_attribution(data), "earliest_error": earliest_error(data),
                     "last_error": last_error(data)}
            if with_counterfactual:
                attrs["graph_cf"] = await graph_with_counterfactual(tel, store, res.trace_id, provider)
            for a in attrs.values():
                store.insert_attribution({"trace_id": res.trace_id, "method": a.method, "method_version": a.version,
                                          "verdict": a.verdict, "candidates": [c.as_dict() for c in a.candidates],
                                          "details": a.details})
            att_scores = {m: score_attribution(a.as_dict(), gt_rows, span_agent) for m, a in attrs.items()}
            tokens_in = [x["input_tokens"] for x in spans if x["input_tokens"] is not None]
            costs = [x["cost"] for x in spans if x["cost"] is not None]
            records.append({
                "sample_id": s["sample_id"], "seed": seed, "scenario_id": s["scenario_id"], "trace_id": res.trace_id,
                "expected_outcome": s["expected"]["outcome"], "outcome": res.result.outcome,
                "status": res.status, "duration_ms": res.duration_ms, "wall_ms": wall,
                "llm_calls": sum(1 for x in spans if x["span_kind"] == "llm"),
                "tool_calls": sum(1 for x in spans if x["span_kind"] == "tool"),
                "input_tokens": sum(tokens_in) if tokens_in else None,
                "cost": sum(costs) if costs else None,
                "metrics": {r["metric"]: {"verdict": r["verdict"], "score": r["score"], "category": r["category"]}
                            for r in ev["results"]},
                "attribution": att_scores,
                "triggered_faults": [g["fault_type"] for g in gt_rows if g["injected_span_ids"]],
                "untriggered_faults": [g["fault_type"] for g in gt_rows if not g["injected_span_ids"]],
            })
            if progress:
                print(f"[{split} s{seed}] {s['sample_id']} {s['scenario_id']} -> {res.result.outcome} "
                      f"({res.duration_ms:.0f} ms)", file=sys.stderr, flush=True)
    summary = summarize(records, methods)
    cfg = {"provider": provider.name, "model": provider.model, "mock": provider.is_mock, "seeds": seeds,
           "runtime_config": config.as_dict(), "with_counterfactual": with_counterfactual,
           "judges": [getattr(j, "metric", str(j)) for j in judges], "limit": limit, "gates_sha256": gates_hash,
           "python": sys.version.split()[0], "platform": platform.platform(),
           "evaluation_status": "provisional", "human_approved": False}
    row = {"id": run_id, "name": name, "split": split, "dataset_version": datasets.dataset_version(split),
           "git_sha": git_sha(), "config": cfg, "summary": summary, "samples": records}
    store.insert_benchmark_run({**row, "tenant_id": tenant_id})
    out = PROJECT_ROOT / "experiments" / "runs"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{run_id}.json").write_text(json.dumps(row, indent=1, default=str), encoding="utf-8", newline="\n")
    return row


def summarize(records: list[dict[str, Any]], methods: list[str]) -> dict[str, Any]:
    metric_names = sorted({m for r in records for m in r["metrics"]})
    metrics: dict[str, Any] = {}
    for m in metric_names:
        vals = [r["metrics"][m] for r in records if m in r["metrics"]]
        decided = [v for v in vals if v["verdict"] in ("pass", "fail")]
        passes = [1.0 if v["verdict"] == "pass" else 0.0 for v in decided]
        metrics[m] = {"category": vals[0]["category"] if vals else None, "n_applicable": len(decided),
                      "n_not_applicable": sum(1 for v in vals if v["verdict"] == "not_applicable"),
                      "n_inconclusive": sum(1 for v in vals if v["verdict"] == "inconclusive"),
                      "pass_rate": wilson_ci(passes)}
    attribution = {}
    for meth in methods:
        scores = [r["attribution"][meth] for r in records if meth in r["attribution"]]
        agg = aggregate(scores)
        faulty = [s for s in scores if s["has_fault"]]
        agg["top1_ci"] = wilson_ci([1.0 if s["top1"] else 0.0 for s in faulty])
        agg["mrr_ci"] = bootstrap_ci([s["rr"] for s in faulty], seed=3)
        attribution[meth] = agg
    durs = [r["duration_ms"] for r in records]
    costs = [r["cost"] for r in records if r["cost"] is not None]
    by_scenario: dict[str, dict[str, Any]] = {}
    for r in records:
        sc = by_scenario.setdefault(r["scenario_id"], {"n": 0, "task_success": 0})
        sc["n"] += 1
        sc["task_success"] += r["metrics"].get("task_success", {}).get("verdict") == "pass"
    return {
        "n_records": len(records),
        "n_samples": len({r["sample_id"] for r in records}),
        "seeds": sorted({r["seed"] for r in records}),
        "metrics": metrics,
        "attribution": attribution,
        "latency_ms": {"p50": percentile(durs, 0.5), "p95": percentile(durs, 0.95), "mean": sum(durs) / len(durs) if durs else None},
        "cost": {"known_records": len(costs), "total": sum(costs) if costs else None},
        "tokens": {"input_total": sum(r["input_tokens"] for r in records if r["input_tokens"] is not None) or None},
        "by_scenario": {k: {**v, "task_success_rate": v["task_success"] / v["n"]} for k, v in sorted(by_scenario.items())},
        "untriggered_faults": sum(len(r["untriggered_faults"]) for r in records),
        "records_hash": stable_hash([(r["sample_id"], r["seed"], r["outcome"]) for r in records]),
    }
