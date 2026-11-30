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
    import os

    import uvicorn

    workers = int(os.environ.get("MAO_API_WORKERS", "1"))  # D-044: multi-process API (state lives in PostgreSQL)
    if workers > 1 and not os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        import tempfile

        # D-045: aggregate metrics over API processes; a fresh dir per start so stale process files never count
        os.environ["PROMETHEUS_MULTIPROC_DIR"] = tempfile.mkdtemp(prefix="mao-prom-")
    # D-060: on Windows uvicorn would pick the ProactorEventLoop for a single process, which async psycopg rejects
    loop = "asyncio:SelectorEventLoop" if sys.platform == "win32" else "auto"
    uvicorn.run("agent_observability.api.app:create_app", factory=True, host=args.host, port=args.port, log_level="info",
                workers=workers, loop=loop)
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

    from .benchmark.gate import GATES_PATH, gates_hash
    gp = Path(args.gates) if args.gates else GATES_PATH
    res = compare_runs(b, c, load_gates(gp), expected_gates_hash=gates_hash(gp))  # always enforced (R2-009)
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



def _worker_processes(args) -> int:
    """ADR-003 §2.3: N independent worker processes (own event loop, pools and TraceWriter each). The parent only
    supervises: it forwards SIGTERM/SIGINT (CTRL_BREAK on Windows) and waits for every child's graceful drain."""
    import os
    import signal
    import subprocess

    argv = [sys.executable, "-m", "agent_observability", "worker", "--processes", "1",
            "--concurrency", str(args.concurrency), "--lease", str(args.lease), "--heartbeat", str(args.heartbeat),
            "--poll", str(args.poll), "--grace", str(args.grace)]
    if args.kinds:
        argv += ["--kinds", args.kinds]
    if args.max_seconds:
        argv += ["--max-seconds", str(args.max_seconds)]
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    children = [subprocess.Popen(argv + (["--worker-id", f"{args.worker_id}-{i}"] if args.worker_id else []),
                                 creationflags=flags) for i in range(args.processes)]

    def forward(*_):
        for ch in children:
            if ch.poll() is None:
                ch.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)

    for sig in [signal.SIGINT, signal.SIGTERM] + ([signal.SIGBREAK] if hasattr(signal, "SIGBREAK") else []):
        signal.signal(sig, forward)
    codes = [ch.wait() for ch in children]
    return max(codes) if codes else 0


def cmd_worker(args) -> int:
    """Separate worker process (ADR-002). SIGINT/SIGTERM -> stop claiming, drain, release leases."""
    import logging
    import signal

    if args.processes > 1:
        return _worker_processes(args)

    from .observability.loopguard import LoopLagMonitor
    from .queue.handlers import make_handlers
    from .queue.store import AsyncQueueStore
    from .queue.worker import Worker
    from .storage.aio import AsyncDB

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    ctx = build_context()
    problems = ctx.settings.production_problems()
    problems = [p for p in problems if "INPROCESS_WORKER" not in p]
    if problems:
        _print({"error": "unsafe production configuration", "problems": problems})
        return 2
    if not ctx.settings.auto_migrate:
        from .storage import migrations

        st = migrations.status(ctx.store.engine)
        if not st["at_head"]:
            _print({"error": "database not at migration head; run `mao db migrate`", "status": st})
            return 2
    handlers = make_handlers(ctx)
    kinds = [k for k in (args.kinds.split(",") if args.kinds else handlers) if k in handlers]
    import os

    tenant_cap = int(os.environ.get("MAO_TENANT_MAX_RUNNING") or 0) or None  # ADR-003 §2.5 tenant quota
    holder: dict = {}

    async def main_loop() -> dict:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        # ADR-003: asynchronous queue driver + this loop's TraceWriter; nothing synchronous on the loop
        db = AsyncDB(ctx.settings.db_url)
        w = Worker(AsyncQueueStore(db, max_running_per_tenant=tenant_cap), {k: handlers[k] for k in kinds},
                   worker_id=args.worker_id, concurrency=args.concurrency, lease_s=args.lease,
                   heartbeat_s=args.heartbeat, poll_s=args.poll, grace_s=args.grace, tel=ctx.tel)
        holder["w"] = w
        ctx.tel.writer(db=db)  # start the writer before the first claim; shares the async pool
        lag = LoopLagMonitor().start()
        sigs = [signal.SIGINT, signal.SIGTERM] + ([signal.SIGBREAK] if hasattr(signal, "SIGBREAK") else [])
        for sig in sigs:  # Windows: CTRL_BREAK_EVENT arrives as SIGBREAK (graceful stop of a console process)
            try:
                loop.add_signal_handler(sig, stop.set)
            except (NotImplementedError, RuntimeError):  # Windows: fall back to signal.signal
                signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
        if args.max_seconds:
            loop.call_later(args.max_seconds, stop.set)
        try:
            stats = await w.run(stop)
        finally:
            await lag.stop()
            await ctx.tel.close_writer()  # drain: every accepted trace write is committed before exit
            await db.dispose()
        return {**stats, "max_loop_lag_ms": round(lag.max_lag * 1000, 1), "loop_lag_over_100ms": lag.over_100ms}

    stats = asyncio.run(main_loop())
    ctx.tel.flush()
    _print({"worker": holder["w"].id, "stats": stats})
    return 0


def cmd_db(args) -> int:
    from sqlalchemy import create_engine

    from .config import Settings
    from .storage import migrations

    settings = Settings.from_env()
    engine = create_engine(settings.db_url, future=True)
    if args.action == "migrate":
        ran = migrations.migrate(engine)
        _print({"applied": ran, "status": migrations.status(engine)})
    else:
        _print(migrations.status(engine))
    return 0


def cmd_queue(args) -> int:
    from .queue.store import QueueStore

    ctx = build_context()
    qs = QueueStore(ctx.store)
    if args.action == "reap":
        _print(qs.reap(actor="cli"))
    elif args.action == "depth":
        _print(qs.depth())
    elif args.action == "requeue":
        qs.requeue_dead_letter(args.item, actor=args.actor, reason=args.reason)
        _print({"requeued": args.item})
    return 0


def cmd_admin(args) -> int:
    """Identity bootstrap and break-glass operations (run on the server; prints a token ONCE)."""
    from .security.identity import IdentityError, IdentityStore

    ctx = build_context()
    idn = IdentityStore(ctx.store)
    if args.action == "bootstrap":
        from sqlalchemy import select

        from .storage import schema

        with ctx.store.engine.connect() as c:
            exists = c.execute(select(schema.role_bindings).where(schema.role_bindings.c.role == "platform_admin")).first()
        if exists and not args.force:
            _print({"error": "a platform admin already exists; use --force to add another (audited)"})
            return 2
        pr = idn.create_principal("user", args.name, issuer=args.issuer, subject=args.subject or args.name)
        idn.bind(pr["id"], "*", "platform_admin", created_by="cli-bootstrap")
        raw, meta = idn.issue_token(pr["id"], "*", ttl_s=args.ttl_days * 86400, created_by="cli-bootstrap")
        from .security.audit import AuditLog

        AuditLog(ctx.store).write(action="cli admin bootstrap", result="allow", actor_id="cli", actor_kind="cli",
                                  tenant_id=None, object_type="principal", object_id=pr["id"])
        _print({"principal_id": pr["id"], "token": raw, "token_id": meta["id"], "expires_ns": meta["expires_ns"],
                "note": "shown once; store it in a secret manager"})
    elif args.action == "issue-metrics-token":  # D-078: least privilege for Prometheus
        pr = idn.create_principal("service_account", args.name)
        idn.bind(pr["id"], "*", "metrics_reader", created_by="cli-metrics-token")
        raw, meta = idn.issue_token(pr["id"], "*", scopes=["metrics:read"], ttl_s=args.ttl_days * 86400,
                                    created_by="cli-metrics-token")
        from .security.audit import AuditLog

        AuditLog(ctx.store).write(action="cli admin issue-metrics-token", result="allow", actor_id="cli",
                                  actor_kind="cli", tenant_id=None, object_type="principal", object_id=pr["id"])
        _print({"principal_id": pr["id"], "token": raw, "token_id": meta["id"], "expires_ns": meta["expires_ns"],
                "permissions": ["metrics:read"], "note": "shown once; store it in the scraper's secret"})
    elif args.action == "create-tenant":
        try:
            _print(idn.create_tenant(args.tenant))
        except IdentityError as exc:
            _print({"error": str(exc)})
            return 2
    elif args.action == "revoke-token":
        idn.revoke(args.token_id)
        _print({"revoked": args.token_id})
    return 0

def main(argv: list[str] | None = None) -> int:
    from .aio_compat import install_event_loop_policy

    install_event_loop_policy()  # D-060 (Windows): async psycopg needs the selector event loop
    p = argparse.ArgumentParser(prog="mao", description="Multi-agent observability & evaluation platform")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("admin", help="identity bootstrap / break-glass (v1.4)")
    s.add_argument("action", choices=["bootstrap", "create-tenant", "revoke-token", "issue-metrics-token"])
    s.add_argument("--name", default="platform-admin")
    s.add_argument("--issuer", default=None)
    s.add_argument("--subject", default=None)
    s.add_argument("--tenant", default=None)
    s.add_argument("--token-id", default=None)
    s.add_argument("--ttl-days", type=float, default=30)
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_admin)
    s = sub.add_parser("worker", help="durable-queue worker process (v1.3)")
    s.add_argument("--concurrency", type=int, default=2, help="task coroutines per process")
    s.add_argument("--processes", type=int, default=1, help="independent worker processes (ADR-003)")
    s.add_argument("--kinds", default="")
    s.add_argument("--worker-id", default=None)
    s.add_argument("--lease", type=float, default=30.0)
    s.add_argument("--heartbeat", type=float, default=5.0)
    s.add_argument("--poll", type=float, default=0.5)
    s.add_argument("--grace", type=float, default=20.0)
    s.add_argument("--max-seconds", type=float, default=None)
    s.set_defaults(fn=cmd_worker)
    s = sub.add_parser("db", help="schema migrations (v1.3)")
    s.add_argument("action", choices=["migrate", "status"])
    s.set_defaults(fn=cmd_db)
    s = sub.add_parser("queue", help="queue operations (v1.3)")
    s.add_argument("action", choices=["reap", "depth", "requeue"])
    s.add_argument("--item")
    s.add_argument("--actor", default="cli")
    s.add_argument("--reason", default="")
    s.set_defaults(fn=cmd_queue)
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
