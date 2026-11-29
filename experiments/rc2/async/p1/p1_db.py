"""rc.2 P1 database-side experiments (in-process, isolated PostgreSQL test instance).

    python p1_db.py writer_faults   # items 7 + 9: batch-write failures / retries / ack loss / disconnects /
                                    # poison, reconciled against the set of operations the SDK produced
    python p1_db.py pool            # item 5: connection-pool exhaustion: timeout, cancellation, release, recovery
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402

from agent_observability.aio_compat import install_event_loop_policy  # noqa: E402

install_event_loop_policy()

REQUEST = ("Plan a 4-day trip from Shanghai to Kyoto for 2 travelers with a total budget of 3000 USD. "
           "Interests: food and culture. Hotel at least 3 stars.")
KEYS = {"trace": "trace_id", "message": "message_id", "checkpoint": "checkpoint_id"}


def op_key(op) -> str:
    if op.kind == "span":
        return op.data[0]["span_id"]
    if op.kind in KEYS:
        return op.data[KEYS[op.kind]]
    if op.kind == "message_received":
        return op.data[0]
    return op.trace_id


# ------------------------------------------------------------------------------------------- items 7 + 9
async def _writer_faults(n_tasks: int, seed: int, p_pre: float, p_post: float, kills: int, poison: bool) -> dict:
    from sqlalchemy import exc as sa_exc
    from sqlalchemy import text

    from agent_observability.config import Settings
    from agent_observability.context import build_context
    from agent_observability.providers import MockProvider
    from agent_observability.runtime.contracts import TaskInput
    from agent_observability.runtime.runner import RunOptions, run_task
    from agent_observability.storage.aio import AsyncDB
    from agent_observability.telemetry import writer as W

    rng = random.Random(seed)
    expected: dict[str, set] = defaultdict(set)      # kind -> keys the SDK handed to the writer
    expected_events = 0
    faults = Counter()
    poison_trace: dict[str, str] = {}
    orig_append, orig_write = W.TraceWriter._append, W.TraceWriter._write

    def append(self, tenant, op):
        nonlocal expected_events
        if poison and op.kind == "span" and not poison_trace and op.data[0]["name"].startswith("tool"):
            poison_trace["trace_id"] = op.trace_id
            op.data[0]["name"] = "x" * 300  # deterministic DataError (VARCHAR(256)): must be isolated, not retried
        expected[op.kind].add(op_key(op))
        if op.kind == "span":
            expected_events += len(op.data[1])
        return orig_append(self, tenant, op)

    async def write(self, tenant, batch):
        if rng.random() < p_pre:
            faults["pre_commit_transient"] += 1
            raise sa_exc.OperationalError("injected pre-commit failure", None, ConnectionError("injected"))
        await orig_write(self, tenant, batch)
        if rng.random() < p_post:  # committed, but the acknowledgement is lost: the batch is retried
            faults["post_commit_ack_lost"] += 1
            raise sa_exc.OperationalError("injected lost commit acknowledgement", None, ConnectionError("injected"))

    W.TraceWriter._append, W.TraceWriter._write = append, write
    settings = Settings(db_url=C.URL, ground_truth_db_url=C.URL)
    ctx = build_context(settings)
    db = AsyncDB(C.URL)
    w = ctx.tel.writer(db=db)
    killer_db = AsyncDB(C.URL)
    sem = asyncio.Semaphore(16)
    results: list = []

    async def one(i: int):
        async with sem:
            task = TaskInput(task_id=f"wf-{i}", scenario_id="p1", request=REQUEST, workflow="travel")
            try:
                r = await run_task(ctx.tel, ctx.store, task, RunOptions(provider=MockProvider(), seed=i + 1,
                                                                        tenant_id="t-a" if i % 2 else "t-b"))
                results.append(("ok", r.trace_id, r.status))
            except W.TraceIncomplete as exc:
                results.append(("trace_incomplete", None, str(exc)[:160]))

    async def killer():
        for _ in range(kills):  # real disconnects: terminate the writer's backend connections mid-run
            await asyncio.sleep(0.4)
            async with killer_db.begin() as c:
                r = await c.execute(text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE "
                                         "datname = current_database() AND pid <> pg_backend_pid() AND "
                                         "state IN ('active', 'idle in transaction', 'idle')"))
                faults["backends_terminated"] += sum(1 for x in r.all() if x[0])

    t0 = time.perf_counter()
    await asyncio.gather(*(one(i) for i in range(n_tasks)), killer())
    drained = await w.drain(120)
    wall = time.perf_counter() - t0
    stats = w.stats
    await ctx.tel.close_writer()
    await killer_db.dispose()
    W.TraceWriter._append, W.TraceWriter._write = orig_append, orig_write
    # reconciliation: expected (produced) vs persisted
    persisted = {
        "trace": {r[0] for r in C.q("SELECT trace_id FROM traces")},
        "span": {r[0] for r in C.q("SELECT span_id FROM spans")},
        "message": {r[0] for r in C.q("SELECT message_id FROM messages")},
        "checkpoint": {r[0] for r in C.q("SELECT checkpoint_id FROM checkpoints")},
    }
    rec = {}
    for kind, keys in persisted.items():
        exp = expected.get(kind, set())
        rec[kind] = {"expected": len(exp), "persisted": len(keys & exp), "missing": len(exp - keys),
                     "unexpected_extra": len(keys - exp)}
    ev_db = C.q("SELECT count(*) FROM events")[0][0]
    pt = poison_trace.get("trace_id")
    poison_rows = C.q("SELECT count(*) FROM spans WHERE trace_id = :t", t=pt)[0][0] if pt else None
    dup_pk = C.q("SELECT count(*) FROM (SELECT span_id FROM spans GROUP BY span_id HAVING count(*) > 1) x")[0][0]
    statuses = Counter(r[2] if r[0] == "ok" else "trace_incomplete" for r in results)
    unfinished = C.q("SELECT count(*) FROM traces WHERE status = 'running'")[0][0]
    rc_ok = sum(v["missing"] for v in rec.values())
    return {"tasks": n_tasks, "seed": seed, "p_pre_commit": p_pre, "p_post_commit": p_post, "kills": kills,
            "poison": poison, "faults_injected": dict(faults), "wall_s": round(wall, 2), "drained": drained,
            "writer_stats": {k: getattr(stats, k) for k in ("submitted", "committed", "duplicates", "batches",
                                                            "retries", "poisoned", "max_pending")},
            "writer_failures_tail": stats.failures[-5:], "reconciliation": rec,
            "events_expected": expected_events, "events_persisted": ev_db,
            "duplicate_primary_keys": dup_pk, "run_outcomes": dict(statuses), "traces_left_running": unfinished,
            "poison_trace": pt, "poison_trace_rows_persisted": poison_rows,
            "missing_total": rc_ok}


def exp_writer_faults() -> dict:
    out = {"meta": C.env_meta(), "runs": {}}
    cfgs = {"clean": (0.0, 0.0, 0, False), "transient_pre_commit": (0.15, 0.0, 0, False),
            "ack_lost_post_commit": (0.0, 0.15, 0, False), "disconnects": (0.0, 0.0, 4, False),
            "combined_with_poison": (0.1, 0.1, 3, True)}
    for name, (pre, post, kills, poison) in cfgs.items():
        C.reset_db()
        out["runs"][name] = asyncio.run(_writer_faults(120, 7, pre, post, kills, poison))
        print(name, json.dumps(out["runs"][name]["reconciliation"]), out["runs"][name]["faults_injected"])
    return out


# ------------------------------------------------------------------------------------------- item 5
async def _pool() -> dict:
    from sqlalchemy import exc as sa_exc
    from sqlalchemy import text

    from agent_observability.storage.aio import AsyncDB

    os.environ.update(MAO_DB_POOL_SIZE="2", MAO_DB_MAX_OVERFLOW="1", MAO_DB_POOL_TIMEOUT="2")
    db = AsyncDB(C.URL)
    pool = db.engine.pool
    probe = AsyncDB(C.URL)
    app = "p1-pool"

    async def backends() -> dict:
        async with probe.connect() as c:
            r = await c.execute(text("SELECT state, count(*) FROM pg_stat_activity WHERE datname = current_database()"
                                     " AND pid <> pg_backend_pid() GROUP BY state"))
            return {str(k): int(v) for k, v in r.all()}

    async def hold(i: int, seconds: float, log: list):
        t0 = time.perf_counter()
        try:
            async with db.begin() as c:
                await c.execute(text("SELECT pg_sleep(:s)"), {"s": seconds})
            log.append(("ok", i, round(time.perf_counter() - t0, 2)))
        except sa_exc.TimeoutError:
            log.append(("pool_timeout", i, round(time.perf_counter() - t0, 2)))
        except asyncio.CancelledError:
            log.append(("cancelled", i, round(time.perf_counter() - t0, 2)))
            raise

    out = {"pool": {"pool_size": 2, "max_overflow": 1, "pool_timeout_s": 2, "app": app}}
    out["backends_before"] = await backends()
    # 1. exhaustion: 10 x 3 s holders on a 3-connection pool -> 3 succeed, the rest time out after ~2 s
    log: list = []
    t0 = time.perf_counter()
    await asyncio.gather(*(hold(i, 3.0, log) for i in range(10)), return_exceptions=True)
    out["exhaustion"] = {"outcomes": Counter(x[0] for x in log), "timings": sorted(log),
                         "wall_s": round(time.perf_counter() - t0, 2), "checked_out_after": pool.checkedout()}
    # 2. cancellation of holders (in a transaction) and of waiters (queued for a connection)
    log = []
    tasks = [asyncio.create_task(hold(i, 5.0, log)) for i in range(6)]
    await asyncio.sleep(0.8)
    during = {"checked_out": pool.checkedout(), "backends": await backends()}
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await asyncio.sleep(0.5)
    out["cancellation"] = {"during": during, "outcomes": Counter(x[0] for x in log),
                           "checked_out_after": pool.checkedout(), "backends_after": await backends()}
    # 3. recovery: the pool serves immediately afterwards
    t0 = time.perf_counter()
    async with db.begin() as c:
        await c.execute(text("SELECT 1"))
    out["recovery_first_query_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    # 4. TraceWriter on an exhausted pool: TimeoutError is transient -> retried, nothing lost
    from agent_observability.telemetry import writer as W

    out["writer_treats_pool_timeout_as_transient"] = sa_exc.TimeoutError in W.TRANSIENT
    # 5. connection budget: the pool never exceeds pool_size + max_overflow, whatever the demand
    peak = 0
    log = []

    async def watch(stop: asyncio.Event):
        nonlocal peak
        while not stop.is_set():
            peak = max(peak, pool.checkedout())
            await asyncio.sleep(0.02)

    stop = asyncio.Event()
    wt = asyncio.create_task(watch(stop))
    await asyncio.gather(*(hold(i, 0.3, log) for i in range(40)), return_exceptions=True)
    stop.set()
    await wt
    out["budget"] = {"demand": 40, "peak_checked_out": peak, "limit": 3, "outcomes": Counter(x[0] for x in log)}
    await db.dispose()
    out["backends_after_dispose"] = await backends()
    await probe.dispose()
    return out


def exp_pool() -> dict:
    return {"meta": C.env_meta(), **asyncio.run(_pool())}


EXPS = {"writer_faults": exp_writer_faults, "pool": exp_pool}

if __name__ == "__main__":
    C.require_pg()
    for name in sys.argv[1:]:
        t0 = time.time()
        res = EXPS[name]()
        res["elapsed_s"] = round(time.time() - t0, 1)
        print(name, "->", C.write(name, res))
