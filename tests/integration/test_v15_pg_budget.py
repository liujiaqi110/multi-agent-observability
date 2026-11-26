"""Budget reservations under real concurrency (PostgreSQL, separate connections from many threads; pg marker)."""

from __future__ import annotations

import os
import threading

import pytest
from sqlalchemy import create_engine, text

from agent_observability.gateway.core import BudgetExhausted, BudgetLedger
from agent_observability.storage.store import Store

pytestmark = pytest.mark.pg
URL = os.environ.get("MAO_TEST_PG_URL", "")


def test_concurrent_reservations_never_overshoot_on_postgres():
    if not URL.startswith("postgresql"):
        pytest.skip("MAO_TEST_PG_URL not set")
    eng = create_engine(URL)
    with eng.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    eng.dispose()
    led = BudgetLedger(Store(URL))
    led.set_limit("acme|*", limit_tokens=10_000)
    ok, refused, errors = [], [], []
    barrier = threading.Barrier(40)

    def worker():
        own = BudgetLedger(Store(URL, auto_migrate=False))  # own engine / connection pool per thread
        barrier.wait()
        for _ in range(5):
            try:
                rid = own.reserve("acme|*", "r", 300, 0.0, "v")
                ok.append(rid)
            except BudgetExhausted:
                refused.append(1)
            except Exception as exc:  # pragma: no cover - surfaced by the assertion below
                errors.append(repr(exc))

    ts = [threading.Thread(target=worker) for _ in range(40)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    b = led.get("acme|*")
    assert errors == []
    assert len(ok) == 10_000 // 300 == 33  # exactly as many as fit, no overshoot
    assert b["reserved_tokens"] == 33 * 300 <= 10_000
    assert len(ok) + len(refused) == 200
