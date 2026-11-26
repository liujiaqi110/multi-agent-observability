"""Benchmark v2 runner: one record per independent task.

For every task: run with its fault plan; if it has faults, also run a clean *twin* (same task,
no faults) to determine whether the fault manifested (final output or trajectory changed).
Then evaluate and run every attribution method (timed). Ground truth is read only here.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from typing import Any

from ..attribution.baselines import dependency_backtrack, error_propagation
from ..attribution.llm_attr import llm_attribution
from ..attribution.methods import (
    Attribution,
    Candidate,
    TraceData,
    earliest_error,
    graph_attribution,
    last_error,
)
from ..attribution.semantic import ABLATIONS, semantic_graph
from ..config import PROJECT_ROOT
from ..evaluation.engine import evaluate_trace
from ..fault_injection.injector import FaultInjector, FaultSpec
from ..providers.base import ModelProvider
from ..replay.engine import _fingerprint, counterfactual
from ..runtime.contracts import TaskInput
from ..runtime.orchestrator import RuntimeConfig
from ..runtime.runner import RunOptions, run_task
from ..storage.store import GroundTruthStore, Store
from ..telemetry.core import Telemetry
from ..tools.executor import EnvironmentNoise
from ..utils import new_id, stable_hash
from . import datasets_v2
from .gate import gates_hash
from .runner import git_sha
from .scoring import score_attribution

SYNC_METHODS = {
    "earliest_error": earliest_error,
    "last_error": last_error,
    "dep_backtrack": dependency_backtrack,
    "error_propagation": error_propagation,
    "graph": graph_attribution,
    **{name: (lambda d, c=cfg: semantic_graph(d, c)) for name, cfg in ABLATIONS.items()},
}


def trajectory_signature(store: Store, trace_id: str) -> str:
    spans = store.get_spans(trace_id)
    return stable_hash(sorted((s["agent_id"], s["operation"], s["status"]) for s in spans
                              if s["span_kind"] in ("tool", "llm", "message.send")))


async def semantic_with_cf(tel: Telemetry, store: Store, trace_id: str, provider: ModelProvider, top_n: int = 3,
                           environment_factory=None):
    base = semantic_graph(TraceData.load(store, trace_id))
    if not base.candidates:
        return Attribution("semantic_graph+cf", "semantic-cf-v1", base.verdict, [], {})
    checked = []
    for c in base.candidates[:top_n]:
        env = environment_factory() if environment_factory else None
        cf = await counterfactual(tel, store, trace_id, c.span_id, provider, persist=False, environment=env)
        checked.append((c, cf))
    ranked = [c for c, _ in sorted(checked, key=lambda x: (-(2 if x[1].get("symptoms_resolved") else 1 if
                                                             x[1].get("symptoms_improved") else 0), -x[0].score))]
    ranked += base.candidates[top_n:]
    return Attribution("semantic_graph+cf", "semantic-cf-v1", base.verdict,
                       [Candidate(c.span_id, c.agent_id, c.operation, c.score, c.signals, c.propagated) for c in ranked],
                       {"cf_traces": [cf.get("new_trace_id") for _, cf in checked]})


async def run_v2(store: Store, gt: GroundTruthStore, tel: Telemetry, *, split: str, provider: ModelProvider,
                 seed: int = 1, name: str, with_cf: bool = True, limit: int | None = None,
                 config: RuntimeConfig | None = None, frozen: dict[str, Any] | None = None,
                 progress: bool = True, noise_rate: float = 0.0,
                 tenant_id: str = "default") -> dict[str, Any]:  # D-054
    config = config or RuntimeConfig()
    samples, faults = datasets_v2.load(split)
    samples = samples[: limit or None]
    run_id = f"bm2-{time.strftime('%Y%m%dT%H%M%S')}-{new_id()[:6]}"
    sha = git_sha()
    records = []
    for i, s in enumerate(samples):
        plan = faults[s["sample_id"]]
        specs = [FaultSpec.from_dict(f) for f in plan["faults"]]
        inj = FaultInjector(specs, seed=seed, gt_store=gt) if specs else None
        task = TaskInput(task_id=s["task_id"], scenario_id=f"dataset:{split}", request=s["request"], workflow=s["workflow"],
                         session_id=run_id)
        noise = EnvironmentNoise(noise_rate, seed, gt) if noise_rate > 0 else None
        res = await run_task(tel, store, task, RunOptions(provider=provider, config=config, seed=seed, experiment_id=run_id,
                                                         interceptor=inj, attributes={"split": split}, noise=noise,
                                                         tenant_id=tenant_id))
        manifested = None
        if specs:
            twin = await run_task(tel, store, task, RunOptions(provider=provider, config=config, seed=seed,
                                                               experiment_id=f"{run_id}-twin",
                                                               attributes={"split": split, "twin": True},
                                                               noise=EnvironmentNoise(noise_rate, seed, None)
                                                               if noise_rate > 0 else None, tenant_id=tenant_id))
            tr, tw = store.get_trace(res.trace_id), store.get_trace(twin.trace_id)
            manifested = (_fingerprint(tr["output"]) != _fingerprint(tw["output"]) or
                          trajectory_signature(store, res.trace_id) != trajectory_signature(store, twin.trace_id))
        ev = await evaluate_trace(store, res.trace_id, s["expected"])
        all_rows = gt.get(res.trace_id)
        gt_rows = [g for g in all_rows if g["fault_type"] != "environment_noise"]
        noise_spans = {sid for g in all_rows if g["fault_type"] == "environment_noise" for sid in g["injected_span_ids"]}
        persistent = [sp_ for sp_ in specs if sp_.persistent]
        env_factory = (lambda p=persistent: FaultInjector(p, seed=seed, gt_store=None)) if persistent else None
        data = TraceData.load(store, res.trace_id)
        span_agent = {x["span_id"]: x["agent_id"] for x in data.spans}
        att: dict[str, dict[str, Any]] = {}
        for mname, fn in SYNC_METHODS.items():
            t0 = time.perf_counter()
            a = fn(data)
            ms = (time.perf_counter() - t0) * 1000
            att[mname] = {**score_attribution(a.as_dict(), gt_rows, span_agent), "latency_ms": ms,
                          "n_candidates": len(a.candidates),
                          "top_is_noise": bool(a.candidates and a.candidates[0].span_id in noise_spans)}
        if with_cf:
            t0 = time.perf_counter()
            a = await semantic_with_cf(tel, store, res.trace_id, provider, environment_factory=env_factory)
            att["semantic_graph+cf"] = {**score_attribution(a.as_dict(), gt_rows, span_agent),
                                        "latency_ms": (time.perf_counter() - t0) * 1000, "n_candidates": len(a.candidates)}
        spans = data.spans
        tok = [x["input_tokens"] for x in spans if x["input_tokens"] is not None]
        records.append({
            "sample_id": s["sample_id"], "task_id": s["task_id"], "workflow": s["workflow"], "seed": seed,
            "trace_id": res.trace_id, "stratum": plan["stratum"], "clean_kind": plan["clean_kind"],
            "mechanisms": plan["mechanisms"], "fault_classes": plan["fault_classes"],
            "triggered": [g["fault_type"] for g in gt_rows if g["injected_span_ids"]],
            "manifested": manifested, "noise_fired": len(noise_spans), "expected_outcome": s["expected"]["outcome"], "outcome": res.result.outcome,
            "status": res.status, "duration_ms": res.duration_ms,
            "input_tokens": sum(tok) if tok else None,
            "metrics": {r["metric"]: r["verdict"] for r in ev["results"]},
            "attribution": att,
        })
        if progress:
            print(f"[{split}] {i + 1}/{len(samples)} {s['sample_id']} {plan['stratum']} -> {res.result.outcome}"
                  f" manifested={manifested} sem={att['semantic_graph'].get('rank')} v1={att['graph'].get('rank')}",
                  file=sys.stderr, flush=True)
    row = {"id": run_id, "name": name, "split": split, "dataset_version": datasets_v2.version(split), "git_sha": sha,
           "config": {"provider": provider.name, "model": provider.model, "mock": provider.is_mock, "seeds": [seed],
                      "runtime_config": config.as_dict(), "with_cf": with_cf, "limit": limit, "frozen": frozen,
                      "noise_rate": noise_rate,
                      "gates_sha256": gates_hash(PROJECT_ROOT / "experiments" / "gates_v2.yaml"),
                      "benchmark_version": "v2", "evaluation_status": "provisional", "human_approved": False},
           "summary": {"n_records": len(records)}, "samples": records}
    store.insert_benchmark_run({**row, "tenant_id": tenant_id})
    out = PROJECT_ROOT / "experiments" / "runs"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{run_id}.json").write_text(json.dumps(row, indent=1, default=str), encoding="utf-8", newline="\n")
    return row


async def llm_pass(store: Store, gt: GroundTruthStore, run_id: str, provider: ModelProvider, concurrency: int = 4,
                   limit: int | None = None) -> dict[str, Any]:
    """Add the LLM-attribution baseline to an existing v2 run (real model, reported separately)."""
    path = PROJECT_ROOT / "experiments" / "runs" / f"{run_id}.json"
    row = json.loads(path.read_text(encoding="utf-8"))
    sem = asyncio.Semaphore(concurrency)
    recs = row["samples"][: limit or None]

    async def one(rec):
        async with sem:
            data = TraceData.load(store, rec["trace_id"])
            span_agent = {x["span_id"]: x["agent_id"] for x in data.spans}
            try:
                a, usage = await llm_attribution(data, provider)
            except Exception as exc:  # provider failure is recorded, never counted as a hit
                a, usage = Attribution("llm", "llm-attr-v1", "unknown", [], {}), {"error": f"{type(exc).__name__}: {exc}"}
            gt_rows = [g for g in gt.get(rec["trace_id"]) if g["fault_type"] != "environment_noise"]
            rec["attribution"]["llm"] = {**score_attribution(a.as_dict(), gt_rows, span_agent),
                                         "latency_ms": usage.get("latency_ms"), "n_candidates": len(a.candidates),
                                         "input_tokens": usage.get("input_tokens"), "output_tokens": usage.get("output_tokens"),
                                         "parse_status": usage.get("parse_status"), "model": usage.get("model"),
                                         "error": usage.get("error")}

    await asyncio.gather(*(one(r) for r in recs))
    row["config"]["llm_attribution"] = {"provider": provider.name, "model": provider.model, "n": len(recs)}
    path.write_text(json.dumps(row, indent=1, default=str), encoding="utf-8", newline="\n")
    return row
