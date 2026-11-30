"""rc.2 D-072 on a real PostgreSQL: global model slots (MAO_MODEL_CONCURRENCY_SCOPE=global) are released after
(a) a storm of cancellations at every stage (queued, acquiring, holding) and (b) the slot connections being killed
by the server during model calls -- the calls still return their responses, no advisory lock is left behind, and a
fresh round runs at exactly the limit."""

from __future__ import annotations

import asyncio
import os
import random

import pytest
from sqlalchemy import create_engine, text

from agent_observability.providers import limits
from agent_observability.providers.base import ModelResponse

pytestmark = pytest.mark.pg
URL = os.environ.get("MAO_TEST_PG_URL", "")
LIMIT = 3


class Slow:
    def __init__(self, name: str, delay: float):
        self.name, self.model, self.is_mock, self.base_url = name, "m", False, "http://stub"
        self.delay, self.inflight, self.peak = delay, 0, 0

    async def complete(self, **kw):
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        try:
            await asyncio.sleep(self.delay)
        finally:
            self.inflight -= 1
        return ModelResponse(text="ok", model="m", input_tokens=1, output_tokens=1)


def held_locks(key: str) -> list[tuple[int, int]]:
    k1 = limits._key_hash(key)
    eng = create_engine(URL)
    try:
        with eng.connect() as c:
            return [(r[0], r[1]) for r in c.execute(text(
                "SELECT pid, objid FROM pg_locks WHERE locktype = 'advisory' AND granted AND classid = :k "
                "AND objsubid = 2"), {"k": k1})]
    finally:
        eng.dispose()


def kill(pids: list[int]) -> int:
    eng = create_engine(URL)
    try:
        with eng.begin() as c:
            return sum(1 for p in pids if c.execute(text("SELECT pg_terminate_backend(:p)"), {"p": p}).scalar())
    finally:
        eng.dispose()


async def _dispose():
    for g in limits._SLOTS.get(asyncio.get_running_loop(), {}).values():
        await g.engine.dispose()


async def fresh_round(inner) -> tuple[int, list]:
    inner.peak = 0
    p = limits.limit_model_concurrency(inner, LIMIT, scope="global", db_url=URL)
    out = await asyncio.wait_for(asyncio.gather(*(p.complete() for _ in range(9))), 30)
    return inner.peak, out


def setup_module(_):
    if not URL.startswith("postgresql"):
        pytest.skip("MAO_TEST_PG_URL not set", allow_module_level=True)


def test_cancellation_storm_leaks_no_slot():
    inner = Slow("cancel-storm", 0.2)
    key = f"{inner.name}|{inner.base_url}|{inner.model}"

    async def main():
        rng = random.Random(7)
        p = limits.limit_model_concurrency(inner, LIMIT, scope="global", db_url=URL)
        tasks = [asyncio.create_task(p.complete()) for _ in range(60)]
        for t in tasks:  # cancel at random moments: queued, inside acquire, holding the slot, in release
            await asyncio.sleep(rng.random() * 0.02)
            if rng.random() < 0.6:
                t.cancel()
        res = await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.sleep(0.3)
        locks_after = held_locks(key)
        peak, out = await fresh_round(inner)
        await _dispose()
        return res, locks_after, peak, out

    res, locks_after, peak, out = asyncio.run(main())
    cancelled = sum(isinstance(r, asyncio.CancelledError) for r in res)
    assert cancelled >= 20, "the storm must actually cancel calls"
    assert not [r for r in res if isinstance(r, BaseException) and not isinstance(r, asyncio.CancelledError)]
    assert locks_after == [], f"leaked advisory slots: {locks_after}"
    assert peak == LIMIT and len(out) == 9


def test_db_disconnect_during_calls_keeps_responses_and_frees_slots():
    inner = Slow("disconnect", 1.0)
    key = f"{inner.name}|{inner.base_url}|{inner.model}"

    async def main():
        p = limits.limit_model_concurrency(inner, LIMIT, scope="global", db_url=URL)
        errs = getattr(limits, "RELEASE_ERRORS", [0])  # absent before D-072
        before = errs[0]
        tasks = [asyncio.create_task(p.complete()) for _ in range(LIMIT)]
        await asyncio.sleep(0.5)  # all three hold a slot and are inside the model call
        holders = held_locks(key)
        killed = kill([pid for pid, _ in holders])
        res = await asyncio.gather(*tasks, return_exceptions=True)
        locks_after = held_locks(key)
        peak, out = await fresh_round(inner)
        await _dispose()
        return holders, killed, res, errs[0] - before, locks_after, peak, out

    holders, killed, res, rel_errs, locks_after, peak, out = asyncio.run(main())
    assert len(holders) == LIMIT and killed == LIMIT
    assert all(isinstance(r, ModelResponse) for r in res), res  # responses survive the dead slot connections
    assert rel_errs == LIMIT  # each failed release was counted, connection discarded
    assert locks_after == []
    assert peak == LIMIT and len(out) == 9
