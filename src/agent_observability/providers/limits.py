"""Model-level concurrency quota (rc.2, ADR-003 §2.5 "模型" row).

Every non-mock provider returned by ``make_provider`` is wrapped so that at most ``MAO_MODEL_MAX_CONCURRENCY`` calls
per (provider, base URL, model) are in flight; further calls wait instead of overloading a local model server or a
rate-limited upstream. Waiting time is visible in ``stats``.

Scope (``MAO_MODEL_CONCURRENCY_SCOPE``):

``process`` (default)
    One FIFO ``asyncio.Semaphore`` per event loop, i.e. per worker process. N worker processes may therefore have up to
    N x limit calls in flight (measured: experiments/rc2/async/p1/raw/model_quota.json). This is a per-process limit
    and is reported as such; it is NOT a global quota.
``global``
    Additionally a cluster-wide limit enforced by PostgreSQL session advisory locks: ``limit`` slots per key
    (``pg_try_advisory_lock(<key hash>, <slot>)``). A call holds one slot -- and the dedicated connection that owns the
    lock -- for its duration; the per-process semaphore is still applied first, so a process never holds more than
    ``limit`` slot connections (connection budget: + limit per worker process, from a separate small pool). A crashed
    process loses its connections and PostgreSQL releases its slots at once (no lease to expire). Waiting is bounded by
    ``MAO_MODEL_QUEUE_TIMEOUT_S`` (default 600 s) -> ``ModelQuotaTimeout`` (a retryable error for the worker).
    Requires a PostgreSQL ``MAO_DB_URL``; on SQLite (development) the scope falls back to ``process`` with a warning.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import random
import time
import weakref
from typing import Any

from sqlalchemy.exc import TimeoutError as SATimeout

from .base import ModelResponse, ProviderError

log = logging.getLogger("agent_observability.model_quota")

_SEMS: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()  # loop -> {key: Semaphore}
_SLOTS: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()  # loop -> {db url: GlobalSlots}
STATS: dict[str, dict[str, float]] = {}
RELEASE_ERRORS = [0]  # D-072: slot releases that failed (connection discarded instead)


class ModelQuotaTimeout(ProviderError):
    """No global slot within MAO_MODEL_QUEUE_TIMEOUT_S (retryable)."""


def _stmt(sql: str):
    from sqlalchemy import text

    return text(sql)


_TRY = _stmt("SELECT pg_try_advisory_lock(CAST(:k AS integer), CAST(:s AS integer))")
_UNLOCK = _stmt("SELECT pg_advisory_unlock(CAST(:k AS integer), CAST(:s AS integer))")


def _sem(key: str, limit: int) -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    per_loop = _SEMS.setdefault(loop, {})
    s = per_loop.get(key)
    if s is None:
        s = per_loop[key] = asyncio.Semaphore(limit)
    return s


def _key_hash(key: str) -> int:
    return int.from_bytes(hashlib.sha256(f"mao-model-quota|{key}".encode()).digest()[:4], "big") & 0x7FFFFFFF


class GlobalSlots:
    """Cluster-wide slots on PostgreSQL advisory locks (one per event loop and database)."""

    def __init__(self, url: str, limit: int):
        from sqlalchemy.ext.asyncio import create_async_engine

        from ..storage.aio import async_url

        self.engine = create_async_engine(async_url(url), pool_size=max(1, limit), max_overflow=0,
                                          pool_timeout=2, pool_pre_ping=True)  # short: the retry loop enforces the deadline

    async def acquire(self, key: str, limit: int, timeout_s: float):

        k1 = _key_hash(key)
        deadline = time.monotonic() + timeout_s
        backoff = 0.02
        while True:
            try:
                conn = await self.engine.connect()
            except SATimeout:  # D-075: no pooled connection right now = no slot right now; bounded by the deadline
                conn = None
            if conn is None:
                if time.monotonic() >= deadline:
                    raise ModelQuotaTimeout(f"no global model slot for {key} within {timeout_s:.0f}s (limit {limit})",
                                            code="model_quota_timeout", retryable=True)
                await asyncio.sleep(min(backoff, max(0.0, deadline - time.monotonic())) * (0.5 + random.random()))
                backoff = min(0.5, backoff * 2)
                continue
            try:
                for slot in random.sample(range(limit), limit):
                    got = (await conn.execute(_TRY, {"k": k1, "s": slot})).scalar()
                    if got:
                        await conn.commit()  # end the implicit transaction; the session lock stays held
                        return conn, k1, slot
                await conn.rollback()
            except BaseException:
                # D-072: the server may already have granted the session lock (cancelled during or after the
                # try-lock / commit). close() would return the connection to the pool WITH the lock held -- a leaked
                # slot, and since advisory locks are re-entrant the next acquire on that connection would get the
                # "same" slot twice. Discard the physical connection instead: the server then drops its locks.
                await _discard(conn)
                raise
            await conn.close()  # no slot was granted on this connection: safe to return it to the pool
            if time.monotonic() >= deadline:
                raise ModelQuotaTimeout(f"no global model slot for {key} within {timeout_s:.0f}s (limit {limit})",
                                        code="model_quota_timeout", retryable=True)
            await asyncio.sleep(min(backoff, max(0.0, deadline - time.monotonic())) * (0.5 + random.random()))
            backoff = min(0.5, backoff * 2)

    @staticmethod
    async def release(conn, k1: int, slot: int) -> None:
        """Never raises (D-072): it runs after the model call; a failure here must not discard a response that was
        already produced (the caller would retry a paid call). A broken connection is discarded -- the server drops
        the session lock with the session."""
        try:
            released = (await conn.execute(_UNLOCK, {"k": k1, "s": slot})).scalar()
            await conn.commit()
            if not released:  # should not happen; never return a connection that may still hold locks
                await _discard(conn)
                return
            await conn.close()
        except asyncio.CancelledError:  # the release task itself cancelled (loop shutdown): still drop the lock
            await _discard(conn)
            raise
        except Exception as exc:  # noqa: BLE001 - see docstring
            await _discard(conn)
            RELEASE_ERRORS[0] += 1
            log.warning("global model slot release failed (%s); connection discarded, lock dropped with the session",
                        type(exc).__name__)


async def _discard(conn) -> None:
    """Invalidate (physically close) a slot connection, even under cancellation, without raising."""
    try:
        await asyncio.shield(conn.invalidate())
    except asyncio.CancelledError:  # review: never swallow cancellation (the shielded invalidate still completes)
        raise
    except Exception:  # noqa: BLE001 - best effort; a dead connection holds no lock on the server
        pass


def _slots(url: str, limit: int, key: str = "") -> GlobalSlots:
    """One slot engine per (event loop, database, model key) -- D-075: a shared pool of ``limit`` connections let one
    model's calls starve another model's slot acquisition. Connection budget: per process and model key at most
    ``limit`` connections."""
    loop = asyncio.get_running_loop()
    per_loop = _SLOTS.setdefault(loop, {})
    g = per_loop.get((url, key))
    if g is None:
        g = per_loop[(url, key)] = GlobalSlots(url, limit)
    return g


class ConcurrencyLimitedProvider:
    def __init__(self, inner: Any, limit: int, *, global_url: str | None = None, queue_timeout_s: float = 600.0):
        self.inner, self.limit = inner, limit
        self.global_url, self.queue_timeout_s = global_url, queue_timeout_s
        self.scope = "global" if global_url else "process"
        self.name, self.model, self.is_mock = inner.name, inner.model, inner.is_mock
        self.key = f"{inner.name}|{getattr(inner, 'base_url', '')}|{inner.model}"
        self.stats = STATS.setdefault(self.key, {"calls": 0, "waited": 0, "wait_s": 0.0, "max_inflight": 0,
                                                 "inflight": 0, "global_wait_s": 0.0})

    def __getattr__(self, item: str) -> Any:  # pricing / metadata attributes of the wrapped provider
        return getattr(self.inner, item)

    async def complete(self, **kw: Any) -> ModelResponse:
        s = _sem(self.key, self.limit)
        t0 = time.perf_counter()
        if s.locked():
            self.stats["waited"] += 1
        async with s:
            held = None
            if self.global_url:
                t1 = time.perf_counter()
                held = await _slots(self.global_url, self.limit, self.key).acquire(self.key, self.limit,
                                                                                  self.queue_timeout_s)
                self.stats["global_wait_s"] += time.perf_counter() - t1
            try:
                self.stats["wait_s"] += time.perf_counter() - t0
                self.stats["calls"] += 1
                self.stats["inflight"] += 1
                self.stats["max_inflight"] = max(self.stats["max_inflight"], self.stats["inflight"])
                try:
                    return await self.inner.complete(**kw)
                finally:
                    self.stats["inflight"] -= 1
            finally:
                if held is not None:
                    await asyncio.shield(GlobalSlots.release(*held))


def limit_model_concurrency(provider: Any, limit: int, *, scope: str | None = None,
                            db_url: str | None = None) -> Any:
    if limit <= 0 or getattr(provider, "is_mock", False):
        return provider
    scope = (scope or os.environ.get("MAO_MODEL_CONCURRENCY_SCOPE") or "process").lower()
    if scope not in ("process", "global"):
        raise ValueError(f"MAO_MODEL_CONCURRENCY_SCOPE must be process or global, not {scope!r}")
    global_url = None
    if scope == "global":
        if db_url and db_url.startswith("postgresql"):
            global_url = db_url
        else:
            log.warning("MAO_MODEL_CONCURRENCY_SCOPE=global needs PostgreSQL; falling back to the per-process limit")
    timeout = float(os.environ.get("MAO_MODEL_QUEUE_TIMEOUT_S") or 600)
    return ConcurrencyLimitedProvider(provider, limit, global_url=global_url, queue_timeout_s=timeout)
