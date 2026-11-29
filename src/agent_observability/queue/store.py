"""Durable work queue (ADR-002): state machine, leases, fencing tokens, retries, DLQ, cancellation, deadlines.

Every state change is a single conditional UPDATE (compare-and-set on ``version`` or on ``fencing_token`` +
``status``) and writes a row to ``work_item_events`` in the same transaction. On PostgreSQL candidate rows are
locked with ``FOR UPDATE SKIP LOCKED`` so concurrent workers do not contend on the same row; on SQLite (dev only)
the CAS alone guarantees that at most one claimer wins.

ADR-003: each operation is written ONCE as a *transaction generator* -- it yields ``(mode, statement)`` requests and
receives the results. ``QueueStore`` drives the generators on the synchronous engine (API threads, tools, tests);
``AsyncQueueStore`` drives the very same generators on the asynchronous engine (workers, async API routes), so the
two can never diverge (tests/integration/test_async_queue.py runs the same scenarios through both).
"""

from __future__ import annotations

import hashlib
import json
import random
import time
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError

from ..storage import schema as s
from ..storage.dual import Tx, run_async, run_sync
from ..storage.store import Store
from ..utils import new_id, utc_now_iso

TERMINAL = {"succeeded", "failed", "cancelled", "timed_out"}
CLAIMABLE = ("queued", "retry_wait")
TRANSITIONS: dict[str, set[str]] = {
    "queued": {"running", "cancelled", "timed_out"},
    "retry_wait": {"running", "cancelled", "timed_out", "dead_letter"},
    "running": {"succeeded", "failed", "retry_wait", "dead_letter", "cancelled", "timed_out"},
    "dead_letter": {"queued"},  # only by an explicit, audited manual requeue
    "succeeded": set(), "failed": set(), "cancelled": set(), "timed_out": set(),
}
W = s.work_items.c


class QueueError(Exception):
    code = "queue_error"


class StaleWorker(QueueError):
    """The caller's fencing token is no longer current (lease lost, cancelled, timed out or reclaimed)."""

    code = "stale_worker"


class QueueFull(QueueError):
    code = "queue_full"


class IdempotencyMismatch(QueueError):
    code = "idempotency_key_conflict"


class InvalidTransition(QueueError):
    code = "invalid_transition"


def now_ns() -> int:
    return time.time_ns()


def _hash(payload: Any) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


@dataclass
class Claimed:
    id: str
    kind: str
    tenant_key: str
    payload: dict[str, Any]
    attempts: int
    max_attempts: int
    fencing_token: int
    deadline_ns: int | None


def _event(item_id: str, frm: str | None, to: str, token: int | None, actor: str | None, reason: str | None):
    return ("none", insert(s.work_item_events).values(item_id=item_id, from_status=frm, to_status=to,
                                                       fencing_token=token, actor=actor, reason=(reason or "")[:2000],
                                                       at=utc_now_iso()))


def _fenced(item_id: str, token: int):
    return and_(W.id == item_id, W.fencing_token == token, W.status == "running")


class _QueueLogic:
    """The queue's transactions, independent of the driver (sync or async)."""

    def __init__(self, pg: bool, *, max_depth_per_tenant: int, backoff_base_s: float, backoff_cap_s: float,
                 rng: random.Random | None, max_running_per_tenant: int | None):
        self.pg = pg
        self.max_depth = max_depth_per_tenant
        self.backoff_base_s = backoff_base_s
        self.backoff_cap_s = backoff_cap_s
        self.rng = rng or random.Random()
        self.max_running_per_tenant = max_running_per_tenant

    # ----------------------------------------------------------------------- reads
    @staticmethod
    def tx_get(item_id: str) -> Tx:
        return (yield ("first", select(s.work_items).where(W.id == item_id)))

    @staticmethod
    def tx_events(item_id: str) -> Tx:
        q = select(s.work_item_events).where(s.work_item_events.c.item_id == item_id).order_by(s.work_item_events.c.id)
        return (yield ("all", q))

    @staticmethod
    def tx_list(tenant_key, status, limit, after) -> Tx:
        q = select(s.work_items)
        if tenant_key:
            q = q.where(W.tenant_key == tenant_key)
        if status:
            q = q.where(W.status == status)
        if after:
            q = q.where(or_(W.created_ns < after[0], and_(W.created_ns == after[0], W.id < after[1])))
        q = q.order_by(W.created_ns.desc(), W.id.desc()).limit(min(max(limit, 1), 500))
        return (yield ("all", q))

    @staticmethod
    def tx_depth(tenant_key) -> Tx:
        q = select(W.status, func.count()).group_by(W.status)
        if tenant_key:
            q = q.where(W.tenant_key == tenant_key)
        rows = yield ("rows", q)
        return {r[0]: int(r[1]) for r in rows}

    @staticmethod
    def tx_by_key(key: str) -> Tx:
        return (yield ("first", select(s.work_items).where(W.idempotency_key == key)))

    # --------------------------------------------------------------------- enqueue
    def tx_enqueue(self, row: dict[str, Any], actor: str | None) -> Tx:
        active = yield ("scalar", select(func.count()).select_from(s.work_items).where(and_(
            W.tenant_key == row["tenant_key"], W.status.in_(("queued", "running", "retry_wait")))))
        if active >= self.max_depth:
            raise QueueFull(f"tenant {row['tenant_key']} has {active} active items (max {self.max_depth})")
        yield ("none", insert(s.work_items).values(**row))
        yield _event(row["id"], None, "queued", 0, actor, "enqueued")
        return {**row, "deduplicated": False}

    @staticmethod
    def new_row(kind, payload, tenant_key, priority, max_attempts, idempotency_key, deadline_s) -> dict[str, Any]:
        t = now_ns()
        return {"id": new_id(), "kind": kind, "tenant_key": tenant_key, "payload": payload, "status": "queued",
                "priority": priority, "attempts": 0, "max_attempts": max_attempts, "run_after_ns": 0,
                "fencing_token": 0, "cancel_requested": False, "idempotency_key": idempotency_key,
                "request_hash": _hash({"kind": kind, "payload": payload, "tenant": tenant_key}),
                "deadline_ns": t + int(deadline_s * 1e9) if deadline_s else None, "version": 0, "created_ns": t,
                "created_at": utc_now_iso(), "updated_at": utc_now_iso()}

    # ----------------------------------------------------------------------- claim
    def tx_claim(self, worker: str, kinds: list[str] | None, lease_s: float, scan: int) -> Tx:
        t = now_ns()
        cond = and_(W.status.in_(CLAIMABLE), W.run_after_ns <= t, W.cancel_requested.is_(False),
                    or_(W.deadline_ns.is_(None), W.deadline_ns > t))
        if kinds:
            cond = and_(cond, W.kind.in_(kinds))
        q = select(s.work_items).where(cond).order_by(W.priority, W.created_ns).limit(scan)
        if self.pg:
            q = q.with_for_update(skip_locked=True)
        cands = yield ("all", q)
        if not cands:
            return None
        best_pri = cands[0]["priority"]
        cands = [x for x in cands if x["priority"] == best_pri]
        running: dict[str, int] = {}
        if len({x["tenant_key"] for x in cands}) > 1 or self.max_running_per_tenant:
            running = {r[0]: int(r[1]) for r in (yield ("rows", select(W.tenant_key, func.count()).where(
                W.status == "running").group_by(W.tenant_key)))}
        if self.max_running_per_tenant:  # ADR-003 §2.5: per-tenant concurrency quota
            cands = [x for x in cands if running.get(x["tenant_key"], 0) < self.max_running_per_tenant]
            if not cands:
                return None
        cands.sort(key=lambda x: (running.get(x["tenant_key"], 0), x["created_ns"]))  # fairness
        for r in cands:
            n = yield ("rowcount", update(s.work_items).where(and_(
                W.id == r["id"], W.version == r["version"], W.status.in_(CLAIMABLE))).values(
                status="running", attempts=r["attempts"] + 1, lease_owner=worker,
                lease_expires_ns=t + int(lease_s * 1e9), fencing_token=r["fencing_token"] + 1,
                version=r["version"] + 1, updated_at=utc_now_iso()))
            if n == 1:
                yield _event(r["id"], r["status"], "running", r["fencing_token"] + 1, worker,
                             f"claim attempt {r['attempts'] + 1}")
                return Claimed(r["id"], r["kind"], r["tenant_key"], r["payload"] or {}, r["attempts"] + 1,
                               r["max_attempts"], r["fencing_token"] + 1, r["deadline_ns"])
        return None

    # ---------------------------------------------------------------- worker writes
    @staticmethod
    def tx_heartbeat(item_id: str, token: int, lease_s: float) -> Tx:
        n = yield ("rowcount", update(s.work_items).where(_fenced(item_id, token)).values(
            lease_expires_ns=now_ns() + int(lease_s * 1e9), updated_at=utc_now_iso()))
        if n != 1:
            raise StaleWorker(f"lease of {item_id} lost (token {token})")
        r = yield ("first", select(W.cancel_requested).where(W.id == item_id))
        return {"cancel_requested": bool(r["cancel_requested"])}

    @staticmethod
    def tx_finish(item_id: str, token: int, to: str, actor: str, reason: str | None, **values: Any) -> Tx:
        n = yield ("rowcount", update(s.work_items).where(_fenced(item_id, token)).values(
            status=to, lease_owner=None, lease_expires_ns=None, version=W.version + 1, updated_at=utc_now_iso(),
            **values))
        if n != 1:
            raise StaleWorker(f"{item_id}: write with stale token {token} rejected")
        yield _event(item_id, "running", to, token, actor, reason)

    def tx_fail(self, item_id: str, token: int, code: str, message: str, retryable: bool, actor: str,
                force_dead_letter: bool) -> Tx:
        item = yield ("first", select(s.work_items).where(W.id == item_id))
        if item is None:
            raise QueueError(f"unknown item {item_id}")
        if force_dead_letter:
            to, extra = "dead_letter", {}
        elif retryable and item["attempts"] < item["max_attempts"]:
            delay = min(self.backoff_cap_s, self.backoff_base_s * 2 ** (item["attempts"] - 1))
            delay += self.rng.uniform(0, self.backoff_base_s)  # jitter
            to, extra = "retry_wait", {"run_after_ns": now_ns() + int(delay * 1e9)}
        elif retryable:
            to, extra = "dead_letter", {}
        else:
            to, extra = "failed", {}
        yield from self.tx_finish(item_id, token, to, actor, f"{code}: {message}", error_code=code,
                                  error=message[:4000], **extra)
        return to

    @staticmethod
    def tx_release(item_id: str, token: int, actor: str, reason: str) -> Tx:
        n = yield ("rowcount", update(s.work_items).where(_fenced(item_id, token)).values(
            status="retry_wait", run_after_ns=0, lease_owner=None, lease_expires_ns=None,
            attempts=W.attempts - 1, version=W.version + 1, updated_at=utc_now_iso()))
        if n != 1:
            raise StaleWorker(f"{item_id}: release with stale token rejected")
        yield _event(item_id, "running", "retry_wait", token, actor, reason)

    # ------------------------------------------------------------------ control plane
    @staticmethod
    def tx_cancel_round(item_id: str, actor: str) -> Tx:
        """One round of D-053's status-conditional cancel; returns None if the state moved (caller retries)."""
        for frm in ("queued", "retry_wait"):
            n = yield ("rowcount", update(s.work_items).where(and_(W.id == item_id, W.status == frm)).values(
                status="cancelled", version=W.version + 1, error_code="cancelled", updated_at=utc_now_iso()))
            if n == 1:
                r = yield ("first", select(W.fencing_token).where(W.id == item_id))
                yield _event(item_id, frm, "cancelled", r["fencing_token"] if r else None, actor, "cancelled before run")
                return "cancelled"
        n = yield ("rowcount", update(s.work_items).where(and_(W.id == item_id, W.status == "running")).values(
            cancel_requested=True, updated_at=utc_now_iso()))
        if n == 1:
            r = yield ("first", select(W.fencing_token).where(W.id == item_id))
            yield _event(item_id, "running", "running", r["fencing_token"] if r else None, actor, "cancel requested")
            return "cancel_requested"
        r = yield ("first", select(W.status).where(W.id == item_id))
        if r is None:
            raise QueueError(f"unknown item {item_id}")
        if r["status"] not in ("queued", "retry_wait", "running"):
            raise InvalidTransition(f"cannot cancel an item in state {r['status']}")
        return None

    @staticmethod
    def tx_requeue(item_id: str, actor: str, reason: str) -> Tx:
        n = yield ("rowcount", update(s.work_items).where(and_(W.id == item_id, W.status == "dead_letter")).values(
            status="queued", attempts=0, run_after_ns=0, cancel_requested=False, version=W.version + 1,
            updated_at=utc_now_iso()))
        if n != 1:
            raise InvalidTransition("only dead_letter items can be requeued")
        yield _event(item_id, "dead_letter", "queued", None, actor, f"manual requeue: {reason}")

    @staticmethod
    def _abandon_attempt_traces(r: dict[str, Any]):
        """D-050: the attempt whose lease was taken away leaves its trace in 'running' forever unless it is marked.
        A stale worker that still finishes overwrites the status with its real outcome (its trace keeps its
        ``work_attempt`` attribute, so it stays distinguishable from the attempt that produced the item's result)."""
        return ("none", update(s.traces).where(and_(
            s.traces.c.tenant_id == r["tenant_key"], s.traces.c.start_ns >= r["created_ns"],
            s.traces.c.status == "running",
            s.traces.c.attributes["work_item_id"].as_string() == r["id"])).values(status="abandoned"))

    def tx_reap(self, actor: str) -> Tx:
        t = now_ns()
        out = {"lease_expired_retry": 0, "lease_expired_dead_letter": 0, "timed_out": 0, "cancelled": 0}
        # only rows that can actually change: expired leases, passed deadlines, or cancel requests that no live
        # worker can acknowledge any more (R3-007: they used to stay in retry_wait forever)
        rows = yield ("all", select(s.work_items).where(or_(
            and_(W.status == "running", W.lease_expires_ns <= t),
            and_(W.status.in_(("queued", "running", "retry_wait")), W.deadline_ns.is_not(None), W.deadline_ns <= t),
            and_(W.status.in_(("queued", "retry_wait")), W.cancel_requested.is_(True)))))
        for r in rows:
            if r["deadline_ns"] and r["deadline_ns"] <= t:
                to, reason, extra = "timed_out", "deadline exceeded", {"error_code": "deadline_exceeded"}
            elif r["cancel_requested"] and (r["status"] != "running" or (r["lease_expires_ns"] or 0) <= t):
                to, reason, extra = "cancelled", "cancel requested; owner gone", {"error_code": "cancelled"}
            elif r["status"] == "running" and (r["lease_expires_ns"] or 0) <= t:
                if r["attempts"] < r["max_attempts"]:
                    to, reason, extra = "retry_wait", f"lease of {r['lease_owner']} expired", {"run_after_ns": t}
                else:
                    to, reason, extra = "dead_letter", "lease expired on last attempt", {
                        "error_code": "lease_expired_max_attempts"}
            else:
                continue
            n = yield ("rowcount", update(s.work_items).where(and_(W.id == r["id"], W.version == r["version"])).values(
                status=to, lease_owner=None, lease_expires_ns=None, version=r["version"] + 1, updated_at=utc_now_iso(),
                **extra))
            if n == 1:
                yield _event(r["id"], r["status"], to, r["fencing_token"], actor, reason)
                if r["status"] == "running":
                    yield self._abandon_attempt_traces(r)
                key = {"timed_out": "timed_out", "retry_wait": "lease_expired_retry",
                       "cancelled": "cancelled"}.get(to, "lease_expired_dead_letter")
                out[key] += 1
        return out


class QueueStore(_QueueLogic):
    """Synchronous driver (API threads, CLI, tests)."""

    def __init__(self, store: Store, *, max_depth_per_tenant: int = 10_000, backoff_base_s: float = 1.0,
                 backoff_cap_s: float = 300.0, rng: random.Random | None = None,
                 max_running_per_tenant: int | None = None):
        self.store = store
        self.engine = store.engine
        super().__init__(self.engine.dialect.name == "postgresql", max_depth_per_tenant=max_depth_per_tenant,
                         backoff_base_s=backoff_base_s, backoff_cap_s=backoff_cap_s, rng=rng,
                         max_running_per_tenant=max_running_per_tenant)

    def _run(self, gen: Tx, write: bool = True):
        return run_sync(self.engine, gen, write)

    def get(self, item_id: str) -> dict[str, Any] | None:
        return self._run(self.tx_get(item_id), write=False)

    def events(self, item_id: str) -> list[dict[str, Any]]:
        return self._run(self.tx_events(item_id), write=False)

    def list(self, *, tenant_key: str | None = None, status: str | None = None, limit: int = 50,
             after: tuple[int, str] | None = None) -> list[dict[str, Any]]:
        """Keyset pagination ordered by (created_ns DESC, id DESC); ``after`` = last (created_ns, id) seen."""
        return self._run(self.tx_list(tenant_key, status, limit, after), write=False)

    def depth(self, tenant_key: str | None = None) -> dict[str, int]:
        return self._run(self.tx_depth(tenant_key), write=False)

    def enqueue(self, kind: str, payload: dict[str, Any], *, tenant_key: str = "default", priority: int = 100,
                max_attempts: int = 3, idempotency_key: str | None = None, deadline_s: float | None = None,
                actor: str | None = None) -> dict[str, Any]:
        if idempotency_key:  # v1.4: keys are namespaced per tenant (no cross-tenant collision / lookup)
            idempotency_key = f"{tenant_key}/{idempotency_key}"
        row = self.new_row(kind, payload, tenant_key, priority, max_attempts, idempotency_key, deadline_s)
        if idempotency_key:
            existing = self._run(self.tx_by_key(idempotency_key), write=False)
            if existing:
                if existing["request_hash"] != row["request_hash"] or existing["tenant_key"] != tenant_key:
                    raise IdempotencyMismatch("idempotency key reused with a different request")
                return {**existing, "deduplicated": True}
        try:
            return self._run(self.tx_enqueue(row, actor))
        except IntegrityError:
            existing = self._run(self.tx_by_key(idempotency_key), write=False) if idempotency_key else None
            if existing and existing["request_hash"] == row["request_hash"]:
                return {**existing, "deduplicated": True}
            raise

    def by_key(self, tenant_key: str, key: str) -> dict[str, Any] | None:
        return self._run(self.tx_by_key(f"{tenant_key}/{key}"), write=False)

    def claim(self, worker: str, kinds: list[str] | None = None, lease_s: float = 30.0,
              scan: int = 20) -> Claimed | None:
        return self._run(self.tx_claim(worker, kinds, lease_s, scan))

    def heartbeat(self, item_id: str, token: int, lease_s: float = 30.0) -> dict[str, Any]:
        """Extend the lease. Raises StaleWorker if the token is no longer current. Returns {cancel_requested}."""
        return self._run(self.tx_heartbeat(item_id, token, lease_s))

    def complete(self, item_id: str, token: int, result: Any, actor: str = "worker") -> None:
        self._run(self.tx_finish(item_id, token, "succeeded", actor, "completed", result=result, error_code=None,
                                 error=None))

    def fail(self, item_id: str, token: int, *, code: str, message: str, retryable: bool, actor: str = "worker",
             force_dead_letter: bool = False) -> str:
        return self._run(self.tx_fail(item_id, token, code, message, retryable, actor, force_dead_letter))

    def ack_cancel(self, item_id: str, token: int, actor: str = "worker") -> None:
        self._run(self.tx_finish(item_id, token, "cancelled", actor, "cancel acknowledged by worker",
                                 error_code="cancelled"))

    def release(self, item_id: str, token: int, actor: str = "worker", reason: str = "worker shutdown") -> None:
        """Give an unfinished item back (graceful shutdown): retry_wait without counting a failure."""
        self._run(self.tx_release(item_id, token, actor, reason))

    def cancel(self, item_id: str, actor: str) -> str:
        """Cancel a queued item, or request cancellation of a running one (D-053: status-conditional, 5 rounds)."""
        for _ in range(5):
            r = self._run(self.tx_cancel_round(item_id, actor))
            if r is not None:
                return r
        raise InvalidTransition("item state kept changing; retry")

    def requeue_dead_letter(self, item_id: str, actor: str, reason: str) -> None:
        """Manual, audited replay of a dead-lettered item (e.g. after verifying an unknown side effect)."""
        if not reason.strip():
            raise QueueError("a reason is required for a manual requeue")
        self._run(self.tx_requeue(item_id, actor, reason))

    def reap(self, actor: str = "reaper") -> dict[str, int]:
        """Expire leases and deadlines. Safe to run concurrently (each change is a CAS)."""
        return self._run(self.tx_reap(actor))


class AsyncQueueStore(_QueueLogic):
    """Asynchronous driver (ADR-003): the same transactions on the AsyncEngine; never blocks the event loop."""

    def __init__(self, db, *, max_depth_per_tenant: int = 10_000, backoff_base_s: float = 1.0,
                 backoff_cap_s: float = 300.0, rng: random.Random | None = None,
                 max_running_per_tenant: int | None = None):
        self.db = db
        super().__init__(db.dialect == "postgresql", max_depth_per_tenant=max_depth_per_tenant,
                         backoff_base_s=backoff_base_s, backoff_cap_s=backoff_cap_s, rng=rng,
                         max_running_per_tenant=max_running_per_tenant)

    async def _run(self, gen: Tx, write: bool = True):
        return await run_async(self.db, gen, write)

    async def get(self, item_id: str) -> dict[str, Any] | None:
        return await self._run(self.tx_get(item_id), write=False)

    async def events(self, item_id: str) -> list[dict[str, Any]]:
        return await self._run(self.tx_events(item_id), write=False)

    async def list(self, *, tenant_key: str | None = None, status: str | None = None, limit: int = 50,
                   after: tuple[int, str] | None = None) -> list[dict[str, Any]]:
        return await self._run(self.tx_list(tenant_key, status, limit, after), write=False)

    async def depth(self, tenant_key: str | None = None) -> dict[str, int]:
        return await self._run(self.tx_depth(tenant_key), write=False)

    async def enqueue(self, kind: str, payload: dict[str, Any], *, tenant_key: str = "default", priority: int = 100,
                      max_attempts: int = 3, idempotency_key: str | None = None, deadline_s: float | None = None,
                      actor: str | None = None) -> dict[str, Any]:
        if idempotency_key:
            idempotency_key = f"{tenant_key}/{idempotency_key}"
        row = self.new_row(kind, payload, tenant_key, priority, max_attempts, idempotency_key, deadline_s)
        if idempotency_key:
            existing = await self._run(self.tx_by_key(idempotency_key), write=False)
            if existing:
                if existing["request_hash"] != row["request_hash"] or existing["tenant_key"] != tenant_key:
                    raise IdempotencyMismatch("idempotency key reused with a different request")
                return {**existing, "deduplicated": True}
        try:
            return await self._run(self.tx_enqueue(row, actor))
        except IntegrityError:
            existing = await self._run(self.tx_by_key(idempotency_key), write=False) if idempotency_key else None
            if existing and existing["request_hash"] == row["request_hash"]:
                return {**existing, "deduplicated": True}
            raise

    async def by_key(self, tenant_key: str, key: str) -> dict[str, Any] | None:
        return await self._run(self.tx_by_key(f"{tenant_key}/{key}"), write=False)

    async def claim(self, worker: str, kinds: list[str] | None = None, lease_s: float = 30.0,
                    scan: int = 20) -> Claimed | None:
        return await self._run(self.tx_claim(worker, kinds, lease_s, scan))

    async def heartbeat(self, item_id: str, token: int, lease_s: float = 30.0) -> dict[str, Any]:
        return await self._run(self.tx_heartbeat(item_id, token, lease_s))

    async def complete(self, item_id: str, token: int, result: Any, actor: str = "worker") -> None:
        await self._run(self.tx_finish(item_id, token, "succeeded", actor, "completed", result=result, error_code=None,
                                       error=None))

    async def fail(self, item_id: str, token: int, *, code: str, message: str, retryable: bool, actor: str = "worker",
                   force_dead_letter: bool = False) -> str:
        return await self._run(self.tx_fail(item_id, token, code, message, retryable, actor, force_dead_letter))

    async def ack_cancel(self, item_id: str, token: int, actor: str = "worker") -> None:
        await self._run(self.tx_finish(item_id, token, "cancelled", actor, "cancel acknowledged by worker",
                                       error_code="cancelled"))

    async def release(self, item_id: str, token: int, actor: str = "worker", reason: str = "worker shutdown") -> None:
        await self._run(self.tx_release(item_id, token, actor, reason))

    async def cancel(self, item_id: str, actor: str) -> str:
        for _ in range(5):
            r = await self._run(self.tx_cancel_round(item_id, actor))
            if r is not None:
                return r
        raise InvalidTransition("item state kept changing; retry")

    async def requeue_dead_letter(self, item_id: str, actor: str, reason: str) -> None:
        if not reason.strip():
            raise QueueError("a reason is required for a manual requeue")
        await self._run(self.tx_requeue(item_id, actor, reason))

    async def reap(self, actor: str = "reaper") -> dict[str, int]:
        return await self._run(self.tx_reap(actor))


def check_transition_table() -> None:
    """Sanity check used by tests: terminal states have no exits; every target is a known state."""
    states = set(TRANSITIONS)
    for a, bs in TRANSITIONS.items():
        assert bs <= states, (a, bs - states)
    for t in TERMINAL:
        assert not TRANSITIONS[t]
