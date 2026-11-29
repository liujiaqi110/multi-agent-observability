"""v1.3 recovery drills on a real, ISOLATED PostgreSQL test instance (never the deployment database).

Run:  MAO_TEST_PG_URL=postgresql+psycopg://mao:pw@127.0.0.1:55432/mao_test MAO_TEST_PG_CONTAINER=mao-pg-test \
      pytest -m pg tests/integration/test_v13_pg.py
Each test uses a fresh schema-less database reset (all tables dropped) — destructive, hence the dedicated instance.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text

from agent_observability.queue.store import QueueStore, StaleWorker
from agent_observability.storage import migrations
from agent_observability.storage import schema as s
from agent_observability.storage.store import Store

pytestmark = pytest.mark.pg
URL = os.environ.get("MAO_TEST_PG_URL", "")
CONTAINER = os.environ.get("MAO_TEST_PG_CONTAINER", "")
ROOT = Path(__file__).resolve().parents[2]
# D-064: re-runs must not overwrite the committed v1.3 drill evidence; set MAO_PG_DRILL_LOG_DIR to record elsewhere
LOG = Path(os.environ.get("MAO_PG_DRILL_LOG_DIR") or (Path(tempfile.gettempdir()) / "mao-pg-drill-logs"))


def _reset():
    eng = create_engine(URL)
    with eng.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    eng.dispose()


@pytest.fixture()
def pg():
    if not URL.startswith("postgresql"):
        pytest.skip("MAO_TEST_PG_URL not set (isolated PostgreSQL test instance required)")
    _reset()
    st = Store(URL)
    yield st
    st.engine.dispose()


def _graceful_stop(p) -> None:
    """SIGTERM on POSIX; CTRL_BREAK on Windows (terminate() there is a hard kill like SIGKILL)."""
    import signal

    if os.name == "nt":
        p.send_signal(signal.CTRL_BREAK_EVENT)
    else:
        p.terminate()


def _workers(n: int, seconds: float, extra_env: dict | None = None, concurrency: int = 4):
    env = {**os.environ, "MAO_DB_URL": URL, "MAO_GROUND_TRUTH_DB_URL": URL, "MAO_ENABLE_DIAGNOSTIC_HANDLERS": "1",
           "PYTHONPATH": str(ROOT / "src"), **(extra_env or {})}
    return [subprocess.Popen([sys.executable, "-m", "agent_observability", "worker", "--concurrency", str(concurrency),
                              "--kinds", "diag.sleep", "--lease", "2", "--heartbeat", "0.5", "--poll", "0.05",
                              "--grace", "5", "--max-seconds", str(seconds), "--worker-id", f"pgw{i}"],
                             env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)) for i in range(n)]


def _wait_all(qs: QueueStore, ids: list[str], timeout: float) -> dict[str, int]:
    """One aggregate query per poll (per-item polling would itself load the database and blur timings)."""
    t0 = time.time()
    q = text("SELECT status, count(*) FROM work_items WHERE id = ANY(:ids) GROUP BY status")
    while True:
        with qs.engine.connect() as c:
            res = {r[0]: int(r[1]) for r in c.execute(q, {"ids": ids})}
        if not set(res) & {"queued", "running", "retry_wait"} or time.time() - t0 > timeout:
            return res
        time.sleep(0.1)


def _record(name: str, data: dict) -> None:
    LOG.mkdir(parents=True, exist_ok=True)
    (LOG / f"{name}.json").write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")


def test_pg_migration_failure_rolls_back_completely():
    if not URL.startswith("postgresql"):
        pytest.skip("MAO_TEST_PG_URL not set")
    _reset()
    eng = create_engine(URL)
    assert migrations.migrate(eng) == [v for v, _, _ in migrations.MIGRATIONS]

    def bad(conn):
        conn.execute(text("CREATE TABLE half_done (x INTEGER)"))
        conn.execute(text("ALTER TABLE traces ADD COLUMN half_col INTEGER"))
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        migrations.migrate(eng, migrations.MIGRATIONS + [(99, "bad", bad)])
    insp = inspect(eng)
    assert "half_done" not in insp.get_table_names()
    assert "half_col" not in {c["name"] for c in insp.get_columns("traces")}
    assert 99 not in migrations.applied(eng) and migrations.status(eng)["at_head"]
    eng.dispose()


def test_pg_multi_worker_exactly_one_success_and_no_duplicate_side_effects(pg):
    qs = QueueStore(pg)
    n = 300
    ids = [qs.enqueue("diag.sleep", {"seconds": 0.02})["id"] for _ in range(n)]
    t0 = time.time()
    procs = _workers(4, 60)
    res = _wait_all(qs, ids, 60)
    elapsed = time.time() - t0
    for p in procs:
        p.terminate()
    outs = [p.communicate(timeout=30) for p in procs]
    with pg.engine.connect() as c:
        se = c.execute(text("SELECT count(*), count(DISTINCT idempotency_key) FROM side_effects")).one()
        claims = c.execute(text("SELECT count(*) FROM work_item_events WHERE to_status='running' "
                                "AND from_status IN ('queued','retry_wait')")).scalar_one()
        by_worker = dict(c.execute(text("SELECT actor, count(*) FROM work_item_events WHERE to_status='succeeded' "
                                        "GROUP BY actor")).all())
    _record("pg_multi_worker", {"items": n, "workers": 4, "concurrency_each": 4, "elapsed_s": elapsed,
                                "throughput_items_per_s": n / elapsed, "result": res, "claims": claims,
                                "side_effect_rows": se[0], "succeeded_by_worker": by_worker,
                                "note": "diag.sleep 20 ms handler; queue overhead dominated; mock workload"})
    assert res == {"succeeded": n}
    assert se[0] == se[1] == n  # one side effect per item, no duplicates
    assert len(by_worker) >= 2  # work actually spread over processes
    assert all(o[1].count("Traceback") == 0 for o in outs), [o[1][-500:] for o in outs]


def test_pg_worker_kill9_lease_takeover_and_fencing(pg):
    qs = QueueStore(pg)
    item = qs.enqueue("diag.sleep", {"seconds": 30})["id"]
    victim = _workers(1, 120, concurrency=1)[0]
    for _ in range(100):
        if qs.get(item)["status"] == "running":
            break
        time.sleep(0.1)
    token_before = qs.get(item)["fencing_token"]
    victim.kill()  # SIGKILL / TerminateProcess: no graceful shutdown, lease left behind
    victim.communicate(timeout=10)
    # rescue worker only takes over after the 2 s lease expired; payload changed to a short sleep is not allowed,
    # so the rescuer runs the same 30 s item: we only wait for the takeover, then verify fencing
    rescuer = _workers(1, 120, concurrency=1)[0]
    t0 = time.time()
    while time.time() - t0 < 20:
        r = qs.get(item)
        if r["status"] == "running" and r["fencing_token"] > token_before:
            break
        time.sleep(0.2)
    takeover_s = time.time() - t0
    r = qs.get(item)
    assert r["status"] == "running" and r["fencing_token"] == token_before + 1 and r["lease_owner"] == "pgw0"
    with pytest.raises(StaleWorker):  # the killed worker's token can no longer write
        qs.complete(item, token_before, {"by": "zombie"})
    _graceful_stop(rescuer)  # graceful: stop claiming, wait grace_s (5 s) for the 30 s item, then release the lease
    out = rescuer.communicate(timeout=60)
    ev = [e["to_status"] for e in qs.events(item)]
    _record("pg_kill9", {"takeover_wait_s": takeover_s, "events": ev, "final": qs.get(item)["status"],
                         "rescuer_stdout_tail": out[0][-400:]})
    assert "retry_wait" in ev  # lease expiry recorded by the reaper
    final = qs.get(item)
    assert final["status"] == "retry_wait" and final["lease_owner"] is None  # released, not left "running"
    assert ev[-1] == "retry_wait" and "worker shutdown" in (qs.events(item)[-1]["reason"] or "")
    assert rescuer.returncode == 0


def test_pg_database_outage_workers_recover(pg):
    if not CONTAINER:
        pytest.skip("MAO_TEST_PG_CONTAINER not set (needed to pause the isolated test database)")
    qs = QueueStore(pg)
    ids = [qs.enqueue("diag.sleep", {"seconds": 0.05})["id"] for _ in range(80)]
    procs = _workers(2, 90)
    time.sleep(1.0)
    subprocess.run(["docker", "pause", CONTAINER], check=True)
    time.sleep(6)  # longer than the 2 s lease
    subprocess.run(["docker", "unpause", CONTAINER], check=True)
    res = _wait_all(qs, ids, 60)
    for p in procs:
        p.terminate()
    outs = [p.communicate(timeout=30) for p in procs]
    with pg.engine.connect() as c:
        se = c.execute(text("SELECT count(*), count(DISTINCT idempotency_key) FROM side_effects")).one()
    _record("pg_db_outage", {"items": len(ids), "pause_s": 6, "result": res, "side_effect_rows": se[0],
                             "workers_alive_after": [p.returncode for p in procs],
                             "stderr_tail": [o[1][-300:] for o in outs]})
    assert res == {"succeeded": len(ids)}
    assert se[0] == se[1] == len(ids)


def test_pg_backlog_drain_measurement(pg):
    qs = QueueStore(pg)
    n = 1000
    t0 = time.time()
    ids = [qs.enqueue("diag.sleep", {"seconds": 0})["id"] for _ in range(n)]
    enqueue_s = time.time() - t0
    t1 = time.time()
    procs = _workers(4, 120, concurrency=8)
    res = _wait_all(qs, ids, 120)
    drain_s = time.time() - t1
    for p in procs:
        p.terminate()
        p.communicate(timeout=30)
    with pg.engine.connect() as c:
        waits = [r[0] for r in c.execute(text(
            "SELECT (EXTRACT(EPOCH FROM (e.at::timestamptz - w.created_at::timestamptz))) FROM work_item_events e "
            "JOIN work_items w ON w.id = e.item_id WHERE e.to_status='running'"))]
    waits.sort()
    q = lambda p: waits[min(len(waits) - 1, int(p * len(waits)))] if waits else None  # noqa: E731
    _record("pg_backlog", {"items": n, "enqueue_s": enqueue_s, "enqueue_per_s": n / enqueue_s, "drain_s": drain_s,
                           "drain_per_s": n / drain_s, "queue_wait_s": {"p50": q(0.5), "p95": q(0.95), "p99": q(0.99)},
                           "workers": 4, "concurrency_each": 8, "result": res,
                           "note": "no-op handler: measures queue + worker overhead only; includes worker start-up"})
    assert res == {"succeeded": n}
    assert s.work_items is not None
