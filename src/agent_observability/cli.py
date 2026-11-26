"""Command line interface: ``mao <command>`` (or ``python -m agent_observability``)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any

from .context import build_context


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def cmd_serve(args) -> int:
    import uvicorn

    uvicorn.run("agent_observability.api.app:create_app", factory=True, host=args.host, port=args.port, log_level="info")
    return 0


def cmd_run(args) -> int:
    from .fault_injection.injector import FaultInjector, FaultSpec
    from .providers import make_provider
    from .runtime.contracts import TaskInput
    from .runtime.runner import RunOptions, run_task
    from .utils import new_id

    ctx = build_context()
    specs = [FaultSpec.from_dict(f) for f in json.loads(args.faults)] if args.faults else []
    inj = FaultInjector(specs, seed=args.seed, gt_store=ctx.gt_store) if specs else None
    task = TaskInput(task_id=args.task_id or f"cli-{new_id()[:8]}", scenario_id=args.scenario, request=args.request)
    res = asyncio.run(run_task(ctx.tel, ctx.store, task, RunOptions(
        provider=make_provider(ctx.settings, args.provider), seed=args.seed, interceptor=inj)))
    ctx.tel.flush()
    _print({"trace_id": res.trace_id, "status": res.status, "outcome": res.result.outcome, "reason": res.result.reason,
            "duration_ms": round(res.duration_ms, 1)})
    return 0


def cmd_datasets(args) -> int:
    from .benchmark import datasets
    from .tools import catalog_gen

    catalog_gen.main()
    datasets.main()
    return 0


def cmd_benchmark(args) -> int:
    from .benchmark.gate import gates_hash
    from .benchmark.runner import run_benchmark
    from .evaluation.judge import PlanQualityJudge
    from .providers import make_provider
    from .runtime.orchestrator import RuntimeConfig

    ctx = build_context()
    provider = make_provider(ctx.settings, args.provider)
    judges = [PlanQualityJudge(make_provider(ctx.settings, args.judge_provider))] if args.judge else []
    cfg = RuntimeConfig(**json.loads(args.runtime_config)) if args.runtime_config else RuntimeConfig()
    row = asyncio.run(run_benchmark(
        ctx.store, ctx.gt_store, ctx.tel, split=args.split, provider=provider,
        seeds=[int(s) for s in args.seeds.split(",")], name=args.name or f"{args.split}-{provider.name}",
        config=cfg, with_counterfactual=args.cf, judges=judges, limit=args.limit, gates_hash=gates_hash(),
        progress=True))
    s = row["summary"]
    _print({"run_id": row["id"], "dataset_version": row["dataset_version"], "git_sha": row["git_sha"],
            "n_records": s["n_records"],
            "task_success": s["metrics"].get("task_success", {}).get("pass_rate"),
            "attribution": {m: {k: v[k] for k in ("top1", "top3", "mrr", "false_positive_rate_clean", "unknown_rate_faulty")}
                            for m, v in s["attribution"].items()},
            "latency_ms": s["latency_ms"], "file": f"experiments/runs/{row['id']}.json"})
    return 0


def cmd_benchmark2(args) -> int:
    from .benchmark.runner_v2 import run_v2
    from .providers import make_provider

    ctx = build_context()
    row = asyncio.run(run_v2(ctx.store, ctx.gt_store, ctx.tel, split=args.split,
                             provider=make_provider(ctx.settings, args.provider), seed=args.seed,
                             name=args.name or f"{args.split}-{args.provider}", with_cf=args.cf, limit=args.limit,
                             noise_rate=args.noise, progress=False))
    _print({"run_id": row["id"], "dataset_version": row["dataset_version"], "n_tasks": len(row["samples"]),
            "file": f"experiments/runs/{row['id']}.json"})
    return 0


def cmd_audit2(args) -> int:
    from .benchmark.audit_v2 import run_audit_v2

    res = run_audit_v2()
    _print(res)
    return 0 if res["passed"] else 1


def cmd_retention(args) -> int:
    ctx = build_context()
    _print(ctx.store.apply_retention(args.days, args.mode))
    return 0


def cmd_gate(args) -> int:
    from .benchmark.gate import compare_runs, load_gates

    ctx = build_context()
    b, c = ctx.store.get_benchmark_run(args.baseline), ctx.store.get_benchmark_run(args.candidate)
    if not b or not c:
        print("unknown benchmark run id", file=sys.stderr)
        return 2
    from pathlib import Path

    from .benchmark.gate import gates_hash
    gp = Path(args.gates) if args.gates else None
    gates = load_gates(gp) if gp else load_gates()
    res = compare_runs(b, c, gates, expected_gates_hash=gates_hash(gp) if gp else None)
    _print(res)
    return 0 if res["passed"] else 1


def cmd_audit(args) -> int:
    from .benchmark.audit import run_audit

    res = run_audit()
    _print(res)
    return 0 if res["passed"] else 1


def cmd_eval(args) -> int:
    from .evaluation.engine import evaluate_trace

    ctx = build_context()
    res = asyncio.run(evaluate_trace(ctx.store, args.trace_id, None))
    _print([{k: r[k] for k in ("category", "metric", "verdict", "score")} for r in res["results"]])
    return 0


def cmd_attribute(args) -> int:
    from .attribution.methods import attribute

    ctx = build_context()
    _print(attribute(ctx.store, args.trace_id, args.method).as_dict())
    return 0


def cmd_replay(args) -> int:
    from .providers import make_provider
    from .replay import engine

    ctx = build_context()
    if args.mode == "event":
        res = engine.event_replay(ctx.store, args.trace_id)
        res = {**res, "steps": res["steps"][: args.max_steps]}
    elif args.mode == "recorded":
        res = asyncio.run(engine.recorded_replay(ctx.tel, ctx.store, args.trace_id))
    else:
        res = asyncio.run(engine.reexecute(ctx.tel, ctx.store, args.trace_id, make_provider(ctx.settings, args.provider),
                                           args.checkpoint))
    _print(res)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="mao", description="Multi-agent observability & evaluation platform")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(fn=cmd_serve)
    s = sub.add_parser("run")
    s.add_argument("--request", required=True)
    s.add_argument("--provider", default=None)
    s.add_argument("--faults", default=None, help="JSON list of fault specs")
    s.add_argument("--seed", type=int, default=1)
    s.add_argument("--scenario", default="custom")
    s.add_argument("--task-id", default=None)
    s.set_defaults(fn=cmd_run)
    s = sub.add_parser("datasets")
    s.set_defaults(fn=cmd_datasets)
    s = sub.add_parser("benchmark")
    s.add_argument("--split", default="dev", choices=["dev", "calibration", "test", "stress"])
    s.add_argument("--seeds", default="1,2,3")
    s.add_argument("--provider", default="mock")
    s.add_argument("--name", default=None)
    s.add_argument("--cf", action="store_true", help="also run graph+counterfactual re-ranking (real re-execution)")
    s.add_argument("--judge", action="store_true")
    s.add_argument("--judge-provider", default="mock")
    s.add_argument("--limit", type=int, default=None)
    s.add_argument("--runtime-config", default=None, help="JSON overrides for RuntimeConfig")
    s.set_defaults(fn=cmd_benchmark)
    s = sub.add_parser("gate")
    s.add_argument("--baseline", required=True)
    s.add_argument("--candidate", required=True)
    s.add_argument("--gates", default=None, help="gates YAML (default experiments/gates.yaml; v2: experiments/gates_v2.yaml)")
    s.set_defaults(fn=cmd_gate)
    s = sub.add_parser("benchmark2", help="benchmark v2 (one record per independent task)")
    s.add_argument("--split", default="dev2", choices=["dev2", "cal2", "eval2"])
    s.add_argument("--provider", default="mock")
    s.add_argument("--seed", type=int, default=1)
    s.add_argument("--name", default=None)
    s.add_argument("--cf", action="store_true")
    s.add_argument("--limit", type=int, default=None)
    s.add_argument("--noise", type=float, default=0.0)
    s.set_defaults(fn=cmd_benchmark2)
    s = sub.add_parser("audit2")
    s.set_defaults(fn=cmd_audit2)
    s = sub.add_parser("retention")
    s.add_argument("--days", type=float, required=True)
    s.add_argument("--mode", default="payloads", choices=["payloads", "delete"])
    s.set_defaults(fn=cmd_retention)
    s = sub.add_parser("audit")
    s.set_defaults(fn=cmd_audit)
    s = sub.add_parser("eval")
    s.add_argument("trace_id")
    s.set_defaults(fn=cmd_eval)
    s = sub.add_parser("attribute")
    s.add_argument("trace_id")
    s.add_argument("--method", default="graph", choices=["graph", "earliest_error", "last_error"])
    s.set_defaults(fn=cmd_attribute)
    s = sub.add_parser("replay")
    s.add_argument("trace_id")
    s.add_argument("--mode", default="event", choices=["event", "recorded", "reexecute"])
    s.add_argument("--provider", default="mock")
    s.add_argument("--checkpoint", default=None)
    s.add_argument("--max-steps", type=int, default=50)
    s.set_defaults(fn=cmd_replay)
    args = p.parse_args(argv)
    return int(args.fn(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
