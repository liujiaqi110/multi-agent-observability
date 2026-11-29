"""Model-level concurrency quota (rc.2, ADR-003 §2.5 "模型" row).

Every non-mock provider returned by ``make_provider`` is wrapped so that at most ``MAO_MODEL_MAX_CONCURRENCY`` calls
per (provider, base URL, model) are in flight per event loop; further calls wait (FIFO, ``asyncio.Semaphore``) instead
of overloading a local model server or a rate-limited upstream. The semaphore is shared by every task on that loop,
i.e. by all coroutines of one worker process. Waiting time is visible in ``stats``.
"""

from __future__ import annotations

import asyncio
import time
import weakref
from typing import Any

from .base import ModelResponse

_SEMS: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()  # loop -> {key: Semaphore}
STATS: dict[str, dict[str, float]] = {}


def _sem(key: str, limit: int) -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    per_loop = _SEMS.setdefault(loop, {})
    s = per_loop.get(key)
    if s is None:
        s = per_loop[key] = asyncio.Semaphore(limit)
    return s


class ConcurrencyLimitedProvider:
    def __init__(self, inner: Any, limit: int):
        self.inner, self.limit = inner, limit
        self.name, self.model, self.is_mock = inner.name, inner.model, inner.is_mock
        self.key = f"{inner.name}|{getattr(inner, 'base_url', '')}|{inner.model}"
        self.stats = STATS.setdefault(self.key, {"calls": 0, "waited": 0, "wait_s": 0.0, "max_inflight": 0,
                                                 "inflight": 0})

    def __getattr__(self, item: str) -> Any:  # pricing / metadata attributes of the wrapped provider
        return getattr(self.inner, item)

    async def complete(self, **kw: Any) -> ModelResponse:
        s = _sem(self.key, self.limit)
        t0 = time.perf_counter()
        if s.locked():
            self.stats["waited"] += 1
        async with s:
            self.stats["wait_s"] += time.perf_counter() - t0
            self.stats["calls"] += 1
            self.stats["inflight"] += 1
            self.stats["max_inflight"] = max(self.stats["max_inflight"], self.stats["inflight"])
            try:
                return await self.inner.complete(**kw)
            finally:
                self.stats["inflight"] -= 1


def limit_model_concurrency(provider: Any, limit: int) -> Any:
    if limit <= 0 or getattr(provider, "is_mock", False):
        return provider
    return ConcurrencyLimitedProvider(provider, limit)
