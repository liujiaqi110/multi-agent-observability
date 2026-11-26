"""Concurrent-run stability: many simultaneous multi-agent runs through the live HTTP API (SQLite WAL),
mixing workflows and fault plans. Every trace must be complete, valid and isolated."""

from __future__ import annotations

import asyncio
import os
import socket
import threading
import time

import httpx
import uvicorn

from agent_observability.api.app import create_app
from agent_observability.benchmark import datasets_v2
from agent_observability.config import Settings
from agent_observability.context import build_context
from agent_observability.telemetry.validation import validate_trace

N = int(os.environ.get("MAO_CONCURRENCY_N", "40"))


async def test_concurrent_api_runs(tmp_path):
    ctx = build_context(Settings(db_url=f"sqlite:///{(tmp_path / 'c.db').as_posix()}",
                                 ground_truth_db_url=f"sqlite:///{(tmp_path / 'g.db').as_posix()}"))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(create_app(ctx), host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    while not srv.started:
        time.sleep(0.05)
    samples, _ = datasets_v2.load("dev2")
    picks = [samples[(i * 7) % len(samples)] for i in range(N)]
    t0 = time.perf_counter()
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=120) as c:
        rs = await asyncio.gather(*(c.post("/api/runs", json={"split": "dev2", "sample_id": p["sample_id"]})
                                    for p in picks))
        health = (await c.get("/api/health")).json()
    wall = time.perf_counter() - t0
    srv.should_exit = True
    th.join(timeout=10)
    assert all(r.status_code == 200 for r in rs), [r.text for r in rs if r.status_code != 200][:3]
    tids = [r.json()["trace_id"] for r in rs]
    assert len(set(tids)) == N
    for tid, p in zip(tids, picks, strict=True):
        v = validate_trace(ctx.store, tid)
        assert v["valid"], (p["sample_id"], v["problems"][:3])
        t = ctx.store.get_trace(tid)
        assert t["workflow"] == p["workflow"] and t["status"] in ("completed", "failed")
        assert {s["trace_id"] for s in ctx.store.get_spans(tid)} == {tid}
    assert health["span_persistence_failures"] == 0
    assert ctx.store.duplicate_span_exports == 0
    print(f"{N} concurrent runs in {wall:.2f}s")
