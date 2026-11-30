"""D-073 (review follow-up): the executemany OTLP batch write, EXECUTED against a real database (SQLite), including the
conflict fallback -- a span-id conflict invisible to the lookups (as under PostgreSQL RLS) must roll the savepoint back
and decide span by span exactly as before: the clashing span is rejected, the others are inserted, nothing is lost or
duplicated."""

from __future__ import annotations

import secrets
import time

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from sqlalchemy import text

from agent_observability.storage.dual import run_sync
from agent_observability.storage.store import Store
from agent_observability.telemetry import otlp as O
from agent_observability.telemetry.ingest_tx import tx_ingest_batch


def _body(tid: str, span_ids: list[bytes]) -> bytes:
    req = ExportTraceServiceRequest()
    ss = req.resource_spans.add().scope_spans.add()
    now = time.time_ns()
    for i, sid in enumerate(span_ids):
        sp = ss.spans.add()
        sp.trace_id, sp.span_id, sp.name = bytes.fromhex(tid), sid, f"s{i}"
        sp.start_time_unix_nano, sp.end_time_unix_nano = now + i, now + i + 10
        ev = sp.events.add()
        ev.name, ev.time_unix_nano = "e", now + i
    return req.SerializeToString()


def _ingest(st, body, hide_owner=False):
    rows, nt = O._prepare(body, "otlp", "default", None)
    gen = tx_ingest_batch(rows, "default", nt, False, 0)

    def wrapped():  # hide the span-owner lookup result: the conflict is then only found by the INSERT
        send, exc = None, None
        while True:
            try:
                mode, stmt = gen.throw(exc) if exc is not None else gen.send(send)
            except StopIteration as stop:
                return stop.value
            exc = None
            try:
                got = yield (mode, stmt)
            except Exception as e:  # noqa: BLE001 - forward the database error to the transaction logic
                exc, send = e, None
                continue
            if hide_owner and mode == "rows" and "spans.span_id" in str(stmt) and "spans.trace_id" in str(stmt):
                got = []
            send = got

    return run_sync(st.engine, wrapped())


def test_executemany_batch_and_invisible_conflict_fallback(tmp_path):
    st = Store(f"sqlite:///{(tmp_path / 'd073.db').as_posix()}")
    t1, t2 = secrets.token_hex(16), secrets.token_hex(16)
    ids = [secrets.token_bytes(8) for _ in range(5)]
    out1, dups1 = _ingest(st, _body(t1, ids))  # plain executemany path
    assert out1 == ["inserted"] * 5 and dups1 == 0
    # second batch for another trace reuses ids[2]: the lookup is hidden, so the bulk INSERT hits the conflict
    ids2 = [secrets.token_bytes(8), ids[2], secrets.token_bytes(8)]
    out2, _ = _ingest(st, _body(t2, ids2), hide_owner=True)
    assert out2 == ["inserted", "rejected", "inserted"]
    with st.engine.connect() as c:
        per_trace = dict(c.execute(text("SELECT trace_id, count(*) FROM spans GROUP BY trace_id")).all())
        events = c.execute(text("SELECT count(*) FROM events")).scalar()
        dup = c.execute(text("SELECT count(*) FROM (SELECT span_id FROM spans GROUP BY span_id HAVING count(*) > 1) x")
                        ).scalar()
    assert per_trace == {t1: 5, t2: 2} and events == 7 and dup == 0
    # re-export of the first batch: all duplicates, nothing written
    out3, dups3 = _ingest(st, _body(t1, ids))
    assert out3 == ["duplicate"] * 5 and dups3 == 5
    st.engine.dispose()
