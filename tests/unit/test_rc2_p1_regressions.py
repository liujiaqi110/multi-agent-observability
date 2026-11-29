"""rc.2 P1 regressions found by the asynchronous-concurrency verification (docs/rc2/ASYNC_CONCURRENCY_REPORT.md)."""

from __future__ import annotations

import asyncio

import pytest

from agent_observability.providers import limits, real


def test_d065_model_http_client_does_not_rebuild_the_ssl_context_per_call(monkeypatch):
    """D-065: httpx.AsyncClient() loaded the CA bundle on the event loop for every model call (~0.25 s CPU each)."""
    calls = []
    orig = real.httpx.create_ssl_context

    def counting(*a, **kw):
        calls.append(1)
        return orig(*a, **kw)

    monkeypatch.setattr(real.httpx, "create_ssl_context", counting)
    monkeypatch.setattr(real, "_SSL", None)

    async def main():
        for _ in range(5):
            async with await real._client(5) as c:
                assert c is not None

    asyncio.run(main())
    assert len(calls) == 1


def test_model_quota_scope_defaults_to_process_and_rejects_unknown(monkeypatch):
    class P:
        name, model, is_mock, base_url = "x", "m", False, "http://127.0.0.1:1"

    monkeypatch.delenv("MAO_MODEL_CONCURRENCY_SCOPE", raising=False)
    w = limits.limit_model_concurrency(P(), 4, db_url="postgresql+psycopg://u:p@127.0.0.1:1/db")
    assert w.scope == "process" and w.global_url is None
    w = limits.limit_model_concurrency(P(), 4, scope="global", db_url="sqlite:///x.db")
    assert w.scope == "process"  # global needs PostgreSQL: explicit fallback (logged), never a silent "global" claim
    w = limits.limit_model_concurrency(P(), 4, scope="global", db_url="postgresql+psycopg://u:p@127.0.0.1:1/db")
    assert w.scope == "global"
    with pytest.raises(ValueError):
        limits.limit_model_concurrency(P(), 4, scope="cluster")


def test_d067_span_limit_fails_the_work_item_explicitly(tmp_path):
    """D-067: a run stopped by MAO_MAX_SPANS_PER_TRACE used to complete its work item as "succeeded"."""
    from agent_observability.config import Settings
    from agent_observability.context import build_context
    from agent_observability.queue.handlers import SpanLimitFailure, make_handlers
    from agent_observability.queue.store import Claimed
    from agent_observability.queue.worker import Control

    ctx = build_context(Settings(db_url=f"sqlite:///{(tmp_path / 'm.db').as_posix()}",
                                 ground_truth_db_url=f"sqlite:///{(tmp_path / 'g.db').as_posix()}",
                                 max_spans_per_trace=10))
    item = Claimed("w1", "run_task", "default", {"request": "Plan a 3-day trip from Shanghai to Kyoto for 2 "
                                                             "travelers with a total budget of 3000 USD.",
                                                  "provider": "mock"}, 1, 3, 1, None)
    h = make_handlers(ctx)["run_task"]

    async def main():
        try:
            await h(item, Control(item))
        finally:
            await ctx.tel.close_writer()

    try:
        with pytest.raises(SpanLimitFailure) as ei:
            asyncio.run(main())
        assert ei.value.code == "span_limit_exceeded" and "span limit" in str(ei.value)
        t = ctx.store.list_traces(limit=5)
        assert t and t[0]["status"] == "failed"  # the trace itself is persisted and marked failed
    finally:
        ctx.tel.shutdown()
        ctx.store.engine.dispose()
        ctx.gt_store.engine.dispose()
