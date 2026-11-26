"""D-046: authentication (blocking DB I/O) must not run on the event loop, otherwise one API process serves requests
one after another. Slow the token lookup down artificially and check that concurrent requests overlap."""

from __future__ import annotations

import asyncio
import time

import httpx

from agent_observability.api.app import create_app
from agent_observability.security.identity import IdentityStore
from tests.security.test_v14_security import Env

DELAY = 0.25
N = 6


async def _burst(app, headers) -> float:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        t0 = time.perf_counter()
        rs = await asyncio.gather(*(c.get("/api/whoami", headers=headers) for _ in range(N)))
        assert all(r.status_code == 200 for r in rs)
        return time.perf_counter() - t0


async def test_concurrent_requests_overlap_while_auth_blocks(tmp_path, monkeypatch):
    env = Env(tmp_path)
    try:
        real = IdentityStore.authenticate_token

        def slow(self, raw):
            time.sleep(DELAY)  # stands in for slow database round trips
            return real(self, raw)

        monkeypatch.setattr(IdentityStore, "authenticate_token", slow)
        app = create_app(env.ctx)
        wall = await _burst(app, env.h("acme:operator"))
        # serial execution would take N * DELAY = 1.5 s; overlapping requests finish in about one DELAY
        assert wall < N * DELAY / 2, wall
    finally:
        env.close()
