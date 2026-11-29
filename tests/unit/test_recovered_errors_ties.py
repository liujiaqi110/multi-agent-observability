"""D-062: retries that start in the same wall-clock tick as the failed attempt (Windows clock resolution; no longer
separated by a synchronous DB write since ADR-003) were classified by the random span-id order."""

from __future__ import annotations

from types import SimpleNamespace

from agent_observability.attribution.robust import recovered_errors


def _span(sid, status, attempt, end_ns):
    return {"span_id": sid, "span_kind": "tool", "status": status, "parent_span_id": "p", "operation": "load_rows",
            "start_ns": 1000, "end_ns": end_ns, "attributes": {"attempt": attempt}}


def test_equal_start_times_use_the_attempt_number():
    err, ok = _span("e", "error", 1, 1010), _span("o", "ok", 2, 1020)
    for order in ([err, ok], [ok, err]):  # both database orders
        assert recovered_errors(SimpleNamespace(spans=order)) == {"e"}


def test_distinct_timestamps_are_unchanged():
    err, ok = _span("e", "error", 1, 1010), {**_span("o", "ok", 2, 1020), "start_ns": 1015}
    assert recovered_errors(SimpleNamespace(spans=[ok, err])) == {"e"}
