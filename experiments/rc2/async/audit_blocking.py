"""Audit: which synchronous database calls run ON the asyncio event loop (they block every coroutine of the process)?

Executes the real code paths with SyncDbOnLoopDetector installed:
  * worker path: enqueue -> Worker claims -> handler runs a mock task -> heartbeat -> complete
  * API path: the hot endpoints through the ASGI app (sync ``def`` routes run in the thread pool and are therefore
    NOT counted; async routes, middleware and lifespan code are)
Writes experiments/rc2/async/audit_blocking_<label>.json.

    PYTHONPATH=src python experiments/rc2/async/audit_blocking.py --label before
"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import tempfile
import time
from pathlib import Path

import httpx
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from agent_observability.api.app import create_app
from agent_observability.config import Settings
from agent_observability.context import build_context
from agent_observability.observability.loopguard import SyncDbOnLoopDetector
from agent_observability.queue.handlers import make_handlers
from agent_observability.queue.store import QueueStore
from agent_observability.queue.worker import Worker
from agent_observability.security.identity import IdentityStore

OUT = Path(__file__).resolve().parent
REQ = "Plan a 3-day trip from Shanghai to Kyoto for 2 travelers with a total budget of 3000 USD. Interests: food."


def otlp(n: int = 20) -> bytes:
    req = ExportTraceServiceRequest()
    ss = req.resource_spans.add().scope_spans.add()
    tid = bytes.fromhex(secrets.token_hex(16))
    for _ in range(n):
        sp = ss.spans.add()
        sp.trace_id, sp.span_id, sp.name = tid, bytes.fromhex(secrets.token_hex(8)), "s"
        sp.start_time_unix_nano, sp.end_time_unix_nano = time.time_ns(), time.time_ns() + 1
    return req.SerializeToString()


async def worker_path(ctx, det: SyncDbOnLoopDetector, n_tasks: int) -> dict:
    qs = QueueStore(ctx.store)
    ids = [qs.enqueue("run_task", {"request": REQ}, tenant_key="acme")["id"] for _ in range(n_tasks)]
    w = Worker(qs, make_handlers(ctx), concurrency=2, worker_id="audit", poll_s=0.05)
    det.hits.clear()
    det.statements.clear()
    t0 = time.perf_counter()
    stop = asyncio.Event()
    task = asyncio.create_task(w.run(stop))
    while time.perf_counter() - t0 < 120:
        done = await asyncio.to_thread(lambda: sum(qs.get(i)["status"] == "succeeded" for i in ids))
        if done == n_tasks:
            break
        await asyncio.sleep(0.1)
    stop.set()
    await task
    return {"tasks": n_tasks, "wall_s": round(time.perf_counter() - t0, 2), "blocking_statements": det.total,
            "per_task": round(det.total / n_tasks, 1), "by_call_site": det.hits.most_common(40),
            "by_statement": det.statements.most_common(20)}


async def api_path(ctx, det: SyncDbOnLoopDetector) -> dict:
    idn = IdentityStore(ctx.store)
    idn.create_tenant("acme")
    sa = idn.create_principal("service_account", "op", home_tenant_id="acme")
    idn.bind(sa["id"], "acme", "tenant_admin", None)  # broad rights: every route of the audit is reachable
    tok = idn.issue_token(sa["id"], "acme")[0]
    h = {"authorization": f"Bearer {tok}"}
    app = create_app(ctx)
    res = {}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        calls = [("GET /api/traces", lambda: c.get("/api/traces?limit=20", headers=h)),
                 ("GET /api/whoami", lambda: c.get("/api/whoami", headers=h)),
                 ("POST /api/v2/work", lambda: c.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": REQ}},
                                                      headers=h)),
                 ("POST /v1/traces", lambda: c.post("/v1/traces", content=otlp(),
                                                    headers={**h, "content-type": "application/x-protobuf"})),
                 ("GET /api/ready", lambda: c.get("/api/ready"))]
        run = (await c.post("/api/runs", json={"request": REQ}, headers=h)).json()
        tid = run["trace_id"]
        full = (await c.get(f"/api/traces/{tid}", headers=h)).json()
        tool_span = next(s["span_id"] for s in full["spans"] if s["span_kind"] == "tool")
        calls += [("POST /api/runs", lambda: c.post("/api/runs", json={"request": REQ}, headers=h)),
                  ("POST /api/traces/{id}/evaluate", lambda: c.post(f"/api/traces/{tid}/evaluate", json={}, headers=h)),
                  ("POST /api/traces/{id}/replay recorded",
                   lambda: c.post(f"/api/traces/{tid}/replay", json={"mode": "recorded"}, headers=h)),
                  ("POST /api/traces/{id}/replay reexecute",
                   lambda: c.post(f"/api/traces/{tid}/replay", json={"mode": "reexecute"}, headers=h)),
                  ("POST /api/traces/{id}/counterfactual",
                   lambda: c.post(f"/api/traces/{tid}/counterfactual", json={"span_id": tool_span}, headers=h))]
        for name, fn in calls:
            await fn()  # warm-up
            det.hits.clear()
            det.statements.clear()
            r = await fn()
            res[name] = {"status": r.status_code, "blocking_statements": det.total, "by_call_site": det.hits.most_common(10)}
    return res


async def main_async(label: str, n_tasks: int) -> dict:
    d = tempfile.mkdtemp()
    ctx = build_context(Settings(db_url=f"sqlite:///{d}/a.db", ground_truth_db_url=f"sqlite:///{d}/g.db",
                                 inprocess_worker=False, auth_mode="token"))
    det = SyncDbOnLoopDetector().install(ctx.store.engine, ctx.gt_store.engine)
    return {"label": label, "worker": await worker_path(ctx, det, n_tasks), "api": await api_path(ctx, det)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--tasks", type=int, default=4)
    a = ap.parse_args()
    rep = asyncio.run(main_async(a.label, a.tasks))
    (OUT / f"audit_blocking_{a.label}.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    w = rep["worker"]
    print(f"worker: {w['blocking_statements']} blocking statements for {w['tasks']} tasks ({w['per_task']}/task)")
    for site, n in w["by_call_site"][:25]:
        print(f"   {n:5d}  {site}")
    for k, v in rep["api"].items():
        print(f"api {k}: status {v['status']}, blocking statements {v['blocking_statements']} {v['by_call_site'][:3]}")


if __name__ == "__main__":
    main()
