"""TraceWriter: asynchronous, tenant-partitioned, batched persistence of trace data (ADR-003 §2.2).

Agent execution never waits for an individual write. Span ends, events, messages, message receipts, checkpoints and
trace start/finish are *operations* appended to a per-tenant FIFO; a background coroutine flushes each tenant's
operations in order, one transaction per batch, inside that tenant's row-level-security context.

Guarantees (each verified by tests/integration/test_trace_writer.py and the rc.2 experiments):
* order: per tenant, operations are applied in the order they were submitted (trace row before its spans, message
  insert before its receipt); event sequence numbers are assigned at creation time by Telemetry
* idempotency: every insert is ``ON CONFLICT DO NOTHING`` on its primary key; retries or duplicate submissions never
  create a second row (duplicates are counted)
* bounded memory + backpressure: ``pending`` is capped by admission control -- producers ``await admit()`` while the
  buffer is above the high-water mark, and the worker stops claiming work; nothing is ever dropped
* retries: transient database errors keep the batch at the head of its queue and retry with exponential backoff
* poison isolation: deterministic errors bisect the batch down to the offending operation; it is recorded (and its
  trace reported incomplete), all other operations are written
* completion barrier: ``await flush_trace(trace_id)`` returns only when every operation of that trace is committed,
  and raises ``TraceIncomplete`` if one was rejected. The worker completes a work item only after this barrier, so a
  crash before it means the item is re-executed (lease takeover) and never "succeeded" with a partial trace.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import and_, update
from sqlalchemy import exc as sa_exc
from sqlalchemy.dialects import postgresql, sqlite

from ..aio_compat import is_loop_incompatibility
from ..security.context import tenant_scope
from ..storage import schema as s
from ..storage.aio import AsyncDB

log = logging.getLogger("agent_observability.writer")

TRANSIENT = (sa_exc.OperationalError, sa_exc.InterfaceError, sa_exc.TimeoutError, ConnectionError, OSError,
             asyncio.TimeoutError)


class TraceIncomplete(RuntimeError):
    code = "trace_incomplete"


@dataclass
class Op:
    kind: str          # trace | trace_update | span | message | message_received | checkpoint
    trace_id: str
    data: Any


@dataclass
class WriterStats:
    submitted: int = 0
    committed: int = 0
    duplicates: int = 0
    batches: int = 0
    retries: int = 0
    poisoned: int = 0
    max_pending: int = 0
    flush_seconds: float = 0.0
    failures: list[str] = field(default_factory=list)


class TraceWriter:
    def __init__(self, db: AsyncDB, *, max_pending: int = 20_000, batch_max: int = 1_000, flush_interval_s: float = 0.02,
                 max_backoff_s: float = 5.0, metrics: Any = None):
        self.db = db
        self.max_pending, self.batch_max, self.flush_interval_s = max_pending, batch_max, flush_interval_s
        self.high_water = int(max_pending * 0.8)
        self.max_backoff_s = max_backoff_s
        self.metrics = metrics
        self.queues: dict[str, deque[Op]] = defaultdict(deque)
        self.pending = 0
        self.per_trace: dict[str, int] = defaultdict(int)
        self.failed_traces: dict[str, str] = {}
        self._poisoned_ops: set[int] = set()  # ids of operations already counted as poisoned
        self.stats = WriterStats()
        self._wake = asyncio.Event()
        self._changed = asyncio.Condition()
        self._task: asyncio.Task | None = None
        self._closing = False
        self.loop = asyncio.get_running_loop()
        self._insert = postgresql.insert if db.dialect == "postgresql" else sqlite.insert

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> TraceWriter:
        if self._task is None:
            self._task = self.loop.create_task(self._run(), name="trace-writer")
        return self

    async def drain(self, timeout_s: float = 60.0) -> bool:
        """Flush everything (graceful shutdown). True if the buffer is empty afterwards."""
        self._wake.set()
        t0 = time.monotonic()
        async with self._changed:
            while self.pending and time.monotonic() - t0 < timeout_s:
                try:
                    await asyncio.wait_for(self._changed.wait(), timeout=0.5)
                except TimeoutError:
                    self._wake.set()
        return self.pending == 0

    async def close(self) -> None:
        await self.drain()
        self._closing = True
        self._wake.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await self.db.dispose()

    # ------------------------------------------------------------------ producer side
    @property
    def pressure(self) -> float:
        return self.pending / self.max_pending

    def submit(self, tenant: str, op: Op) -> None:
        """Non-blocking; callable from the writer's loop thread or (thread-safely) from any other thread."""
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            self._append(tenant, op)
        else:
            self.loop.call_soon_threadsafe(self._append, tenant, op)

    def _append(self, tenant: str, op: Op) -> None:
        self.queues[tenant].append(op)
        self.pending += 1
        self.per_trace[op.trace_id] += 1
        self.stats.submitted += 1
        self.stats.max_pending = max(self.stats.max_pending, self.pending)
        if self.metrics is not None:
            self.metrics.writer_pending.set(self.pending)
        if self.pending >= self.batch_max or op.kind in ("trace_update",):
            self._wake.set()

    async def admit(self) -> None:
        """Backpressure point: suspend the caller while the buffer is above the high-water mark."""
        if self.pending < self.high_water:
            return
        self._wake.set()
        async with self._changed:
            while self.pending >= self.high_water and not self._closing:
                await self._changed.wait()

    async def flush_trace(self, trace_id: str, timeout_s: float = 120.0) -> None:
        """Completion barrier for one trace."""
        self._wake.set()
        deadline = time.monotonic() + timeout_s
        async with self._changed:
            while self.per_trace.get(trace_id, 0) > 0:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TraceIncomplete(f"trace {trace_id}: {self.per_trace.get(trace_id)} operations not "
                                          f"persisted within {timeout_s}s (database unavailable?)")
                try:
                    await asyncio.wait_for(self._changed.wait(), timeout=min(left, 1.0))
                except TimeoutError:
                    self._wake.set()
        self.per_trace.pop(trace_id, None)
        if trace_id in self.failed_traces:
            raise TraceIncomplete(f"trace {trace_id}: {self.failed_traces.pop(trace_id)}")

    # ------------------------------------------------------------------ flusher
    async def _run(self) -> None:
        try:
            await self._loop_body()
        except asyncio.CancelledError:
            # the event loop is shutting down (asyncio.run cancels remaining tasks): release the pool's connections
            # while the loop still exists (aiosqlite / psycopg would otherwise call back into a closed loop)
            await self.db.dispose()
            raise

    async def _loop_body(self) -> None:
        backoff = 0.05
        while not self._closing:
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.flush_interval_s)
            except TimeoutError:
                pass
            self._wake.clear()
            for tenant in [t for t, q in self.queues.items() if q]:
                q = self.queues[tenant]
                while q:
                    batch = [q[i] for i in range(min(len(q), self.batch_max))]
                    t0 = time.perf_counter()
                    try:
                        done = await self._write_with_isolation(tenant, batch)
                    except TRANSIENT as exc:
                        if is_loop_incompatibility(exc):  # D-060: configuration error, retrying cannot help
                            self.stats.failures.append(f"fatal: {exc}")
                            log.critical("trace writer: %s", exc)
                            raise
                        self.stats.retries += 1
                        if self.metrics is not None:
                            self.metrics.writer_retries.inc()
                        log.warning("trace writer: transient database error (%s); retry in %.2fs",
                                    type(exc).__name__, backoff)
                        await asyncio.sleep(backoff)
                        backoff = min(self.max_backoff_s, backoff * 2)
                        break  # next round, same batch (still at the head of the queue)
                    backoff = 0.05
                    self.stats.flush_seconds += time.perf_counter() - t0
                    for _ in range(done):
                        op = q.popleft()
                        self._done(op)
                    async with self._changed:
                        self._changed.notify_all()

    def _done(self, op: Op) -> None:
        self.pending -= 1
        self._poisoned_ops.discard(id(op))
        self.per_trace[op.trace_id] -= 1
        if self.metrics is not None:
            self.metrics.writer_pending.set(self.pending)

    async def _write_with_isolation(self, tenant: str, batch: list[Op]) -> int:
        """Write ``batch``; on a deterministic error bisect it until the offending operation is isolated."""
        try:
            await self._write(tenant, batch)
            return len(batch)
        except TRANSIENT:
            raise
        except sa_exc.SQLAlchemyError as exc:
            if len(batch) == 1:
                op = batch[0]
                msg = f"{op.kind} rejected: {type(exc).__name__}: {str(exc).splitlines()[0][:200]}"
                self.failed_traces[op.trace_id] = msg
                if id(op) in self._poisoned_ops:  # D-070: re-isolated after a transient retry of the same batch
                    return 1
                self._poisoned_ops.add(id(op))
                self.stats.poisoned += 1
                self.stats.failures.append(f"{op.trace_id}: {msg}")
                del self.stats.failures[:-100]
                if self.metrics is not None:
                    self.metrics.writer_poisoned.inc()
                log.error("trace writer: %s", msg)
                return 1
            mid = len(batch) // 2
            n = await self._write_with_isolation(tenant, batch[:mid])
            return n + await self._write_with_isolation(tenant, batch[mid:])

    async def _write(self, tenant: str, batch: list[Op]) -> None:
        with tenant_scope(tenant):
            async with self.db.begin() as c:
                i = 0
                while i < len(batch):  # consecutive operations of the same kind -> one multi-row statement
                    j = i
                    while j < len(batch) and batch[j].kind == batch[i].kind and batch[i].kind in (
                            "trace", "span", "message", "checkpoint"):
                        j += 1
                    if j == i:
                        await self._apply_single(c, batch[i])
                        i += 1
                        continue
                    await self._apply_many(c, batch[i].kind, batch[i:j])
                    i = j
        self.stats.batches += 1
        self.stats.committed += len(batch)
        if self.metrics is not None:
            self.metrics.writer_batches.inc()
            self.metrics.writer_committed.inc(len(batch))

    async def _apply_many(self, c, kind: str, ops: list[Op]) -> None:
        if kind == "span":
            rows = [o.data[0] for o in ops]
            r = await c.execute(self._insert(s.spans).on_conflict_do_nothing().returning(s.spans.c.span_id), rows)
            inserted = {x[0] for x in r.all()}
            self.stats.duplicates += len(rows) - len(inserted)
            evs = [e for o in ops if o.data[0]["span_id"] in inserted for e in o.data[1]]
            if evs:
                await c.execute(self._insert(s.events).on_conflict_do_nothing(), evs)
            return
        table, key = {"trace": (s.traces, "trace_id"), "message": (s.messages, "message_id"),
                      "checkpoint": (s.checkpoints, "checkpoint_id")}[kind]
        rows = [o.data for o in ops]
        r = await c.execute(self._insert(table).on_conflict_do_nothing().returning(table.c[key]), rows)
        self.stats.duplicates += len(rows) - len(r.all())

    async def _apply_single(self, c, op: Op) -> None:
        if op.kind == "trace_update":
            await c.execute(update(s.traces).where(s.traces.c.trace_id == op.trace_id).values(**op.data))
        elif op.kind == "message_received":
            mid, span_id, at = op.data
            await c.execute(update(s.messages).where(and_(s.messages.c.message_id == mid,
                                                          s.messages.c.trace_id == op.trace_id))
                            .values(receive_span_id=span_id, received_at=at))
        else:  # pragma: no cover - guarded by the caller
            raise ValueError(op.kind)
