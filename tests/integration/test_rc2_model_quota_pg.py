"""rc.2: MAO_MODEL_CONCURRENCY_SCOPE=global holds across independent event loops / processes (PostgreSQL advisory
locks). Two event loops in two threads stand in for two worker processes (each has its own semaphore and slot pool);
the multi-process measurement is experiments/rc2/async/p1/raw/model_quota.json."""

from __future__ import annotations

import asyncio
import os
import threading

import pytest

from agent_observability.aio_compat import install_event_loop_policy
from agent_observability.providers import limits
from agent_observability.providers.base import ModelResponse

pytestmark = pytest.mark.pg
URL = os.environ.get("MAO_TEST_PG_URL", "")


class Slow:
    name, model, is_mock, base_url = "slow", "m", False, "http://stub"
    inflight = 0
    peak = 0
    lock = threading.Lock()

    async def complete(self, **kw):
        with Slow.lock:
            Slow.inflight += 1
            Slow.peak = max(Slow.peak, Slow.inflight)
        await asyncio.sleep(0.15)
        with Slow.lock:
            Slow.inflight -= 1
        return ModelResponse(text="ok", model="m", input_tokens=1, output_tokens=1)


def _loop(scope: str, out: list):
    install_event_loop_policy()

    async def main():
        p = limits.limit_model_concurrency(Slow(), 3, scope=scope, db_url=URL)
        await asyncio.gather(*(p.complete(purpose="x", system="s", user="u") for _ in range(12)))
        for g in limits._SLOTS.get(asyncio.get_running_loop(), {}).values():
            await g.engine.dispose()

    try:
        asyncio.run(main())
    except Exception as exc:  # noqa: BLE001 - surfaced by the assertion below
        out.append(exc)


@pytest.mark.parametrize("scope,expected_peak", [("process", 6), ("global", 3)])
def test_model_quota_scope_across_two_event_loops(scope, expected_peak):
    if not URL.startswith("postgresql"):
        pytest.skip("MAO_TEST_PG_URL not set")
    Slow.inflight = Slow.peak = 0
    errs: list = []
    ts = [threading.Thread(target=_loop, args=(scope, errs)) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(60)
    assert not errs, errs
    assert Slow.peak == expected_peak
