"""Benchmark v3 harness: main run, clean twin(s), single-anomaly runs, attribution, interventions.

Only the main run is stored in the main database (and its labels in the GT database). Twins,
single-anomaly runs and interventions are executed in a separate *harness* SQLite database so that no
trace with the same task id is visible next to the evaluated trace (fixes R2-019) and no side effect of a
re-execution reaches the main store.
"""

from __future__ import annotations

import json
import random
import sys
import time
from pathlib import Path
from typing import Any

from ...attribution.baselines import dependency_backtrack, error_propagation
from ...attribution.contract import AttributionResult, RankedCandidate, from_legacy
from ...attribution.methods import TraceData, earliest_error, graph_attribution, last_error
from ...attribution.robust import RobustConfig, random_baseline, robust
from ...attribution.semantic import SemanticConfig, semantic_graph
from ...config import PROJECT_ROOT
from ...fault_injection.injector import FaultInjector, FaultSpec
from ...providers.base import ModelProvider
from ...runtime.contracts import TaskInput
from ...runtime.orchestrator import RuntimeConfig
from ...runtime.runner import RunOptions, run_task
from ...scenarios import get as get_scenario
from ...scenarios.rag import ATTRS
from ...storage.store import GroundTruthStore, Store
from ...telemetry.core import Telemetry
from ...utils import new_id, stable_hash
from ...world.conditions import (
    CompositeInterceptor,
    EnvCondition,
    EnvironmentConditions,
    component_matches,
    component_of_span,
)
from ...world.facts import SnapshotFactProvider
from ..runner import git_sha
from . import generator
from .scoring import gt_class, score

B2 = SemanticConfig(fact_check=False, coverage=False, hop=False)


def robust_cfg() -> dict[str, Any]:
    import yaml

    return yaml.safe_load((PROJECT_ROOT / "configs" / "v1.2" / "robust.yaml").read_text(encoding="utf-8"))


def result_key(domain: str, output: dict[str, Any] | None) -> str:
    o = output or {}
    art = o.get("artifact") or {}
    if domain == "data":
        v = art.get("value")
        k = (o.get("outcome"), round(float(v), 2) if isinstance(v, (int, float)) else None)
    elif domain == "approval":
        k = (o.get("outcome"), art.get("decision"))
    elif domain == "rag":
        k = (o.get("outcome"), {a: art.get(a) for a in ATTRS if a in art})
    else:
        k = (o.get("outcome"), o.get("reason"))
    return stable_hash(k)


class Harness:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.store = Store(f"sqlite:///{path.as_posix()}")
        self.tel = Telemetry(self.store, service_name="mao-harness")

    def reset_side_effects(self) -> None:
        """Every harness run starts from the same initial state: no recorded side effects (otherwise a
        re-execution whose LLM text differs hits IdempotencyConflict on the reused key -- found with Ollama)."""
        from sqlalchemy import delete

        from ...storage import schema

        with self.store.engine.begin() as c:
            c.execute(delete(schema.side_effects))


def _build(inj_specs: list[dict], env_specs: list[dict], seed: int, gt: GroundTruthStore | None):
    specs = [FaultSpec.from_dict(f) for f in inj_specs]
    conds = [EnvCondition.from_dict(e) for e in env_specs]
    inj = FaultInjector(specs, seed=seed, gt_store=gt) if specs else None
    env = EnvironmentConditions(conds, gt_store=gt) if conds else None
    if inj is None and env is None:
        return None, None, None
    return CompositeInterceptor([env, inj]), inj, env


async def _run(tel, store, task, provider, config, seed, interceptor, run_id, attrs=None, harness=None):
    if harness is not None:
        harness.reset_side_effects()
    return await run_task(tel, store, task, RunOptions(provider=provider, config=config, seed=seed,
                                                       experiment_id=run_id, interceptor=interceptor,
                                                       attributes=attrs or {}))


def _component(spec: dict[str, Any]) -> tuple[str, str]:
    return (spec["target_agent"], spec["target"])


async def rerun(h: Harness, task, provider, config, seed, plan, repaired: list[tuple[str, str]], run_id) -> str:
    """Re-execution after repairing components: transient conditions are not re-applied; persistent ones are
    re-applied unless they sit on a repaired component."""
    def keep(spec, persistent):
        return persistent and not any(component_matches(c, spec["target_agent"], spec["target"]) for c in repaired)
    inj = [f for f in plan["injected"] if keep(f, bool(f.get("persistent")))]
    env = [e for e in plan["environment"] if keep(e, e["kind"] in ("outage", "stale_cache"))]
    icp, _, _ = _build(inj, env, seed, None)
    r = await _run(h.tel, h.store, task, provider, config, seed, icp, run_id, harness=h)
    return result_key(task.workflow, h.store.get_trace(r.trace_id)["output"])


def methods_for(data: TraceData, facts, rcfg: dict[str, Any], p_fault: float) -> dict[str, AttributionResult]:
    sp = data.spans
    base = RobustConfig(tau_conf=rcfg["tau_conf"], tau_margin=rcfg["tau_margin"],
                        ref_strong_score=rcfg["ref_strong_score"])
    from dataclasses import replace

    out = {
        "B0_graph_v1.0": from_legacy(graph_attribution(data), sp),
        "B1_semantic_v1.1": from_legacy(semantic_graph(data), sp, "T1-same-source"),
        "B2_semantic_v1.1_no_same_source": from_legacy(semantic_graph(data, B2), sp),
        "B4_earliest_error": from_legacy(earliest_error(data), sp),
        "B5_last_error": from_legacy(last_error(data), sp),
        "B6_random": random_baseline(data, p_fault),
        "X_dep_backtrack": from_legacy(dependency_backtrack(data), sp),
        "X_error_propagation": from_legacy(error_propagation(data), sp),
        "M_robust_T1": robust(data, facts, base),
        "M_robust_T0": robust(data, None, replace(base, use_facts=False)),
        "M_T1_no_recovery": robust(data, facts, replace(base, recovery=False)),
        "M_T1_forced": robust(data, facts, replace(base, abstention=False)),
        "M_T1_no_gcov": robust(data, facts, replace(base, generic_coverage=False)),
        "M_T0_forced": robust(data, None, replace(base, use_facts=False, abstention=False)),
    }
    return out


async def run_v3(store: Store, gt: GroundTruthStore, tel: Telemetry, *, split: str, provider: ModelProvider,
                 seed: int = 1, name: str, limit: int | None = None, only: list[str] | None = None,
                 interventions: bool = True, twin_repeats: int = 1, config: RuntimeConfig | None = None,
                 progress: bool = True, subset_seed: int | None = None) -> dict[str, Any]:
    config = config or RuntimeConfig()
    samples, faults = generator.load(split)
    if only:
        samples = [s for s in samples if s["sample_id"] in set(only)]
    if subset_seed is not None and limit:
        samples = sorted(random.Random(subset_seed).sample(samples, min(limit, len(samples))),
                         key=lambda s: s["sample_id"])
    else:
        samples = samples[: limit or None]
    run_id = f"bm3-{time.strftime('%Y%m%dT%H%M%S')}-{new_id()[:6]}"
    h = Harness(PROJECT_ROOT / "experiments" / "v1.2" / "harness" / f"{run_id}.db")
    facts = SnapshotFactProvider(generator.split_dir(split) / "references.jsonl")
    rcfg = robust_cfg()
    records = []
    for i, s in enumerate(samples):
        plan = faults[s["sample_id"]]
        dom = s["workflow"]
        extraction = get_scenario(dom).extraction_purposes
        task = TaskInput(task_id=s["task_id"], scenario_id=f"dataset:{split}", request=s["request"], workflow=dom,
                         session_id=run_id)
        icp, inj, env = _build(plan["injected"], plan["environment"], seed, gt)
        t0 = time.perf_counter()
        res = await _run(tel, store, task, provider, config, seed, icp, run_id, {"split": split})
        main_ms = (time.perf_counter() - t0) * 1000
        main_key = result_key(dom, store.get_trace(res.trace_id)["output"])
        twin_keys = []
        for _ in range(twin_repeats):
            tw = await _run(h.tel, h.store, task, provider, config, seed, None, f"{run_id}-twin", harness=h)
            twin_keys.append(result_key(dom, h.store.get_trace(tw.trace_id)["output"]))
        twin_key = twin_keys[0]
        # anomalies actually applied in the main run
        anomalies = []
        for f in plan["injected"]:
            spans = inj.applied[f["fault_id"]] if inj else []
            if spans:
                anomalies.append({"id": f["fault_id"], "origin": "injected", "type": f["fault_type"],
                                  "persistent": bool(f.get("persistent")), "applied_spans": spans,
                                  "component": list(_component(f)),
                                  "class": gt_class(f["fault_type"], f.get("params") or {}, extraction, f["target"]),
                                  "spec": f})
        for e in plan["environment"]:
            spans = env.applied[e["cond_id"]] if env else []
            if spans:
                anomalies.append({"id": e["cond_id"], "origin": "environment", "type": f"env_{e['kind']}",
                                  "persistent": e["kind"] in ("outage", "stale_cache"), "applied_spans": spans,
                                  "component": list(_component(e)),
                                  "class": gt_class(f"env_{e['kind']}", e.get("params") or {}, extraction, e["target"]),
                                  "spec": e})
        for a in anomalies:
            single_inj = [a["spec"]] if a["origin"] == "injected" else []
            single_env = [a["spec"]] if a["origin"] == "environment" else []
            sicp, _, _ = _build(single_inj, single_env, seed, None)
            sr = await _run(h.tel, h.store, task, provider, config, seed, sicp, f"{run_id}-single", harness=h)
            a["sufficient"] = result_key(dom, h.store.get_trace(sr.trace_id)["output"]) != twin_key
        affected = main_key != twin_key
        roots = [a["id"] for a in anomalies if a["sufficient"]] if affected else []
        joint = affected and not roots
        if joint:
            roots = [a["id"] for a in anomalies]
        task_class = "clean" if not anomalies else ("faulty" if affected and roots else "nonfatal")
        if affected and not anomalies:
            task_class = "unstable"  # result differs although nothing was applied (non-determinism)
        gtrec = {"task_class": task_class, "anomalies": [{k: v for k, v in a.items() if k != "spec"} for a in anomalies],
                 "roots": roots, "joint": joint, "outcome_affected": affected,
                 "twin_stable": len(set(twin_keys)) == 1, "designed_identifiable": plan["designed_identifiable"]}
        data = TraceData.load(store, res.trace_id)
        att, scores, lat = {}, {}, {}
        t1 = time.perf_counter()
        outs = methods_for(data, facts, rcfg, rcfg["random_p_fault"])
        lat["all_sync_ms"] = (time.perf_counter() - t1) * 1000
        for mname, r in outs.items():
            att[mname] = r
            scores[mname] = score(r.as_dict(), gtrec) if task_class != "unstable" else None
        iv: dict[str, Any] = {}
        if interventions and task_class == "faulty":
            by_id = {x["span_id"]: x for x in data.spans}
            m = att["M_robust_T1"]
            a_comp = component_of_span(by_id[m.ranked_candidates[0].span_id]) if m.ranked_candidates else None
            lastc = att["B5_last_error"].ranked_candidates
            b_comp = next((component_of_span(by_id[c.span_id]) for c in lastc
                           if component_of_span(by_id[c.span_id]) != a_comp), ("supervisor", "*"))
            root_comps = [tuple(a["component"]) for a in anomalies if a["id"] in roots]
            present = sorted({component_of_span(x) for x in data.spans if x["span_kind"] in ("tool", "llm", "message.send")})
            placebo_pool = [c for c in present if c not in root_comps and c != a_comp and c != b_comp]
            d_comp = random.Random(f"placebo|{s['task_id']}").choice(placebo_pool) if placebo_pool else None
            t2 = time.perf_counter()
            groups = {"A": [a_comp] if a_comp else None, "B": [b_comp], "C": [], "D": [d_comp] if d_comp else None,
                      "O": root_comps}
            for gname, comps in groups.items():
                if comps is None:
                    iv[gname] = None
                    continue
                k = await rerun(h, task, provider, config, seed, plan, comps, f"{run_id}-iv{gname}")
                iv[gname] = {"components": [list(c) for c in comps], "recovered": k == twin_key}
            # counterfactual re-ranking of M's top-3 distinct components (+ pair for multi-root)
            seen, cf = [], []
            for c in m.ranked_candidates:
                comp = component_of_span(by_id[c.span_id])
                if comp in seen:
                    continue
                seen.append(comp)
                k = await rerun(h, task, provider, config, seed, plan, [comp], f"{run_id}-cf")
                cf.append((c, comp, k == twin_key))
                if len(seen) == 3:
                    break
            pair_rec = None
            if len(seen) >= 2 and not any(x[2] for x in cf):
                pair_rec = (await rerun(h, task, provider, config, seed, plan, seen[:2], f"{run_id}-cfpair")) == twin_key
            iv["cost_ms"] = (time.perf_counter() - t2) * 1000
            iv["n_reruns"] = sum(1 for g in groups.values() if g is not None) + len(cf) + (pair_rec is not None)
            ranked = [x[0] for x in sorted(cf, key=lambda x: (not x[2]))] + \
                [c for c in m.ranked_candidates if c not in [x[0] for x in cf]]
            if any(x[2] for x in cf):
                st, cset = "ATTRIBUTED", []
            elif pair_rec:
                st, cset = "CANDIDATE_SET", [cf[0][0].span_id, cf[1][0].span_id]
            else:
                st, cset = m.attribution_status, list(m.candidate_set)
            cfr = AttributionResult("M_robust_T1+cf", m.method_version + "+cf", st,
                                    [RankedCandidate(**x.__dict__) for x in ranked], m.confidence,
                                    m.supporting_evidence, m.conflicting_evidence,
                                    None if st in ("ATTRIBUTED", "CANDIDATE_SET") else m.abstention_reason,
                                    cset, m.non_fatal_anomalies, "T1+intervention")
            att["M_robust_T1+cf"] = cfr
            scores["M_robust_T1+cf"] = score(cfr.as_dict(), gtrec)
            iv["cf_single_recovered"] = [x[2] for x in cf]
            iv["cf_pair_recovered"] = pair_rec
        tok = [x["input_tokens"] for x in data.spans if x["input_tokens"] is not None]
        records.append({
            "sample_id": s["sample_id"], "task_id": s["task_id"], "workflow": dom, "template_id": s["template_id"],
            "trace_id": res.trace_id, "category": plan["category"], "gt": gtrec,
            "outcome": res.result.outcome, "expected_outcome": s["expected"]["outcome"], "status": res.status,
            "main_ms": main_ms, "input_tokens": sum(tok) if tok else None,
            "attribution": {k: {"status": v.attribution_status, "confidence": v.confidence,
                                "top": [c.__dict__ for c in v.ranked_candidates[:3]],
                                "candidate_set": v.candidate_set, "abstention_reason": v.abstention_reason}
                            for k, v in att.items()},
            "scores": scores, "latency": lat, "interventions": iv or None,
        })
        if progress:
            sc = scores.get("M_robust_T1") or {}
            print(f"[{split}] {i + 1}/{len(samples)} {s['sample_id']} {plan['category']} -> {task_class} "
                  f"M={sc.get('hit1', sc.get('fp', sc.get('misattr')))} B0={(scores.get('B0_graph_v1.0') or {}).get('hit1')}",
                  file=sys.stderr, flush=True)
    row = {"id": run_id, "name": name, "split": split, "dataset_version": generator.version(split), "git_sha": git_sha(),
           "config": {"provider": provider.name, "model": provider.model, "mock": provider.is_mock, "seed": seed,
                      "runtime_config": config.as_dict(), "interventions": interventions, "twin_repeats": twin_repeats,
                      "limit": limit, "subset_seed": subset_seed, "robust_cfg": rcfg, "fact_provider": facts.info(),
                      "harness_db": h.store.engine.url.render_as_string(hide_password=True),
                      "benchmark_version": "v3", "evaluation_status": "provisional", "human_approved": False},
           "summary": {"n_records": len(records)}, "samples": records}
    out = PROJECT_ROOT / "experiments" / "v1.2" / "runs"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{run_id}.json").write_text(json.dumps(row, indent=1, default=str), encoding="utf-8", newline="\n")
    return row


async def llm_pass_v3(store: Store, run_path: Path, provider: ModelProvider, label: str, *, limit: int | None = None,
                      subset_seed: int | None = None, concurrency: int = 2, max_calls: int | None = None) -> dict:
    """Add an LLM-attribution baseline (llm-attr-v2 prompt, trace only = tier T0) to a stored v3 run.

    ``max_calls`` is a hard budget: no more provider calls than this are made (paid providers)."""
    import asyncio

    from ...attribution.llm_attr import llm_attribution
    from ...attribution.methods import Attribution

    row = json.loads(run_path.read_text(encoding="utf-8"))
    recs = [r for r in row["samples"] if r["gt"]["task_class"] != "unstable"]
    if subset_seed is not None and limit:
        recs = random.Random(subset_seed).sample(recs, min(limit, len(recs)))
    elif limit:
        recs = recs[:limit]
    if max_calls is not None:
        recs = recs[:max_calls]
    sem = asyncio.Semaphore(concurrency)
    usage_tot = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "errors": 0}

    async def one(r):
        async with sem:
            data = TraceData.load(store, r["trace_id"])
            try:
                a, usage = await llm_attribution(data, provider)
            except Exception as exc:  # recorded, never a hit
                a, usage = Attribution("llm", "llm-attr-v2", "unknown", [], {}), {"error": f"{type(exc).__name__}: {exc}"}
                usage_tot["errors"] += 1
            usage_tot["calls"] += 1
            usage_tot["input_tokens"] += usage.get("input_tokens") or 0
            usage_tot["output_tokens"] += usage.get("output_tokens") or 0
            res = from_legacy(a, data.spans)
            res.method = label
            r["scores"][label] = score(res.as_dict(), r["gt"])
            r["attribution"][label] = {"status": res.attribution_status, "confidence": res.confidence,
                                       "top": [c.__dict__ for c in res.ranked_candidates[:3]], "candidate_set": [],
                                       "abstention_reason": res.abstention_reason, "usage": {
                                           k: usage.get(k) for k in ("model", "input_tokens", "output_tokens",
                                                                     "latency_ms", "parse_status", "error")}}

    await asyncio.gather(*(one(r) for r in recs))
    row["config"].setdefault("llm_attribution", {})[label] = {"provider": provider.name, "model": provider.model,
                                                             "n": len(recs), "subset_seed": subset_seed,
                                                             "usage": usage_tot}
    run_path.write_text(json.dumps(row, indent=1, default=str), encoding="utf-8", newline="\n")
    return usage_tot
