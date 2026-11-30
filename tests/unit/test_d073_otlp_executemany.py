"""D-073: the OTLP batch insert must use executemany (one cached compiled statement), not ``insert().values([...])``
which SQLAlchemy recompiles for every request (~5 ms per 20-span batch: the M0 -> M1 OTLP P50 regression)."""

from __future__ import annotations

from agent_observability.telemetry.ingest_tx import tx_ingest_batch


def _items(n=3):
    rows = []
    for i in range(n):
        rows.append(({"trace_id": "t" * 32, "span_id": f"{i:016x}", "start_ns": 1, "name": f"s{i}"}, []))
    return rows


def test_bulk_insert_is_executemany_not_multi_values():
    gen = tx_ingest_batch(_items(), "default", lambda r: {"trace_id": r["trace_id"]}, False, 0)
    modes = []
    send = None
    try:
        while True:
            mode, stmt = gen.send(send)
            modes.append((mode, stmt))
            send = {"rows": [], "savepoint": object()}.get(mode)
    except StopIteration:
        pass
    many = [s for m, s in modes if m == "many"]
    assert many, "bulk writes must be yielded as ('many', (stmt, rows))"
    for stmt, rows in many:
        assert not getattr(stmt, "_multi_values", ()), "multi-row VALUES is recompiled per request (D-073)"
        assert isinstance(rows, list) and rows
    assert not any(m == "none" and getattr(s, "_multi_values", ()) for m, s in modes)
