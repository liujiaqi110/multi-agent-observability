"""D-053: cancel must not fail because a claim or a heartbeat changed the item's version concurrently (HTTP 409 for
13 of 3200 API cancels after the soak; flaky test_cancel_running_item_and_graceful_drain on Linux)."""

from __future__ import annotations

import threading

from sqlalchemy import select

from agent_observability.queue.store import QueueStore
from agent_observability.storage import schema as s
from agent_observability.storage.store import Store


def test_cancel_racing_claim_and_heartbeats_never_fails(tmp_path):
    st = Store(f"sqlite:///{(tmp_path / 'c.db').as_posix()}")
    qs = QueueStore(st)
    failures, results, heartbeats = [], [], []
    for i in range(60):
        it = qs.enqueue("diag.sleep", {"i": i})
        stop = threading.Event()

        def worker(i=i, stop=stop):
            c = qs.claim(f"w{i}", lease_s=30)
            beats = 0
            while c and not stop.is_set():
                r = qs.heartbeat(c.id, c.fencing_token, lease_s=30)  # raises only if the token went stale
                beats += 1
                if r.get("cancel_requested"):
                    break
            heartbeats.append(beats)

        th = threading.Thread(target=worker)
        th.start()
        try:
            results.append(qs.cancel(it["id"], actor="u"))
        except Exception as exc:  # noqa: BLE001
            failures.append(repr(exc))
        stop.set()
        th.join()
    assert not failures, failures[:3]
    assert set(results) <= {"cancelled", "cancel_requested"}
    assert sum(heartbeats) > 0  # the race really happened (heartbeats ran concurrently with cancels)


def test_cancel_event_records_the_real_source_state(tmp_path):
    st = Store(f"sqlite:///{(tmp_path / 'e.db').as_posix()}")
    qs = QueueStore(st, backoff_base_s=0.0)
    it = qs.enqueue("diag.sleep", {})
    c = qs.claim("w", lease_s=30)
    qs.fail(c.id, c.fencing_token, code="boom", message="boom", retryable=True)  # -> retry_wait
    assert qs.get(it["id"])["status"] == "retry_wait"
    assert qs.cancel(it["id"], actor="u") == "cancelled"
    with st.engine.connect() as conn:
        ev = conn.execute(select(s.work_item_events).where(s.work_item_events.c.item_id == it["id"])
                          .order_by(s.work_item_events.c.id.desc())).first()
    assert (ev.from_status, ev.to_status) == ("retry_wait", "cancelled")
