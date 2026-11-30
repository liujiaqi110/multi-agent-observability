"""D-072: global model slots must not leak when acquiring is cancelled after the server granted the lock, and a failed
release (DB disconnect during the model call) must not discard the model's response. Fake connections stand in for
PostgreSQL here; the live behaviour is covered by tests/integration/test_rc2_model_quota_pg.py (pg marker)."""

from __future__ import annotations

import asyncio

import pytest

from agent_observability.providers import limits as L


class FakeResult:
    def __init__(self, v):
        self.v = v

    def scalar(self):
        return self.v


class FakeConn:
    def __init__(self, *, grant=True, commit_hangs=False, unlock_fails=False):
        self.grant, self.commit_hangs, self.unlock_fails = grant, commit_hangs, unlock_fails
        self.closed = self.invalidated = False
        self.held = False

    async def execute(self, stmt, params):
        if "unlock" in str(stmt):
            if self.unlock_fails:
                raise ConnectionError("server closed the connection")
            self.held = False
            return FakeResult(True)
        self.held = self.grant
        return FakeResult(self.grant)

    async def commit(self):
        if self.commit_hangs:
            await asyncio.sleep(3600)

    async def rollback(self):
        pass

    async def close(self):  # returns the connection to the pool (any session lock stays held!)
        self.closed = True

    async def invalidate(self):  # physical close: the server drops the session's locks
        self.invalidated = True
        self.held = False


class FakeEngine:
    def __init__(self, conns):
        self.conns = list(conns)
        self.handed = []

    async def connect(self):
        c = self.conns.pop(0)
        self.handed.append(c)
        return c


def slots(conns):
    g = L.GlobalSlots.__new__(L.GlobalSlots)
    g.engine = FakeEngine(conns)
    return g


def test_cancel_after_the_lock_was_granted_discards_the_connection():
    async def go():
        c = FakeConn(commit_hangs=True)
        g = slots([c])
        t = asyncio.create_task(g.acquire("m", 2, 5))
        await asyncio.sleep(0.05)  # granted, now waiting in commit()
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        return c

    c = asyncio.run(go())
    assert c.invalidated and not c.closed, "a connection that may hold the lock must not go back to the pool"
    assert not c.held


def test_failed_release_does_not_raise_and_drops_the_connection():
    async def go():
        c = FakeConn(unlock_fails=True)
        before = L.RELEASE_ERRORS[0]
        await L.GlobalSlots.release(c, 1, 0)  # must not raise
        return c, L.RELEASE_ERRORS[0] - before

    c, errs = asyncio.run(go())
    assert c.invalidated and errs == 1


def test_model_response_survives_a_release_failure(monkeypatch):
    class Inner:
        name, model, is_mock, base_url = "p", "m", False, ""

        async def complete(self, **kw):
            return "RESPONSE"

    c = FakeConn(unlock_fails=True)
    g = slots([c])
    monkeypatch.setattr(L, "_slots", lambda *a: g)
    p = L.ConcurrencyLimitedProvider(Inner(), 2, global_url="postgresql://x")
    assert asyncio.run(p.complete()) == "RESPONSE"
    assert c.invalidated


def test_successful_release_returns_the_connection_to_the_pool():
    async def go():
        c = FakeConn()
        g = slots([c])
        held = await g.acquire("m", 2, 5)
        await L.GlobalSlots.release(*held)
        return c

    c = asyncio.run(go())
    assert c.closed and not c.invalidated and not c.held


def test_d075_pool_timeout_is_retried_and_ends_in_model_quota_timeout():
    from sqlalchemy.exc import TimeoutError as SATimeout

    class Busy:
        calls = 0

        async def connect(self):
            Busy.calls += 1
            raise SATimeout("pool exhausted by another model's calls")

    g = L.GlobalSlots.__new__(L.GlobalSlots)
    g.engine = Busy()
    with pytest.raises(L.ModelQuotaTimeout):
        asyncio.run(g.acquire("m", 2, 0.3))
    assert Busy.calls >= 2  # retried within the deadline, not one 30 s pool wait


def test_d075_each_model_key_has_its_own_slot_pool():
    async def go():
        a = L._slots("postgresql+psycopg://u:p@127.0.0.1:1/x", 2, "model-a")
        b = L._slots("postgresql+psycopg://u:p@127.0.0.1:1/x", 2, "model-b")
        a2 = L._slots("postgresql+psycopg://u:p@127.0.0.1:1/x", 2, "model-a")
        for g in {id(a): a, id(b): b}.values():
            await g.engine.dispose()
        return a, b, a2

    a, b, a2 = asyncio.run(go())
    assert a is a2 and a is not b
