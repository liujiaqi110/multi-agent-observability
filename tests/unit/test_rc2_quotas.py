"""rc.2 P0: producer-side backpressure in the orchestrator and the resource quotas
(spans per trace, API in-flight requests) + evaluation as a work item."""

from __future__ import annotations

import asyncio
import random

import httpx
import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from agent_observability.api.inflight import InflightLimitMiddleware
from agent_observability.queue.handlers import make_handlers
from agent_observability.queue.store import QueueStore
from agent_observability.queue.worker import Worker
from agent_observability.runtime.contracts import TaskInput
from agent_observability.runtime.runner import RunOptions, run_task
from agent_observability.storage.aio import AsyncDB
from agent_observability.telemetry.core import SpanLimitExceeded, Telemetry
from agent_observability.telemetry.otlp import ingest_otlp_async
from agent_observability.telemetry.writer import TraceWriter

from ..conftest import NORMAL_REQUEST


def _task(i: int) -> TaskInput:
    return TaskInput(task_id=f"t{i}", scenario_id="quota", request=NORMAL_REQUEST)


# ------------------------------------------------------------------ backpressure
async def test_orchestrator_admit_bounds_the_writer_buffer(ctx, mock, monkeypatch):
    """20 concurrent runs against a slow writer (max_pending=40). Without the producer-side admit() points the buffer
    peaked at 780 of 860 operations (scratch probe, rc.2); with them it stays a small multiple of the cap."""
    ctx.tel.writer_options = {"max_pending": 40}
    orig = TraceWriter._write

    async def slow(self, tenant, batch):
        await asyncio.sleep(0.02)
        return await orig(self, tenant, batch)

    monkeypatch.setattr(TraceWriter, "_write", slow)
    res = await asyncio.gather(*[run_task(ctx.tel, ctx.store, _task(i), RunOptions(provider=mock, seed=i))
                                 for i in range(20)])
    w = ctx.tel.writer(create=False)
    assert {r.status for r in res} == {"completed"}
    assert w.stats.poisoned == 0 and w.pending == 0
    assert w.stats.max_pending <= w.stats.submitted * 0.4, (w.stats.max_pending, w.stats.submitted)
    for r in res:  # nothing dropped: every run's trace is complete in the database
        assert ctx.store.get_trace(r.trace_id)["status"] == "completed"
    await ctx.tel.close_writer()


async def test_admit_suspends_producers_until_drained(ctx):
    w = ctx.tel.writer()
    w._closing = False
    w.pending = w.high_water  # simulate a full buffer
    waiter = asyncio.create_task(ctx.tel.admit())
    await asyncio.sleep(0.05)
    assert not waiter.done()  # producer is suspended
    w.pending = 0
    async with w._changed:
        w._changed.notify_all()
    await asyncio.wait_for(waiter, 1.0)
    await ctx.tel.close_writer()


# ------------------------------------------------------------------ spans per trace
def test_span_limit_in_the_sdk(ctx):
    tel = Telemetry(ctx.store, async_writes=False, max_spans_per_trace=3)
    with tel.span("root", agent_id="a", operation="o", new_trace=True) as root:
        with tel.span("c1", agent_id="a", operation="o"):
            pass
        with tel.span("c2", agent_id="a", operation="o"):
            pass
        with pytest.raises(SpanLimitExceeded):
            with tel.span("c3", agent_id="a", operation="o"):
                pass
        tid = root.trace_id
    with tel.span("other", agent_id="a", operation="o", new_trace=True) as other:  # other traces unaffected
        assert other.trace_id != tid
    tel.shutdown()


async def test_span_limit_fails_the_run_explicitly(ctx, mock):
    ctx.tel.max_spans_per_trace = 10
    r = await run_task(ctx.tel, ctx.store, _task(0), RunOptions(provider=mock, seed=1))
    assert r.result.outcome == "failed"
    assert r.result.reason.startswith("span_limit_exceeded"), r.result.reason
    assert len(ctx.store.get_spans(r.trace_id)) <= 10
    await ctx.tel.close_writer()


def _otlp(trace_hex: str, span_ids: list[str]) -> bytes:
    req = ExportTraceServiceRequest()
    ss = req.resource_spans.add().scope_spans.add()
    for sid in span_ids:
        sp = ss.spans.add()
        sp.trace_id, sp.span_id, sp.name = bytes.fromhex(trace_hex), bytes.fromhex(sid), "s"
        sp.start_time_unix_nano, sp.end_time_unix_nano = 1, 2
    return req.SerializeToString()


async def test_span_limit_on_otlp_ingest(tmp_path):
    db = AsyncDB(f"sqlite:///{(tmp_path / 'o.db').as_posix()}")
    from agent_observability.storage.store import Store

    Store(f"sqlite:///{(tmp_path / 'o.db').as_posix()}").engine.dispose()  # migrate
    t = "ab" * 16
    a = await ingest_otlp_async(db, _otlp(t, [f"{i:016x}" for i in range(1, 4)]), max_spans_per_trace=5)
    assert a["inserted"] == 3 and a["over_limit"] == 0
    b = await ingest_otlp_async(db, _otlp(t, [f"{i:016x}" for i in range(3, 9)]), max_spans_per_trace=5)
    # span 3 = duplicate; 4,5 fill the quota; 6,7,8 refused
    assert (b["duplicates"], b["inserted"], b["over_limit"], b["rejected"]) == (1, 2, 3, 3)
    c = await ingest_otlp_async(db, _otlp("cd" * 16, ["00000000000000aa"]), max_spans_per_trace=5)
    assert c["inserted"] == 1  # per trace, not global
    await db.dispose()


# ------------------------------------------------------------------ API in-flight
async def test_inflight_limit_returns_503_and_recovers():
    gate = asyncio.Event()

    async def slow(request):
        await gate.wait()
        return JSONResponse({"ok": True})

    async def health(request):
        return JSONResponse({"ok": True})

    mw = None

    def build():
        nonlocal mw
        app = Starlette(routes=[Route("/api/x", slow), Route("/api/health", health)])
        mw = InflightLimitMiddleware(app, limit=2)
        return mw

    app = build()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        busy = [asyncio.create_task(c.get("/api/x")) for _ in range(2)]
        await asyncio.sleep(0.05)
        r = await asyncio.wait_for(c.get("/api/x"), 2.0)  # refused at once, never queued behind the gate
        assert r.status_code == 503 and r.headers["retry-after"] == "1"
        assert r.json()["error"]["code"] == "overloaded"
        assert (await c.get("/api/health")).status_code == 200  # probes exempt while overloaded
        gate.set()
        assert [x.status_code for x in await asyncio.gather(*busy)] == [200, 200]
        assert (await c.get("/api/x")).status_code == 200  # recovered
    assert mw.inflight == 0 and mw.rejected == 1 and mw.max_seen == 2


# ------------------------------------------------------------------ evaluation as work
async def test_run_task_evaluate_after_enqueues_an_evaluate_job(ctx):
    qs = QueueStore(ctx.store, backoff_base_s=0.01, backoff_cap_s=0.05, rng=random.Random(1))
    run = qs.enqueue("run_task", {"request": NORMAL_REQUEST, "evaluate_after": True}, tenant_key="acme")
    w = Worker(qs, make_handlers(ctx), worker_id="t", concurrency=2, lease_s=5, heartbeat_s=0.05, poll_s=0.02,
               grace_s=2.0, reap_every_s=0.05, tel=ctx.tel)
    stop = asyncio.Event()
    task = asyncio.create_task(w.run(stop))
    for _ in range(200):
        await asyncio.sleep(0.05)
        r = qs.get(run["id"])
        ev_id = (r.get("result") or {}).get("evaluation_work_id") if r["status"] == "succeeded" else None
        if ev_id and qs.get(ev_id)["status"] in ("succeeded", "failed", "dead_letter"):
            break
    stop.set()
    await task
    r = qs.get(run["id"])
    assert r["status"] == "succeeded"
    ev = qs.get(r["result"]["evaluation_work_id"])
    assert ev["kind"] == "evaluate" and ev["tenant_key"] == "acme" and ev["status"] == "succeeded", ev
    tid = r["result"]["trace_id"]
    assert ev["result"]["trace_id"] == tid
    assert ctx.store.latest_evaluation_run(tid) == ev["result"]["evaluation_run_id"]
    await ctx.tel.close_writer()


async def test_evaluate_job_refuses_a_foreign_trace(ctx, mock):
    r = await run_task(ctx.tel, ctx.store, _task(0), RunOptions(provider=mock, seed=1, tenant_id="acme"))
    await ctx.tel.close_writer()
    qs = QueueStore(ctx.store)
    item = qs.enqueue("evaluate", {"trace_id": r.trace_id}, tenant_key="beta")
    w = Worker(qs, make_handlers(ctx), worker_id="t", concurrency=1, lease_s=5, heartbeat_s=0.05, poll_s=0.02,
               grace_s=1.0, reap_every_s=0.05)
    stop = asyncio.Event()
    task = asyncio.create_task(w.run(stop))
    for _ in range(100):
        await asyncio.sleep(0.05)
        if qs.get(item["id"])["status"] != "queued" and qs.get(item["id"])["status"] != "running":
            break
    stop.set()
    await task
    got = qs.get(item["id"])
    assert got["status"] == "failed" and "not found" in (got.get("error") or got.get("error_message") or ""), got
    assert ctx.store.latest_evaluation_run(r.trace_id) is None


# ------------------------------------------------------------------ model concurrency
class _SlowModel:
    name, model, is_mock, base_url = "fake", "m1", False, "http://x"

    def __init__(self):
        self.inflight = self.peak = 0

    async def complete(self, **kw):
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        await asyncio.sleep(0.02)
        self.inflight -= 1
        return "ok"


async def test_model_concurrency_quota_caps_calls_per_model():
    from agent_observability.providers.limits import limit_model_concurrency

    inner = _SlowModel()
    a, b = limit_model_concurrency(inner, 3), limit_model_concurrency(inner, 3)  # two wrappers, one shared quota
    out = await asyncio.gather(*[(a if i % 2 else b).complete(x=i) for i in range(12)])
    assert out == ["ok"] * 12
    assert inner.peak == 3 and a.stats["waited"] > 0 and a.stats["calls"] == 12


def test_model_quota_is_applied_by_make_provider_but_never_to_mock(tmp_path):
    from agent_observability.config import Settings
    from agent_observability.providers import make_provider
    from agent_observability.providers.limits import ConcurrencyLimitedProvider

    s = Settings(db_url="sqlite://", ground_truth_db_url="sqlite://", model_max_concurrency=2)
    assert isinstance(make_provider(s, "ollama"), ConcurrencyLimitedProvider)
    assert not isinstance(make_provider(s, "mock"), ConcurrencyLimitedProvider)
    s0 = Settings(db_url="sqlite://", ground_truth_db_url="sqlite://", model_max_concurrency=0)
    assert not isinstance(make_provider(s0, "ollama"), ConcurrencyLimitedProvider)
