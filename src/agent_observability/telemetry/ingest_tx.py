"""OTLP batch ingest as ONE transaction body for both drivers (ADR-003; semantics of D-035/D-036/D-048b unchanged).

Per-span outcome: ``rejected`` (trace of another tenant, span id owned by another trace, or a conflict with a row
invisible under RLS), ``duplicate`` (re-export of an existing span) or ``inserted``.

rc.2 D-073: multi-row writes use executemany ("many": one cached compiled statement, batched by SQLAlchemy's
insertmanyvalues) -- ``insert().values([...])`` was recompiled on every request (~5 ms per OTLP batch).
rc.2 concurrency fix: external events carry no sequence; they are numbered after each trace's current maximum.
Two concurrent batches for the same trace could read the same maximum and collide on (trace_id, sequence), which the
fallback path then misreported as "rejected". On PostgreSQL a transaction-scoped advisory lock per trace (taken in
sorted order: no deadlock) serialises numbering for that trace across all API processes; SQLite serialises writers.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, insert, select, text
from sqlalchemy.exc import IntegrityError

from ..storage import schema as s
from ..storage.dual import Tx


def _number(rows, maxima: dict[str, int]) -> list[dict[str, Any]]:
    nxt = {t: m + 1 for t, m in maxima.items()}
    out = []
    for row, evs in rows:
        for e in evs:
            e = dict(e)
            if not e.get("sequence"):
                e["sequence"] = nxt.setdefault(row["trace_id"], 1)
                nxt[row["trace_id"]] += 1
            out.append(e)
    return out


def _maxima(rows) -> Tx:
    need = sorted({r["trace_id"] for r, evs in rows if any(not e.get("sequence") for e in evs)})
    if not need:
        return {}
    got = yield ("rows", select(s.events.c.trace_id, func.max(s.events.c.sequence))
                 .where(s.events.c.trace_id.in_(need)).group_by(s.events.c.trace_id))
    return {t: int(m or 0) for t, m in got}


def tx_ingest_batch(items: list[tuple[dict[str, Any], list[dict[str, Any]]]], tenant_id: str, new_trace,
                    pg: bool, max_spans_per_trace: int = 0) -> Tx:
    """Returns (outcomes, duplicates). rc.2 quota: with ``max_spans_per_trace`` > 0, new spans beyond that many per
    trace (existing rows + this batch, in batch order) are refused with outcome ``over_limit``."""
    if not items:
        return [], 0
    tids = sorted({r["trace_id"] for r, _ in items})
    sids = [r["span_id"] for r, _ in items]
    if pg:  # serialise event numbering per trace across processes (rc.2)
        for t in sorted({r["trace_id"] for r, evs in items if any(not e.get("sequence") for e in evs)}):
            yield ("none", text("SELECT pg_advisory_xact_lock(hashtext(:t))").bindparams(t=t))
    trace_tenant = {r[0]: r[1] for r in (yield ("rows", select(s.traces.c.trace_id, s.traces.c.tenant_id)
                                                .where(s.traces.c.trace_id.in_(tids))))}
    owner = {r[0]: r[1] for r in (yield ("rows", select(s.spans.c.span_id, s.spans.c.trace_id)
                                         .where(s.spans.c.span_id.in_(sids))))}
    foreign: set[str] = {t for t, tn in trace_tenant.items() if (tn or "default") != tenant_id}
    out: list[str | None] = []
    seen: dict[str, str] = {}
    dups = 0
    for row, _ in items:
        tid, sid = row["trace_id"], row["span_id"]
        if tid in foreign or (sid in owner and owner[sid] != tid) or (sid in seen and seen[sid] != tid):
            out.append("rejected")
        elif sid in owner or sid in seen:
            dups += 1
            out.append("duplicate")
        else:
            seen[sid] = tid
            out.append(None)
    if max_spans_per_trace:
        want = sorted({items[i][0]["trace_id"] for i, o in enumerate(out) if o is None})
        have = {r[0]: int(r[1]) for r in (yield ("rows", select(s.spans.c.trace_id, func.count())
                                                 .where(s.spans.c.trace_id.in_(want))
                                                 .group_by(s.spans.c.trace_id)))} if want else {}
        for i, o in enumerate(out):
            if o is None:
                tid = items[i][0]["trace_id"]
                if have.get(tid, 0) >= max_spans_per_trace:
                    out[i] = "over_limit"
                else:
                    have[tid] = have.get(tid, 0) + 1
    cand = [i for i, o in enumerate(out) if o is None]
    if cand:
        ok = yield from _bulk(items, cand, trace_tenant, new_trace)
        if ok:
            for i in cand:
                out[i] = "inserted"
        else:  # a conflict invisible to the lookups (RLS, concurrent writer): decide span by span
            for i in cand:
                res = yield from _one(items[i], trace_tenant, foreign, new_trace)
                if res == "duplicate":
                    dups += 1
                out[i] = res
    return [o or "rejected" for o in out], dups


def _bulk(items, cand, trace_tenant, new_trace) -> Tx:
    rows = [items[i] for i in cand]
    new_traces, seen = [], set()
    for row, _ in rows:
        if row["trace_id"] not in trace_tenant and row["trace_id"] not in seen:
            seen.add(row["trace_id"])
            new_traces.append(new_trace(row))
    sp = yield ("savepoint", None)
    try:
        if new_traces:
            yield ("many", (insert(s.traces), new_traces))
        yield ("many", (insert(s.spans), [r for r, _ in rows]))
        evs = _number(rows, (yield from _maxima(rows)))
        if evs:
            yield ("many", (insert(s.events), evs))
        yield ("sp_commit", sp)
    except IntegrityError:
        yield ("sp_rollback", sp)
        return False
    for t in seen:
        trace_tenant[t] = None
    return True


def _one(item, trace_tenant, foreign, new_trace) -> Tx:
    row, evs = item
    tid = row["trace_id"]
    if tid in foreign:
        return "rejected"
    sp = yield ("savepoint", None)
    try:
        if tid not in trace_tenant:
            yield ("none", insert(s.traces).values(**new_trace(row)))
        yield ("none", insert(s.spans).values(**row))
        ev = _number([(row, evs)], (yield from _maxima([(row, evs)])))
        if ev:
            yield ("many", (insert(s.events), ev))
        yield ("sp_commit", sp)
    except IntegrityError:
        yield ("sp_rollback", sp)
        same = yield ("first", select(s.spans.c.trace_id).where(s.spans.c.span_id == row["span_id"]))
        if same is not None and same["trace_id"] == tid:  # concurrent re-export of the same span
            return "duplicate"
        if tid not in trace_tenant:
            foreign.add(tid)  # invisible trace of another tenant (RLS): reject the rest of it too
        return "rejected"
    trace_tenant.setdefault(tid, None)
    return "inserted"
