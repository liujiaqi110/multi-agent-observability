"""D-048: one OTLP batch = one transaction, with unchanged per-span outcomes."""

from __future__ import annotations

import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from sqlalchemy import event

from agent_observability.storage.store import Store
from agent_observability.telemetry.otlp import ingest_otlp


def _req(spans: list[tuple[str, str]]) -> bytes:
    req = ExportTraceServiceRequest()
    ss = req.resource_spans.add().scope_spans.add()
    for trace_hex, span_hex in spans:
        sp = ss.spans.add()
        sp.trace_id, sp.span_id, sp.name = bytes.fromhex(trace_hex), bytes.fromhex(span_hex), "step"
        sp.start_time_unix_nano, sp.end_time_unix_nano = 1, 2
        ev = sp.events.add()
        ev.name, ev.time_unix_nano = "e", 1
    return req.SerializeToString()


@pytest.mark.parametrize("path", ["bulk", "one_by_one"])
def test_mixed_batch_outcomes_and_single_transaction(tmp_path, monkeypatch, path):
    st = Store(f"sqlite:///{(tmp_path / 'x.db').as_posix()}")
    if path == "one_by_one":  # what happens after a conflict the lookups could not see (RLS / concurrent writer)
        from agent_observability.telemetry import ingest_tx

        def no_bulk(*a):  # a transaction generator that "fails" the bulk path (ADR-003 shared ingest logic)
            return False
            yield  # noqa: B901 - makes this a generator

        monkeypatch.setattr(ingest_tx, "_bulk", no_bulk)
    ta, tb, tc = "a1" * 16, "b2" * 16, "c3" * 16
    assert ingest_otlp(st, _req([(tb, "22" * 8)]), tenant_id="beta")["inserted"] == 1  # beta owns trace tb
    assert ingest_otlp(st, _req([(ta, "11" * 8)]), tenant_id="acme")["inserted"] == 1

    begins = []
    event.listen(st.engine, "begin", lambda conn: begins.append(1))
    res = ingest_otlp(st, _req([
        (ta, "11" * 8),   # re-export of an existing span -> duplicate
        (ta, "12" * 8),   # new span in an existing own trace -> inserted
        (tb, "23" * 8),   # trace of another tenant -> rejected
        (tc, "22" * 8),   # span id owned by another trace -> rejected
        (tc, "31" * 8),   # new trace -> inserted
        (tc, "31" * 8),   # same span twice in one batch -> duplicate
    ]), tenant_id="acme")
    assert res == {"received": 6, "inserted": 2, "duplicates": 2, "rejected": 2, "over_limit": 0}
    assert len(begins) == 1, begins  # one transaction for the whole batch (no message spans here)
    assert {s["span_id"] for s in st.get_spans(tc)} == {"31" * 8}
    assert st.get_trace(tc)["tenant_id"] == "acme"
    assert [e["sequence"] for e in st.get_events(ta)] == [1, 2]  # D-036 numbering continues across batches
