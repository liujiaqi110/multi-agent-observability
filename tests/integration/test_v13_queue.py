"""v1.3 durable queue semantics (SQLite, dev path). The same code runs on PostgreSQL in tests/integration/test_v13_pg.py."""

from __future__ import annotations

import asyncio
import random
import time

import pytest
from fastapi.testclient import TestClient

from agent_observability.api.app import create_app
from agent_observability.config import Settings
from agent_observability.context import build_context
from agent_observability.queue.handlers import diagnostic_handlers
from agent_observability.queue.store import (
    IdempotencyMismatch,
    InvalidTransition,
    QueueError,
    QueueFull,
    QueueStore,
    StaleWorker,
    check_transition_table,
)
from agent_observability.queue.worker import Worker
from agent_observability.storage import migrations


@pytest.fixture()
def qs(ctx):
    return QueueStore(ctx.store, backoff_base_s=0.01, backoff_cap_s=0.05, rng=random.Random(1))


def test_transition_table_is_consistent():
    check_transition_table()


def test_enqueue_idempotency_and_conflict(qs):
    a = qs.enqueue("diag.sleep", {"seconds": 0}, idempotency_key="k1")
    b = qs.enqueue("diag.sleep", {"seconds": 0}, idempotency_key="k1")
    assert b["deduplicated"] and b["id"] == a["id"]
    with pytest.raises(IdempotencyMismatch):
        qs.enqueue("diag.sleep", {"seconds": 5}, idempotency_key="k1")


def test_claim_complete_and_stale_token_rejected(qs):
    it = qs.enqueue("diag.sleep", {})
    c1 = qs.claim("w1", lease_s=0.05)
    assert c1.id == it["id"] and c1.fencing_token == 1
    assert qs.claim("w2") is None  # running items are not claimable
    time.sleep(0.08)
    assert qs.reap()["lease_expired_retry"] == 1
    c2 = qs.claim("w2", lease_s=5)
    assert c2.fencing_token == 2 and c2.attempts == 2
    with pytest.raises(StaleWorker):  # the late first worker cannot overwrite
        qs.complete(c1.id, c1.fencing_token, {"by": "w1"})
    with pytest.raises(StaleWorker):
        qs.heartbeat(c1.id, c1.fencing_token)
    qs.complete(c2.id, c2.fencing_token, {"by": "w2"})
    row = qs.get(it["id"])
    assert row["status"] == "succeeded" and row["result"] == {"by": "w2"}
    with pytest.raises(StaleWorker):  # a succeeded item can never be overwritten
        qs.complete(c2.id, c2.fencing_token, {"by": "again"})
    states = [e["to_status"] for e in qs.events(it["id"])]
    assert states == ["queued", "running", "retry_wait", "running", "succeeded"]


def test_retry_backoff_dead_letter_and_audited_requeue(ctx):
    qs = QueueStore(ctx.store, backoff_base_s=0.3, backoff_cap_s=0.3, rng=random.Random(1))
    it = qs.enqueue("diag.sleep", {}, max_attempts=2)
    c = qs.claim("w")
    assert qs.fail(c.id, c.fencing_token, code="x", message="boom", retryable=True) == "retry_wait"
    assert qs.get(it["id"])["run_after_ns"] > time.time_ns()  # backoff in the future
    assert qs.claim("w") is None
    time.sleep(0.65)  # backoff 0.3 s + jitter <= 0.3 s
    c = qs.claim("w")
    assert qs.fail(c.id, c.fencing_token, code="x", message="boom", retryable=True) == "dead_letter"
    with pytest.raises(QueueError):
        qs.requeue_dead_letter(it["id"], actor="ops", reason=" ")
    qs.requeue_dead_letter(it["id"], actor="ops", reason="verified downstream state")
    assert qs.get(it["id"])["status"] == "queued"
    assert any("manual requeue" in (e["reason"] or "") and e["actor"] == "ops" for e in qs.events(it["id"]))


def test_permanent_failure_and_invalid_transitions(qs):
    it = qs.enqueue("diag.sleep", {})
    c = qs.claim("w")
    assert qs.fail(c.id, c.fencing_token, code="bad", message="bad input", retryable=False) == "failed"
    with pytest.raises(InvalidTransition):
        qs.cancel(it["id"], actor="u")
    with pytest.raises(InvalidTransition):
        qs.requeue_dead_letter(it["id"], actor="u", reason="r")


def test_cancel_queued_and_deadline(qs):
    a = qs.enqueue("diag.sleep", {})
    assert qs.cancel(a["id"], actor="u") == "cancelled"
    b = qs.enqueue("diag.sleep", {}, deadline_s=0.05)
    c = qs.claim("w", lease_s=10)
    time.sleep(0.08)
    assert qs.reap()["timed_out"] == 1
    assert qs.get(b["id"])["status"] == "timed_out"
    with pytest.raises(StaleWorker):
        qs.complete(c.id, c.fencing_token, {})


def test_backpressure_and_fairness(ctx):
    q = QueueStore(ctx.store, max_depth_per_tenant=3)
    for _ in range(3):
        q.enqueue("diag.sleep", {}, tenant_key="A")
    with pytest.raises(QueueFull):
        q.enqueue("diag.sleep", {}, tenant_key="A")
    q.enqueue("diag.sleep", {}, tenant_key="B")
    first = q.claim("w")
    assert first.tenant_key == "A"  # oldest
    second = q.claim("w")
    assert second.tenant_key == "B"  # A already has a running item


async def _drive(qs, handlers, *, n_stop_after: float = 3.0, **kw):
    w = Worker(qs, handlers, worker_id="t", concurrency=kw.pop("concurrency", 2), lease_s=kw.pop("lease_s", 2),
               heartbeat_s=kw.pop("heartbeat_s", 0.05), poll_s=0.02, grace_s=kw.pop("grace_s", 1.0), reap_every_s=0.05)
    stop = asyncio.Event()
    task = asyncio.create_task(w.run(stop))
    await asyncio.sleep(n_stop_after)
    stop.set()
    await task
    return w


async def test_worker_outcomes(ctx, qs):
    h = diagnostic_handlers(ctx)
    ok = qs.enqueue("diag.sleep", {"seconds": 0.01})
    flaky = qs.enqueue("diag.sleep", {"seconds": 0.01, "fail_times": 1}, max_attempts=3)
    perm = qs.enqueue("diag.sleep", {"seconds": 0.01, "permanent": True})
    unknown = qs.enqueue("diag.sleep", {"seconds": 0.01, "unknown_side_effect": True}, max_attempts=5)
    budget = qs.enqueue("diag.spend", {"calls": 5, "budget": {"llm_calls": 3}})
    w = await _drive(qs, h, n_stop_after=1.0)
    st = {k: qs.get(v["id"]) for k, v in dict(ok=ok, flaky=flaky, perm=perm, unknown=unknown, budget=budget).items()}
    assert st["ok"]["status"] == "succeeded"
    assert st["flaky"]["status"] == "succeeded" and st["flaky"]["attempts"] == 2
    assert st["perm"]["status"] == "failed"
    assert st["unknown"]["status"] == "dead_letter" and st["unknown"]["error_code"] == "side_effect_unknown"
    assert st["unknown"]["attempts"] == 1  # never retried automatically
    assert st["budget"]["status"] == "failed" and st["budget"]["error_code"] == "budget_exhausted"
    assert w.stats["succeeded"] == 2
    # duplicate execution would show up as a second side effect row; there is exactly one per succeeded item
    assert ctx.store.count_side_effects() == 2


async def test_cancel_running_item_and_graceful_drain(ctx, qs):
    h = diagnostic_handlers(ctx)
    long = qs.enqueue("diag.sleep", {"seconds": 5})

    async def canceller():
        await asyncio.sleep(0.3)
        assert qs.cancel(long["id"], actor="u") == "cancel_requested"

    asyncio.create_task(canceller())
    await _drive(qs, h, n_stop_after=1.0)
    assert qs.get(long["id"])["status"] == "cancelled"
    # drain: an item still running at shutdown is released (not failed, attempt not consumed)
    slow = qs.enqueue("diag.sleep", {"seconds": 5})
    await _drive(qs, h, n_stop_after=0.3, grace_s=0.1)
    row = qs.get(slow["id"])
    assert row["status"] == "retry_wait" and row["attempts"] == 0 and row["lease_owner"] is None


def test_migrations_ledger_and_failed_migration_rolls_back(tmp_path):
    from sqlalchemy import create_engine, inspect, text

    eng = create_engine(f"sqlite:///{(tmp_path / 'm.db').as_posix()}")
    assert migrations.migrate(eng) == [v for v, _, _ in migrations.MIGRATIONS]
    assert migrations.status(eng)["at_head"] and migrations.migrate(eng) == []

    def bad(conn):
        conn.execute(text("CREATE TABLE half_done (x INTEGER)"))
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        migrations.migrate(eng, migrations.MIGRATIONS + [(99, "bad", bad)])
    assert 99 not in migrations.applied(eng)  # the ledger never records a failed migration
    # Known limitation (dev only): pysqlite auto-commits DDL, so the half-created table survives on SQLite.
    # Full rollback of a failed migration is asserted on PostgreSQL (tests/integration/test_v13_pg.py).
    assert "half_done" in inspect(eng).get_table_names()


def test_api_ready_body_limit_and_queue_endpoints(tmp_path):
    ctx = build_context(Settings(db_url=f"sqlite:///{(tmp_path / 'a.db').as_posix()}",
                                 ground_truth_db_url=f"sqlite:///{(tmp_path / 'g.db').as_posix()}",
                                 max_request_bytes=2000, inprocess_worker=False))
    with TestClient(create_app(ctx)) as c:
        r = c.get("/api/ready")
        assert r.status_code == 200 and r.json()["migrations"]["at_head"]
        assert c.post("/api/v2/work", content=b"x" * 5000, headers={"content-type": "application/json"}).status_code == 413
        a = c.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": "r"}, "idempotency_key": "x"}).json()
        b = c.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": "r"}, "idempotency_key": "x"}).json()
        assert a["id"] == b["id"] and b["deduplicated"]
        conflict = c.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": "other"}, "idempotency_key": "x"})
        assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "idempotency_key_conflict"
        assert c.post("/api/v2/work", json={"kind": "rm -rf"}).json()["error"]["code"] == "unknown_kind"
        for i in range(3):
            c.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": f"r{i}"}})
        p1 = c.get("/api/v2/work", params={"limit": 2}).json()
        p2 = c.get("/api/v2/work", params={"limit": 2, "after": p1["next"]}).json()
        ids = [x["id"] for x in p1["items"] + p2["items"]]
        assert len(ids) == len(set(ids)) == 4
        assert c.post(f"/api/v2/work/{a['id']}/cancel").json()["result"] == "cancelled"
        assert c.get(f"/api/v2/work/{a['id']}").json()["events"][-1]["to_status"] == "cancelled"


def test_probes_are_unauthenticated_but_data_is_not(tmp_path):
    ctx = build_context(Settings(db_url=f"sqlite:///{(tmp_path / 'a.db').as_posix()}",
                                 ground_truth_db_url=f"sqlite:///{(tmp_path / 'g.db').as_posix()}",
                                 api_token="t0k", inprocess_worker=False))
    with TestClient(create_app(ctx)) as c:
        assert c.get("/api/ready").status_code == 200  # D-028: container health checks carry no token
        assert c.get("/api/health").status_code == 200
        assert set(c.get("/api/ready").json()["migrations"]) == {"current", "head", "at_head"}
        assert c.get("/api/v2/work").status_code == 401
        assert c.get("/api/v2/work", headers={"x-api-key": "t0k"}).status_code == 200


def test_production_profile_refuses_unsafe_configuration(tmp_path):
    s = Settings(db_url=f"sqlite:///{(tmp_path / 'p.db').as_posix()}",
                 ground_truth_db_url=f"sqlite:///{(tmp_path / 'g.db').as_posix()}", env="production",
                 api_token="docker-e2e-token", expose_ground_truth=True)
    probs = s.production_problems()
    assert any("PostgreSQL" in p for p in probs) and any("test token" in p for p in probs)
    assert any("GROUND_TRUTH" in p for p in probs) and any("AUTO_MIGRATE" in p for p in probs)
    with pytest.raises(RuntimeError):
        create_app(build_context(s))


async def test_checkpoint_schema_version_is_checked(ctx, mock):
    from agent_observability.replay.engine import reexecute
    from agent_observability.runtime.contracts import TaskInput
    from agent_observability.runtime.runner import RunOptions, run_task
    from agent_observability.storage import schema
    from tests.conftest import NORMAL_REQUEST

    r = await run_task(ctx.tel, ctx.store, TaskInput(task_id="cp", scenario_id="s", request=NORMAL_REQUEST),
                       RunOptions(provider=mock, seed=1))
    cps = ctx.store.get_checkpoints(r.trace_id)
    assert cps and all(c["schema_version"] == 2 for c in cps)
    parse = next(c for c in cps if c["stage"] in ("parse", "research"))
    with ctx.store.engine.begin() as c:
        c.execute(schema.checkpoints.update().where(schema.checkpoints.c.checkpoint_id == parse["checkpoint_id"])
                  .values(schema_version=99))
    with pytest.raises(ValueError, match="checkpoint_incompatible"):
        await reexecute(ctx.tel, ctx.store, r.trace_id, mock, parse["checkpoint_id"])
