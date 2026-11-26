"""D-050: after a lease takeover the trace of the abandoned attempt must not stay 'running' forever, and traces carry
the attempt that produced them (found by the v1.6 fault drills: 4 orphaned 'running' traces after a DB restart)."""

from __future__ import annotations

import time

from agent_observability.queue.store import QueueStore
from agent_observability.storage.store import Store


def _trace(st: Store, tid: str, item_id: str, tenant: str, status: str = "running") -> None:
    now = time.time_ns()
    st.create_trace({"trace_id": tid, "task_id": "t", "session_id": "s", "run_id": "r", "scenario_id": "queue",
                     "status": status, "start_ns": now, "config_version": "x", "tenant_id": tenant,
                     "attributes": {"work_item_id": item_id, "work_attempt": 1}})


def test_lease_takeover_marks_the_abandoned_attempts_trace(tmp_path):
    st = Store(f"sqlite:///{(tmp_path / 'q.db').as_posix()}")
    qs = QueueStore(st)
    it = qs.enqueue("run_task", {"request": "x"}, tenant_key="acme")
    other = qs.enqueue("run_task", {"request": "y"}, tenant_key="acme")
    qs.claim("dead-worker", lease_s=0.05)
    _trace(st, "a" * 32, it["id"], "acme")                      # the attempt that loses its lease
    _trace(st, "b" * 32, other["id"], "acme")                   # another item: untouched
    _trace(st, "c" * 32, it["id"], "beta")                      # same item id under another tenant: untouched
    _trace(st, "d" * 32, it["id"], "acme", status="completed")  # finished traces are not rewritten
    time.sleep(0.08)
    assert qs.reap()["lease_expired_retry"] == 1
    assert st.get_trace("a" * 32)["status"] == "abandoned"
    assert st.get_trace("b" * 32)["status"] == "running"
    assert st.get_trace("c" * 32)["status"] == "running"
    assert st.get_trace("d" * 32)["status"] == "completed"
