"""Trace SDK contract: ids, nesting, events, errors, cancellation, concurrency isolation, nulls."""

from __future__ import annotations

import asyncio

import pytest

from agent_observability.telemetry.core import Telemetry
from agent_observability.telemetry.validation import validate_trace
from agent_observability.utils import now_ns


def _trace_row(store, trace_id):
    store.create_trace({"trace_id": trace_id, "task_id": "t", "session_id": "s", "run_id": "r", "scenario_id": "x",
                        "status": "running", "start_ns": now_ns(), "config_version": "test"})


def test_nesting_events_and_null_usage(ctx):
    tel = ctx.tel
    with tel.span("run", agent_id="o", operation="run", kind="run", new_trace=True) as root:
        _trace_row(ctx.store, root.trace_id)
        with tel.span("agent:a", agent_id="a", operation="work", kind="agent") as a:
            with tel.span("tool:x", agent_id="a", operation="x", kind="tool", input={"k": 1}) as t:
                t.set_output({"ok": True})
                t.set_usage("m", None, None, None)
            a.event("decision", decision="go")
    ctx.store.finish_trace(root.trace_id, status="completed", end_ns=now_ns())
    spans = {s["operation"]: s for s in ctx.store.get_spans(root.trace_id)}
    assert spans["x"]["parent_span_id"] == spans["work"]["span_id"]
    assert spans["work"]["parent_span_id"] == spans["run"]["span_id"]
    assert spans["x"]["input_tokens"] is None and spans["x"]["cost"] is None  # never fabricated as 0
    assert spans["x"]["output"] == {"ok": True}
    assert spans["x"]["duration_ms"] is not None and spans["x"]["duration_ms"] >= 0
    events = ctx.store.get_events(root.trace_id)
    assert [e["sequence"] for e in events] == list(range(1, len(events) + 1))
    assert {"agent.start", "agent.end", "decision"} <= {e["event_type"] for e in events}
    assert validate_trace(ctx.store, root.trace_id)["valid"]


def test_exception_is_traced_and_reraised(ctx):
    tel = ctx.tel
    with pytest.raises(ValueError):
        with tel.span("run", agent_id="o", operation="run", kind="run", new_trace=True) as root:
            _trace_row(ctx.store, root.trace_id)
            with tel.span("tool:x", agent_id="a", operation="x", kind="tool"):
                raise ValueError("boom")
    spans = ctx.store.get_spans(root.trace_id)
    assert all(s["status"] == "error" for s in spans)
    tool = next(s for s in spans if s["operation"] == "x")
    assert tool["error_type"] == "ValueError" and "boom" in tool["error_message"]
    assert any(e["event_type"] == "error" for e in ctx.store.get_events(root.trace_id))


async def test_cancellation_is_traced(ctx):
    tel = ctx.tel
    holder = {}

    async def work():
        with tel.span("run", agent_id="o", operation="run", kind="run", new_trace=True) as root:
            holder["tid"] = root.trace_id
            _trace_row(ctx.store, root.trace_id)
            with tel.span("tool:slow", agent_id="a", operation="slow", kind="tool"):
                await asyncio.sleep(10)

    task = asyncio.create_task(work())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await tel.flush_trace(holder["tid"])  # ADR-003: persistence is asynchronous; read after the completion barrier
    spans = {s["operation"]: s for s in ctx.store.get_spans(holder["tid"])}
    assert spans["slow"]["error_type"] == "Cancelled"
    assert spans["run"]["error_type"] == "Cancelled"


async def test_concurrent_traces_are_isolated(ctx):
    tel = ctx.tel

    async def one(i):
        with tel.span("run", agent_id="o", operation="run", kind="run", new_trace=True) as root:
            _trace_row(ctx.store, root.trace_id)

            async def child(j):
                with tel.span(f"tool:{j}", agent_id=f"a{i}", operation=f"op{j}", kind="tool"):
                    await asyncio.sleep(0.001 * ((i + j) % 3))

            await asyncio.gather(*(child(j) for j in range(5)))
            return root.trace_id, root.span_id

    results = await asyncio.gather(*(one(i) for i in range(8)))
    for tid, _ in results:
        await tel.flush_trace(tid)  # ADR-003: read after the completion barrier
    assert len({t for t, _ in results}) == 8
    for tid, root_sid in results:
        spans = ctx.store.get_spans(tid)
        assert len(spans) == 6
        kids = [s for s in spans if s["span_kind"] == "tool"]
        assert all(s["parent_span_id"] == root_sid for s in kids)
        assert len({s["agent_id"] for s in kids}) == 1


def test_duplicate_export_is_detected(ctx):
    from agent_observability.telemetry.core import rows_from_readable

    captured = []

    class Capture:
        def export(self, spans):
            captured.extend(spans)
            from opentelemetry.sdk.trace.export import SpanExportResult
            return SpanExportResult.SUCCESS

        def shutdown(self):
            pass

        def force_flush(self, timeout_millis=0):
            return True

    tel = Telemetry(ctx.store, extra_exporters=[Capture()])
    with tel.span("run", agent_id="o", operation="run", kind="run", new_trace=True) as root:
        _trace_row(ctx.store, root.trace_id)
    row, evs = rows_from_readable(captured[0])
    assert ctx.store.insert_span(row, evs) is False  # second export of the same span
    assert ctx.store.duplicate_span_exports == 1
    assert len(ctx.store.get_spans(root.trace_id)) == 1


def test_unclosed_spans_are_force_closed(ctx):
    tel = ctx.tel
    with tel.span("run", agent_id="o", operation="run", kind="run", new_trace=True) as root:
        _trace_row(ctx.store, root.trace_id)
        cm = tel.span("tool:leak", agent_id="a", operation="leak", kind="tool")
        cm.__enter__()  # simulate a span that is never exited
        # detach the leaked context so the root can still close normally
        n = tel.close_unfinished(root.trace_id, exclude={root.span_id})
    assert n == 1
    leak = next(s for s in ctx.store.get_spans(root.trace_id) if s["operation"] == "leak")
    assert leak["error_type"] == "Unclosed"


def test_sensitive_fields_redacted(ctx):
    tel = ctx.tel
    with tel.span("run", agent_id="o", operation="run", kind="run", new_trace=True,
                  input={"api_key": "sk-live-123", "note": "mail me at a.b@example.com"}) as root:
        _trace_row(ctx.store, root.trace_id)
    s = ctx.store.get_spans(root.trace_id)[0]
    assert s["input"]["api_key"] == "[REDACTED]"
    assert "example.com" not in s["input"]["note"]


def test_unknown_event_type_rejected(ctx):
    with ctx.tel.span("run", agent_id="o", operation="run", kind="run", new_trace=True) as root:
        _trace_row(ctx.store, root.trace_id)
        with pytest.raises(ValueError):
            root.event("made.up")
