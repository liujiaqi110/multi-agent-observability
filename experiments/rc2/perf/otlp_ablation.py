"""rc.2 P2: attribute the OTLP P50 regression (M0 rc.1 ~20-22 ms -> M1 rc.2 ~26-27 ms, flat across load levels,
while the tail improved). A constant offset at 25 rps points at a fixed per-request cost, not contention.

Candidates from the code / pg_stat_statements diff (M1 has 1800 extra ``SELECT spans.trace_id, count(*) ... GROUP BY``
= the P0 span-limit lookup, one per OTLP request; otherwise the same statements):
  F1  one extra round trip: the span-limit count query (P0 quota)
  F2  per-round-trip overhead of the async driver (SQLAlchemy greenlet + psycopg async) vs the sync driver in a thread
  F3  protobuf parsing + redaction (``_prepare``) now runs on the event loop (rc.1: in the thread pool)

In-process against the isolated PG test instance (no HTTP, no auth, no other load), sequential requests with the
frozen loadtest payload (``otlp_batch(20)``), after warm-up. Variants:
  prepare_only            F3 cost alone (CPU, no DB)
  async_current           rc.2 path: ingest_otlp_async (span limit on)
  async_no_span_limit     rc.2 path with max_spans_per_trace=0 (removes F1)
  sync_thread_current     the same transaction body on the sync driver via asyncio.to_thread (rc.1 execution model)
  sync_thread_no_limit    rc.1-equivalent: sync driver in a thread, no span-limit lookup
  roundtrip_async / roundtrip_sync_thread   ``SELECT 1`` cost per round trip (F2)
Round trips per request are counted with a cursor-execute listener.

    python experiments/rc2/perf/otlp_ablation.py --n 400 --out experiments/rc2/perf/runs/otlp-ablation-<label>.json
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments" / "rc2" / "async" / "p1"))


def _loadtest():
    # only otlp_batch() is used; the module reads these at import time (no request is sent to them)
    os.environ.setdefault("MAO_LOAD_URL", "http://127.0.0.1:9")
    os.environ.setdefault("MAO_LOAD_TOKEN", "unused")
    spec = importlib.util.spec_from_file_location("lt16", ROOT / "experiments" / "v1.6" / "loadtest.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)  # type: ignore[union-attr]
    return m


def stats(xs: list[float]) -> dict:
    xs = sorted(xs)
    q = lambda p: round(xs[min(len(xs) - 1, int(p * len(xs)))], 3)  # noqa: E731
    return {"n": len(xs), "p50_ms": q(0.5), "p95_ms": q(0.95), "p99_ms": q(0.99), "mean_ms": round(statistics.fmean(xs), 3)}


async def main_async(n: int, warm: int) -> dict:
    import common as C  # noqa: E402  (isolated-PG helpers of the P1 harness)
    from sqlalchemy import event, text

    from agent_observability.storage.aio import AsyncDB
    from agent_observability.storage.dual import run_async, run_sync
    from agent_observability.storage.store import Store
    from agent_observability.telemetry import otlp as O
    from agent_observability.telemetry.ingest_tx import tx_ingest_batch

    C.require_pg()
    C.reset_db()
    lt = _loadtest()
    adb = AsyncDB(C.URL)
    st = Store(C.URL)
    counter = {"n": 0}

    def on_exec(*_a, **_k):
        counter["n"] += 1

    event.listen(adb.engine.sync_engine, "before_cursor_execute", on_exec)
    event.listen(st.engine, "before_cursor_execute", on_exec)

    async def v_prepare():
        body, _ = lt.otlp_batch(20)
        t0 = time.perf_counter()
        O._prepare(body, "otlp", "default", None)
        return (time.perf_counter() - t0) * 1000

    def mk_async(limit):
        async def f():
            body, _ = lt.otlp_batch(20)
            t0 = time.perf_counter()
            await O.ingest_otlp_async(adb, body, tenant_id="default", max_spans_per_trace=limit)
            return (time.perf_counter() - t0) * 1000
        return f

    def mk_sync(limit):
        def work(body):
            rows, nt = O._prepare(body, "otlp", "default", None)
            return run_sync(st.engine, tx_ingest_batch(rows, "default", nt, True, limit))

        async def f():
            body, _ = lt.otlp_batch(20)
            t0 = time.perf_counter()
            await asyncio.to_thread(work, body)
            return (time.perf_counter() - t0) * 1000
        return f

    async def rt_async():
        t0 = time.perf_counter()
        await run_async(adb, _select1(), write=False)
        return (time.perf_counter() - t0) * 1000

    def _select1():
        yield ("scalar", text("SELECT 1"))
        return None

    async def rt_sync():
        t0 = time.perf_counter()
        await asyncio.to_thread(run_sync, st.engine, _select1(), False)
        return (time.perf_counter() - t0) * 1000

    variants = {"prepare_only": v_prepare, "async_current": mk_async(5000), "async_no_span_limit": mk_async(0),
                "sync_thread_current": mk_sync(5000), "sync_thread_no_limit": mk_sync(0),
                "roundtrip_async": rt_async, "roundtrip_sync_thread": rt_sync}
    res: dict = {}
    # interleave variants in rounds so drift (autovacuum, cache warm-up, table growth) hits all of them equally
    lat = {k: [] for k in variants}
    rts = {k: [] for k in variants}
    for f in variants.values():
        for _ in range(warm):
            await f()
    for _ in range(n):
        for k, f in variants.items():
            c0 = counter["n"]
            lat[k].append(await f())
            rts[k].append(counter["n"] - c0)
    for k in variants:
        res[k] = {**stats(lat[k]), "statements_per_request": round(statistics.fmean(rts[k]), 2)}
    await adb.dispose()
    st.engine.dispose()
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=400)
    ap.add_argument("--warm", type=int, default=30)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = Path(a.out)
    if out.exists():
        raise SystemExit(f"{out} exists (D-064)")
    from agent_observability.aio_compat import install_event_loop_policy

    install_event_loop_policy()
    t0 = time.time()
    r = {"meta": {"git_head": os.popen("git rev-parse HEAD").read().strip(), "n": a.n, "warm": a.warm,
                  "payload": "experiments/v1.6/loadtest.py otlp_batch(20)"}, "variants": asyncio.run(main_async(a.n, a.warm))}
    r["elapsed_s"] = round(time.time() - t0, 1)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(r, indent=1), encoding="utf-8")
    print(json.dumps(r["variants"], indent=1))
