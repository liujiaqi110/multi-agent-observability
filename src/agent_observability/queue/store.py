"""Durable work queue (ADR-002): state machine, leases, fencing tokens, retries, DLQ, cancellation, deadlines.

Every state change is a single conditional UPDATE (compare-and-set on ``version`` or on ``fencing_token`` +
``status``) and writes a row to ``work_item_events`` in the same transaction. On PostgreSQL candidate rows are
locked with ``FOR UPDATE SKIP LOCKED`` so concurrent workers do not contend on the same row; on SQLite (dev only)
the CAS alone guarantees that at most one claimer wins.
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


class QueueStore:
    def __init__(self, store: Store, *, max_depth_per_tenant: int = 10_000, backoff_base_s: float = 1.0,
                 backoff_cap_s: float = 300.0, rng: random.Random | None = None):
        self.store = store
        self.engine = store.engine
        self.pg = self.engine.dialect.name == "postgresql"
        self.max_depth = max_depth_per_tenant
        self.backoff_base_s = backoff_base_s
        self.backoff_cap_s = backoff_cap_s
        self.rng = rng or random.Random()

    # ----------------------------------------------------------------------- helpers
    @staticmethod
    def _event(c, item_id: str, frm: str | None, to: str, token: int | None, actor: str | None, reason: str | None):
        c.execute(insert(s.work_item_events).values(item_id=item_id, from_status=frm, to_status=to, fencing_token=token,
                                                    actor=actor, reason=(reason or "")[:2000], at=utc_now_iso()))

    def get(self, item_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as c:
            r = c.execute(select(s.work_items).where(s.work_items.c.id == item_id)).first()
            return dict(r._mapping) if r else None

    def events(self, item_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            q = select(s.work_item_events).where(s.work_item_events.c.item_id == item_id).order_by(s.work_item_events.c.id)
            return [dict(r._mapping) for r in c.execute(q)]

    def list(self, *, tenant_key: str | None = None, status: str | None = None, limit: int = 50,
             after: tuple[int, str] | None = None) -> list[dict[str, Any]]:
        """Keyset pagination ordered by (created_ns DESC, id DESC); ``after`` = last (created_ns, id) seen."""
        q = select(s.work_items)
        if tenant_key:
            q = q.where(s.work_items.c.tenant_key == tenant_key)
        if status:
            q = q.where(s.work_items.c.status == status)
        if after:
            q = q.where(or_(s.work_items.c.created_ns < after[0],
                            and_(s.work_items.c.created_ns == after[0], s.work_items.c.id < after[1])))
        q = q.order_by(s.work_items.c.created_ns.desc(), s.work_items.c.id.desc()).limit(min(max(limit, 1), 500))
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q)]

    def depth(self, tenant_key: str | None = None) -> dict[str, int]:
        q = select(s.work_items.c.status, func.count()).group_by(s.work_items.c.status)
        if tenant_key:
            q = q.where(s.work_items.c.tenant_key == tenant_key)
        with self.engine.connect() as c:
            return {r[0]: int(r[1]) for r in c.execute(q)}

    # ------------------------------------------------------------------------ enqueue
    def enqueue(self, kind: str, payload: dict[str, Any], *, tenant_key: str = "default", priority: int = 100,
                max_attempts: int = 3, idempotency_key: str | None = None, deadline_s: float | None = None,
                actor: str | None = None) -> dict[str, Any]:
        h = _hash({"kind": kind, "payload": payload, "tenant": tenant_key})
        if idempotency_key:  # v1.4: keys are namespaced per tenant (no cross-tenant collision / lookup)
            idempotency_key = f"{tenant_key}/{idempotency_key}"
            existing = self._by_key(idempotency_key)
            if existing:
                if existing["request_hash"] != h or existing["tenant_key"] != tenant_key:
                    raise IdempotencyMismatch("idempotency key reused with a different request")
                return {**existing, "deduplicated": True}
        t = now_ns()
        row = {"id": new_id(), "kind": kind, "tenant_key": tenant_key, "payload": payload, "status": "queued",
               "priority": priority, "attempts": 0, "max_attempts": max_attempts, "run_after_ns": 0,
               "fencing_token": 0, "cancel_requested": False, "idempotency_key": idempotency_key, "request_hash": h,
               "deadline_ns": t + int(deadline_s * 1e9) if deadline_s else None, "version": 0, "created_ns": t,
               "created_at": utc_now_iso(), "updated_at": utc_now_iso()}
        try:
            with self.engine.begin() as c:  # one transaction: backpressure check + insert + audit event
                active = c.execute(select(func.count()).select_from(s.work_items).where(and_(
                    s.work_items.c.tenant_key == tenant_key,
                    s.work_items.c.status.in_(("queued", "running", "retry_wait"))))).scalar_one()
                if active >= self.max_depth:
                    raise QueueFull(f"tenant {tenant_key} has {active} active items (max {self.max_depth})")
                c.execute(insert(s.work_items).values(**row))
                self._event(c, row["id"], None, "queued", 0, actor, "enqueued")
        except IntegrityError:
            existing = self._by_key(idempotency_key) if idempotency_key else None
            if existing and existing["request_hash"] == h:
                return {**existing, "deduplicated": True}
            raise
        return {**row, "deduplicated": False}

    def by_key(self, tenant_key: str, key: str) -> dict[str, Any] | None:
        return self._by_key(f"{tenant_key}/{key}")

    def _by_key(self, key: str) -> dict[str, Any] | None:
        with self.engine.connect() as c:
            r = c.execute(select(s.work_items).where(s.work_items.c.idempotency_key == key)).first()
            return dict(r._mapping) if r else None

    # -------------------------------------------------------------------------- claim
    def claim(self, worker: str, kinds: list[str] | None = None, lease_s: float = 30.0,
              scan: int = 20) -> Claimed | None:
        t = now_ns()
        cond = and_(s.work_items.c.status.in_(CLAIMABLE), s.work_items.c.run_after_ns <= t,
                    s.work_items.c.cancel_requested.is_(False),
                    or_(s.work_items.c.deadline_ns.is_(None), s.work_items.c.deadline_ns > t))
        if kinds:
            cond = and_(cond, s.work_items.c.kind.in_(kinds))
        q = select(s.work_items).where(cond).order_by(s.work_items.c.priority, s.work_items.c.created_ns).limit(scan)
        if self.pg:
            q = q.with_for_update(skip_locked=True)
        with self.engine.begin() as c:
            cands = [dict(r._mapping) for r in c.execute(q)]
            if not cands:
                return None
            best_pri = cands[0]["priority"]
            cands = [x for x in cands if x["priority"] == best_pri]
            if len({x["tenant_key"] for x in cands}) > 1:  # fairness: tenant with the fewest running items
                running = dict(c.execute(select(s.work_items.c.tenant_key, func.count()).where(
                    s.work_items.c.status == "running").group_by(s.work_items.c.tenant_key)).all())
                cands.sort(key=lambda x: (running.get(x["tenant_key"], 0), x["created_ns"]))
            for r in cands:
                res = c.execute(update(s.work_items).where(and_(
                    s.work_items.c.id == r["id"], s.work_items.c.version == r["version"],
                    s.work_items.c.status.in_(CLAIMABLE))).values(
                    status="running", attempts=r["attempts"] + 1, lease_owner=worker,
                    lease_expires_ns=t + int(lease_s * 1e9), fencing_token=r["fencing_token"] + 1,
                    version=r["version"] + 1, updated_at=utc_now_iso()))
                if res.rowcount == 1:
                    self._event(c, r["id"], r["status"], "running", r["fencing_token"] + 1, worker,
                                f"claim attempt {r['attempts'] + 1}")
                    return Claimed(r["id"], r["kind"], r["tenant_key"], r["payload"] or {}, r["attempts"] + 1,
                                   r["max_attempts"], r["fencing_token"] + 1, r["deadline_ns"])
        return None

    # ---------------------------------------------------------------- worker writes
    def _fenced(self, c, item_id: str, token: int):
        return and_(s.work_items.c.id == item_id, s.work_items.c.fencing_token == token,
                    s.work_items.c.status == "running")

    def heartbeat(self, item_id: str, token: int, lease_s: float = 30.0) -> dict[str, Any]:
        """Extend the lease. Raises StaleWorker if the token is no longer current. Returns {cancel_requested}."""
        with self.engine.begin() as c:
            res = c.execute(update(s.work_items).where(self._fenced(c, item_id, token)).values(
                lease_expires_ns=now_ns() + int(lease_s * 1e9), updated_at=utc_now_iso()))
            if res.rowcount != 1:
                raise StaleWorker(f"lease of {item_id} lost (token {token})")
            r = c.execute(select(s.work_items.c.cancel_requested).where(s.work_items.c.id == item_id)).first()
            return {"cancel_requested": bool(r[0])}

    def _finish(self, item_id: str, token: int, to: str, actor: str, reason: str | None, **values: Any) -> None:
        with self.engine.begin() as c:
            res = c.execute(update(s.work_items).where(self._fenced(c, item_id, token)).values(
                status=to, lease_owner=None, lease_expires_ns=None, version=s.work_items.c.version + 1,
                updated_at=utc_now_iso(), **values))
            if res.rowcount != 1:
                raise StaleWorker(f"{item_id}: write with stale token {token} rejected")
            self._event(c, item_id, "running", to, token, actor, reason)

    def complete(self, item_id: str, token: int, result: Any, actor: str = "worker") -> None:
        self._finish(item_id, token, "succeeded", actor, "completed", result=result, error_code=None, error=None)

    def fail(self, item_id: str, token: int, *, code: str, message: str, retryable: bool, actor: str = "worker",
             force_dead_letter: bool = False) -> str:
        item = self.get(item_id)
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
        self._finish(item_id, token, to, actor, f"{code}: {message}", error_code=code, error=message[:4000], **extra)
        return to

    def ack_cancel(self, item_id: str, token: int, actor: str = "worker") -> None:
        self._finish(item_id, token, "cancelled", actor, "cancel acknowledged by worker", error_code="cancelled")

    def release(self, item_id: str, token: int, actor: str = "worker", reason: str = "worker shutdown") -> None:
        """Give an unfinished item back (graceful shutdown): retry_wait without counting a failure."""
        with self.engine.begin() as c:
            res = c.execute(update(s.work_items).where(self._fenced(c, item_id, token)).values(
                status="retry_wait", run_after_ns=0, lease_owner=None, lease_expires_ns=None,
                attempts=s.work_items.c.attempts - 1, version=s.work_items.c.version + 1, updated_at=utc_now_iso()))
            if res.rowcount != 1:
                raise StaleWorker(f"{item_id}: release with stale token rejected")
            self._event(c, item_id, "running", "retry_wait", token, actor, reason)

    # ------------------------------------------------------------------ control plane
    def cancel(self, item_id: str, actor: str) -> str:
        """Cancel a queued item, or request cancellation of a running one.

        D-053: the former read-then-CAS-on-version raised "concurrent change" whenever a claim or a heartbeat bumped
        the version in between (seen as HTTP 409 for 13 of 3200 API cancels and as a flaky test on Linux). Each step is
        now one conditional UPDATE on the *status* (heartbeats do not change it); if the status moved between steps
        (e.g. queued -> running) the next round sees the new state. Bounded: 5 rounds."""
        for _ in range(5):
            with self.engine.begin() as c:
                w = s.work_items.c
                for frm in ("queued", "retry_wait"):
                    res = c.execute(update(s.work_items).where(and_(w.id == item_id, w.status == frm))
                                    .values(status="cancelled", version=w.version + 1, error_code="cancelled",
                                            updated_at=utc_now_iso()))
                    if res.rowcount == 1:
                        r = c.execute(select(w.fencing_token).where(w.id == item_id)).first()
                        self._event(c, item_id, frm, "cancelled", r[0] if r else None, actor, "cancelled before run")
                        return "cancelled"
                res = c.execute(update(s.work_items).where(and_(w.id == item_id, w.status == "running"))
                                .values(cancel_requested=True, updated_at=utc_now_iso()))
                if res.rowcount == 1:
                    r = c.execute(select(w.fencing_token).where(w.id == item_id)).first()
                    self._event(c, item_id, "running", "running", r[0] if r else None, actor, "cancel requested")
                    return "cancel_requested"
                r = c.execute(select(w.status).where(w.id == item_id)).first()
                if r is None:
                    raise QueueError(f"unknown item {item_id}")
                if r[0] not in ("queued", "retry_wait", "running"):
                    raise InvalidTransition(f"cannot cancel an item in state {r[0]}")
        raise InvalidTransition("item state kept changing; retry")

    def requeue_dead_letter(self, item_id: str, actor: str, reason: str) -> None:
        """Manual, audited replay of a dead-lettered item (e.g. after verifying an unknown side effect)."""
        if not reason.strip():
            raise QueueError("a reason is required for a manual requeue")
        with self.engine.begin() as c:
            res = c.execute(update(s.work_items).where(and_(s.work_items.c.id == item_id,
                                                            s.work_items.c.status == "dead_letter")).values(
                status="queued", attempts=0, run_after_ns=0, cancel_requested=False, version=s.work_items.c.version + 1,
                updated_at=utc_now_iso()))
            if res.rowcount != 1:
                raise InvalidTransition("only dead_letter items can be requeued")
            self._event(c, item_id, "dead_letter", "queued", None, actor, f"manual requeue: {reason}")

    @staticmethod
    def _abandon_attempt_traces(c, r: dict[str, Any]) -> None:
        """D-050: the attempt whose lease was taken away leaves its trace in 'running' forever unless it is marked.
        A stale worker that still finishes overwrites the status with its real outcome (its trace keeps its
        ``work_attempt`` attribute, so it stays distinguishable from the attempt that produced the item's result)."""
        c.execute(update(s.traces).where(and_(
            s.traces.c.tenant_id == r["tenant_key"], s.traces.c.start_ns >= r["created_ns"],
            s.traces.c.status == "running",
            s.traces.c.attributes["work_item_id"].as_string() == r["id"])).values(status="abandoned"))

    def reap(self, actor: str = "reaper") -> dict[str, int]:
        """Expire leases and deadlines. Safe to run concurrently (each change is a CAS)."""
        t = now_ns()
        out = {"lease_expired_retry": 0, "lease_expired_dead_letter": 0, "timed_out": 0, "cancelled": 0}
        with self.engine.begin() as c:
            # only rows that can actually change: expired leases, passed deadlines, or cancel requests that no live
            # worker can acknowledge any more (R3-007: they used to stay in retry_wait forever)
            rows = [dict(r._mapping) for r in c.execute(select(s.work_items).where(or_(
                and_(s.work_items.c.status == "running", s.work_items.c.lease_expires_ns <= t),
                and_(s.work_items.c.status.in_(("queued", "running", "retry_wait")),
                     s.work_items.c.deadline_ns.is_not(None), s.work_items.c.deadline_ns <= t),
                and_(s.work_items.c.status.in_(("queued", "retry_wait")), s.work_items.c.cancel_requested.is_(True)))))]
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
                res = c.execute(update(s.work_items).where(and_(s.work_items.c.id == r["id"],
                                                                s.work_items.c.version == r["version"])).values(
                    status=to, lease_owner=None, lease_expires_ns=None, version=r["version"] + 1,
                    updated_at=utc_now_iso(), **extra))
                if res.rowcount == 1:
                    self._event(c, r["id"], r["status"], to, r["fencing_token"], actor, reason)
                    if r["status"] == "running":
                        self._abandon_attempt_traces(c, r)
                    key = {"timed_out": "timed_out", "retry_wait": "lease_expired_retry",
                           "cancelled": "cancelled"}.get(to, "lease_expired_dead_letter")
                    out[key] += 1
        return out


def check_transition_table() -> None:
    """Sanity check used by tests: terminal states have no exits; every target is a known state."""
    states = set(TRANSITIONS)
    for a, bs in TRANSITIONS.items():
        assert bs <= states, (a, bs - states)
    for t in TERMINAL:
        assert not TRANSITIONS[t]
