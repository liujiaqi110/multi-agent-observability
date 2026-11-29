"""Queue worker (separate process: ``mao worker``): bounded concurrency, heartbeats, cancellation, deadlines,
error classification, graceful drain.

Handlers are ``async def handler(item: Claimed, ctl: Control) -> result``. They signal outcomes with:
  RetryableError       transient problem -> retry_wait with backoff (dead_letter when attempts are exhausted)
  PermanentError       bad input / unrecoverable -> failed
  BudgetExceeded       budget exhausted -> failed (code budget_exhausted), never retried
  SideEffectUnknown    an external side effect may or may not have happened -> dead_letter, manual review
Any other exception is treated as retryable (code unhandled_exception) — at-least-once semantics.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import socket
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from .store import Claimed, QueueStore, StaleWorker

log = logging.getLogger("mao.worker")


class RetryableError(Exception):
    code = "retryable"


class PermanentError(Exception):
    code = "permanent"


class BudgetExceeded(PermanentError):
    code = "budget_exhausted"


class SideEffectUnknown(Exception):
    code = "side_effect_unknown"


@dataclass
class Control:
    item: Claimed
    budget: dict[str, float] = field(default_factory=dict)  # e.g. {"llm_calls": 10, "tokens": 20000}
    used: dict[str, float] = field(default_factory=dict)

    def charge(self, resource: str, amount: float) -> None:
        limit = self.budget.get(resource)
        new = self.used.get(resource, 0.0) + amount
        if limit is not None and new > limit:
            raise BudgetExceeded(f"{resource} budget {limit} exceeded ({new})")
        self.used[resource] = new


Handler = Callable[[Claimed, Control], Awaitable[Any]]


class Worker:
    def __init__(self, qs: QueueStore, handlers: dict[str, Handler], *, worker_id: str | None = None,
                 concurrency: int = 2, lease_s: float = 30.0, heartbeat_s: float = 5.0, poll_s: float = 0.5,
                 grace_s: float = 20.0, reap_every_s: float = 5.0, tel: Any = None):
        self.qs = qs  # QueueStore (sync, via threads) or AsyncQueueStore (ADR-003: awaited directly)
        self.tel = tel  # backpressure source: no claims while the TraceWriter is above its high-water mark
        self.handlers = handlers
        self.id = worker_id or f"{socket.gethostname()}:{os.getpid()}:{int(time.time() * 1000) % 100000}"
        self.concurrency = concurrency
        self.lease_s, self.heartbeat_s, self.poll_s = lease_s, heartbeat_s, poll_s
        self.grace_s = grace_s
        self.reap_every_s = reap_every_s
        self.inflight: dict[str, asyncio.Task] = {}
        self.stats = {"claimed": 0, "succeeded": 0, "failed": 0, "retried": 0, "dead_letter": 0, "cancelled": 0,
                      "stale": 0, "released": 0}
        self.draining = False
        self.stats["writer_pressure_waits"] = 0

    async def _q(self, name: str, *args: Any) -> Any:
        fn = getattr(self.qs, name)
        if inspect.iscoroutinefunction(fn):
            return await fn(*args)
        return await asyncio.to_thread(fn, *args)  # synchronous driver: never on the event loop

    def _writer_saturated(self) -> bool:
        if self.tel is None:
            return False
        w = self.tel.writer(create=False)
        return w is not None and w.pending >= w.high_water

    async def run(self, stop: asyncio.Event) -> dict[str, int]:
        last_reap = 0.0
        while not stop.is_set():
            if time.monotonic() - last_reap > self.reap_every_s:
                try:
                    await self._q("reap", f"reaper@{self.id}")
                except Exception:  # DB outage: keep the loop alive; the next tick retries
                    log.exception("reap failed")
                last_reap = time.monotonic()
            if len(self.inflight) >= self.concurrency:  # backpressure: do not claim beyond capacity
                await self._wait(stop, self.poll_s)
                continue
            if self._writer_saturated():  # ADR-003 backpressure: trace persistence is behind -> no new work
                self.stats["writer_pressure_waits"] += 1
                await self._wait(stop, self.poll_s)
                continue
            try:
                # DB calls run in threads so a slow database round trip never blocks heartbeats or other items
                item = await self._q("claim", self.id, list(self.handlers), self.lease_s)
            except Exception:
                log.exception("claim failed (database unavailable?)")
                await self._wait(stop, min(5.0, self.poll_s * 4))
                continue
            if item is None:
                await self._wait(stop, self.poll_s)
                continue
            self.stats["claimed"] += 1
            self.inflight[item.id] = asyncio.create_task(self._execute(item))
        return await self.drain()

    async def drain(self) -> dict[str, int]:
        """Stop claiming; let in-flight items finish within grace_s; release the rest."""
        self.draining = True
        if self.inflight:
            done, pending = await asyncio.wait(list(self.inflight.values()), timeout=self.grace_s)
            for t in pending:
                t.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        return self.stats

    @staticmethod
    async def _wait(stop: asyncio.Event, s: float) -> None:
        try:
            await asyncio.wait_for(stop.wait(), timeout=s)
        except TimeoutError:
            pass

    async def _execute(self, item: Claimed) -> None:
        from ..security.context import CURRENT_TENANT

        ctl = Control(item, budget=dict((item.payload or {}).get("budget") or {}))
        handler = self.handlers[item.kind]
        tok = CURRENT_TENANT.set(item.tenant_key)  # RLS context of the item's tenant (copied into the task)
        try:
            work = asyncio.create_task(handler(item, ctl))
        finally:
            CURRENT_TENANT.reset(tok)
        reason = None
        try:
            while True:
                timeout = self.heartbeat_s
                if item.deadline_ns:
                    timeout = max(0.0, min(timeout, (item.deadline_ns - time.time_ns()) / 1e9))
                done, _ = await asyncio.wait({work}, timeout=timeout)
                if done:
                    break
                if item.deadline_ns and time.time_ns() >= item.deadline_ns:
                    reason = "deadline"
                    work.cancel()
                    break
                try:
                    hb = await self._q("heartbeat", item.id, item.fencing_token, self.lease_s)
                except StaleWorker:
                    reason = "lease_lost"
                    work.cancel()
                    break
                except Exception:  # DB blip: keep working; the lease may still be valid at the next beat
                    log.exception("heartbeat failed")
                    continue
                if hb["cancel_requested"]:
                    reason = "cancel"
                    work.cancel()
                    break
            await asyncio.gather(work, return_exceptions=True)
            await self._settle(item, work, reason)
        except asyncio.CancelledError:  # shutdown after grace period
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            try:
                await self._q("release", item.id, item.fencing_token, self.id)
                self.stats["released"] += 1
            except Exception:
                self.stats["stale"] += 1
        finally:
            self.inflight.pop(item.id, None)

    async def _settle(self, item: Claimed, work: asyncio.Task, reason: str | None) -> None:
        try:
            if reason == "lease_lost":
                self.stats["stale"] += 1  # someone else owns it now; write nothing
                return
            if reason == "cancel":
                await self._q("ack_cancel", item.id, item.fencing_token, self.id)
                self.stats["cancelled"] += 1
                return
            if reason == "deadline":
                await self._fail(item, "deadline_exceeded", "deadline exceeded", False)
                self.stats["failed"] += 1
                return
            exc = work.exception() if not work.cancelled() else asyncio.CancelledError()
            if exc is None:
                await self._q("complete", item.id, item.fencing_token, work.result(), self.id)
                self.stats["succeeded"] += 1
                return
            if isinstance(exc, SideEffectUnknown):
                await self._fail(item, exc.code, str(exc), False, force_dead_letter=True)
                self.stats["dead_letter"] += 1
            elif isinstance(exc, PermanentError):
                await self._fail(item, exc.code, str(exc), False)
                self.stats["failed"] += 1
            else:
                code = exc.code if isinstance(exc, RetryableError) else f"unhandled_exception:{type(exc).__name__}"
                to = await self._fail(item, code[:64], str(exc), True)
                self.stats["retried" if to == "retry_wait" else "dead_letter"] += 1
        except StaleWorker:
            self.stats["stale"] += 1  # e.g. timed out by the reaper meanwhile: our write is rejected by design

    async def _fail(self, item: Claimed, code: str, message: str, retryable: bool, *,
                    force_dead_letter: bool = False) -> str:
        fn = self.qs.fail
        kw = dict(code=code, message=message, retryable=retryable, actor=self.id, force_dead_letter=force_dead_letter)
        if inspect.iscoroutinefunction(fn):
            return await fn(item.id, item.fencing_token, **kw)
        return await asyncio.to_thread(lambda: fn(item.id, item.fencing_token, **kw))
