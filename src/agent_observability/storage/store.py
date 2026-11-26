"""Persistence layer for traces, spans, events, messages and evaluation artefacts."""

from __future__ import annotations

import threading
from collections.abc import Iterable
from contextlib import contextmanager
from typing import Any

from sqlalchemy import Engine, and_, case, create_engine, event, func, insert, select, update
from sqlalchemy.exc import IntegrityError

from ..utils import ns_to_iso, utc_now_iso
from . import schema as s


def pool_settings(aux: bool = False) -> dict[str, int]:
    """Per-process PostgreSQL pool (D-047). Every process holds up to ``pool_size + max_overflow`` connections on the
    main engine and the aux (ground-truth) engine; the sum over all processes must stay below the server's
    ``max_connections`` (see docs/v1.6/deployment.md, "connection budget"). A request that cannot get a connection
    within ``pool_timeout`` seconds fails instead of queueing without bound."""
    import os

    if aux:
        return {"pool_size": int(os.environ.get("MAO_DB_AUX_POOL_SIZE", "1")),
                "max_overflow": int(os.environ.get("MAO_DB_AUX_MAX_OVERFLOW", "2")),
                "pool_timeout": int(os.environ.get("MAO_DB_POOL_TIMEOUT", "10"))}
    return {"pool_size": int(os.environ.get("MAO_DB_POOL_SIZE", "5")),
            "max_overflow": int(os.environ.get("MAO_DB_MAX_OVERFLOW", "5")),
            "pool_timeout": int(os.environ.get("MAO_DB_POOL_TIMEOUT", "10"))}


def make_engine(url: str, aux: bool = False) -> Engine:
    kwargs: dict[str, Any] = {"future": True}
    if url.startswith("postgresql"):
        kwargs.update(pool_settings(aux), pool_pre_ping=True)
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
    engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _pragma(dbapi_conn, _rec):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.close()

    return engine


SCHEMA_LOCK_KEY = 0x4D414F5343  # "MAOSC": PostgreSQL advisory lock serialising schema creation / migrations


@contextmanager
def schema_lock(engine: Engine):
    """Serialise DDL across processes (D-027: concurrent create_all on an empty PostgreSQL database raced on
    pg_type and crashed workers). No-op on SQLite (dev; single file lock already serialises writers)."""
    if engine.dialect.name != "postgresql":
        yield
        return
    from sqlalchemy import text

    with engine.connect() as c:
        c.execute(text("SELECT pg_advisory_lock(:k)"), {"k": SCHEMA_LOCK_KEY})
        c.commit()
        try:
            yield
        finally:
            c.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": SCHEMA_LOCK_KEY})
            c.commit()


def _row(r) -> dict[str, Any]:
    return dict(r._mapping)


class Store:
    """Thread-safe facade over the platform database."""

    def __init__(self, url: str, auto_migrate: bool = True):
        self.url = url
        self.engine = make_engine(url)
        from ..security.context import install_rls_context

        install_rls_context(self.engine)
        if auto_migrate:  # development default; production runs `mao db migrate` explicitly (ADR-002)
            from . import migrations

            with schema_lock(self.engine):
                s.metadata.create_all(self.engine)
                self._migrate()
                migrations.migrate(self.engine, locked=True)
        self._lock = threading.Lock()
        self.duplicate_span_exports = 0

    def _migrate(self) -> None:
        """Additive, idempotent migrations for databases created by older versions."""
        from sqlalchemy import inspect, text

        insp = inspect(self.engine)
        for table in s.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name not in have:
                    ddl = col.type.compile(self.engine.dialect)
                    with self.engine.begin() as c:
                        c.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {col.name} {ddl}'))

    # ------------------------------------------------------------------ traces
    def create_trace(self, row: dict[str, Any]) -> None:
        row = dict(row)
        row.setdefault("started_at", ns_to_iso(row["start_ns"]))
        with self.engine.begin() as c:
            c.execute(insert(s.traces).values(**row))

    def finish_trace(self, trace_id: str, **values: Any) -> None:
        if "end_ns" in values and "ended_at" not in values:
            values["ended_at"] = ns_to_iso(values["end_ns"])
        with self.engine.begin() as c:
            c.execute(update(s.traces).where(s.traces.c.trace_id == trace_id).values(**values))

    def trace_exists(self, trace_id: str) -> bool:
        with self.engine.connect() as c:
            return c.execute(select(s.traces.c.trace_id).where(s.traces.c.trace_id == trace_id)).first() is not None

    def get_trace(self, trace_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as c:
            r = c.execute(select(s.traces).where(s.traces.c.trace_id == trace_id)).first()
            return _row(r) if r else None

    def list_traces(
        self,
        *,
        status: str | None = None,
        scenario_id: str | None = None,
        experiment_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
        tenant_id: str | None = None,
    ) -> list[dict[str, Any]]:
        q = select(s.traces).order_by(s.traces.c.start_ns.desc()).limit(limit).offset(offset)
        conds = []
        if tenant_id is not None:
            conds.append(s.traces.c.tenant_id == tenant_id)
        if status:
            conds.append(s.traces.c.status == status)
        if scenario_id:
            conds.append(s.traces.c.scenario_id == scenario_id)
        if experiment_id:
            conds.append(s.traces.c.experiment_id == experiment_id)
        if conds:
            q = q.where(and_(*conds))
        with self.engine.connect() as c:
            return [_row(r) for r in c.execute(q)]

    def count_traces(self, tenant_id: str | None = None) -> int:
        q = select(func.count()).select_from(s.traces)
        if tenant_id is not None:
            q = q.where(s.traces.c.tenant_id == tenant_id)
        with self.engine.connect() as c:
            return int(c.execute(q).scalar_one())

    # ------------------------------------------------------------------- spans
    def insert_span(self, row: dict[str, Any], events: Iterable[dict[str, Any]] = ()) -> bool:
        """Insert a span and its events. Returns False (and counts) on duplicate export."""
        with self._lock:
            try:
                with self.engine.begin() as c:
                    c.execute(insert(s.spans).values(**row))
                    evs = [dict(e) for e in events]
                    if any(not e.get("sequence") for e in evs):
                        # D-036: external (OTLP) events carry no platform sequence; number them after the trace's
                        # current maximum inside the same transaction (sequence is unique per trace)
                        nxt = int(c.execute(select(func.coalesce(func.max(s.events.c.sequence), 0)).where(
                            s.events.c.trace_id == row["trace_id"])).scalar_one()) + 1
                        for e in evs:
                            if not e.get("sequence"):
                                e["sequence"] = nxt
                                nxt += 1
                    if evs:
                        c.execute(insert(s.events), evs)
                return True
            except IntegrityError:
                with self.engine.connect() as c:
                    exists = c.execute(select(s.spans.c.span_id).where(s.spans.c.span_id == row["span_id"])).first()
                if exists is None:
                    raise  # not a duplicate export (e.g. FK / constraint error): surface it (IR-014)
                self.duplicate_span_exports += 1
                return False

    def span_owner(self, span_id: str) -> str | None:
        """trace id of an existing span (v1.4 OTLP cross-tenant check)."""
        with self.engine.connect() as c:
            r = c.execute(select(s.spans.c.trace_id).where(s.spans.c.span_id == span_id)).first()
            return r[0] if r else None

    def ingest_external_batch(self, items: list[tuple[dict[str, Any], list[dict[str, Any]]]], *, tenant_id: str,
                              new_trace: Any) -> list[str]:
        """D-048: persist one OTLP batch in ONE transaction (a savepoint per span) with one lookup for the batch's
        traces and one for its span ids. Per-span outcome, identical to the former per-span path:
        ``rejected`` (trace of another tenant, span id owned by another trace, or a conflict with a row invisible under
        RLS -- D-035), ``duplicate`` (re-export of an existing span) or ``inserted``. ``new_trace(row)`` builds the
        placeholder trace row for an unknown trace."""
        if not items:
            return []
        tids = sorted({r["trace_id"] for r, _ in items})
        sids = [r["span_id"] for r, _ in items]
        with self._lock, self.engine.begin() as c:
            trace_tenant = {t: tn for t, tn in c.execute(
                select(s.traces.c.trace_id, s.traces.c.tenant_id).where(s.traces.c.trace_id.in_(tids)))}
            owner = {sp: t for sp, t in c.execute(
                select(s.spans.c.span_id, s.spans.c.trace_id).where(s.spans.c.span_id.in_(sids)))}
            foreign: set[str] = {t for t, tn in trace_tenant.items() if (tn or "default") != tenant_id}
            # classification that needs no write: rejected / duplicate / candidate
            out: list[str | None] = []
            seen: dict[str, str] = {}
            for row, _ in items:
                tid, sid = row["trace_id"], row["span_id"]
                if tid in foreign or (sid in owner and owner[sid] != tid) or (sid in seen and seen[sid] != tid):
                    out.append("rejected")
                elif sid in owner or sid in seen:
                    self.duplicate_span_exports += 1
                    out.append("duplicate")
                else:
                    seen[sid] = tid
                    out.append(None)
            cand = [i for i, o in enumerate(out) if o is None]
            if cand and self._bulk_insert(c, [items[i] for i in cand], trace_tenant, new_trace):
                for i in cand:
                    out[i] = "inserted"
            elif cand:  # a conflict invisible to the lookups (RLS, concurrent writer): decide span by span
                for i, res in zip(cand, self._insert_one_by_one(c, [items[i] for i in cand], trace_tenant, foreign,
                                                                 new_trace), strict=True):
                    out[i] = res
        return [o or "rejected" for o in out]

    @staticmethod
    def _number_events(c, rows: list[tuple[dict[str, Any], list[dict[str, Any]]]]) -> list[dict[str, Any]]:
        """D-036: external events carry no sequence; number them after each trace's current maximum."""
        need = sorted({r["trace_id"] for r, evs in rows if any(not e.get("sequence") for e in evs)})
        nxt = {t: 1 for t in need}
        if need:
            for t, m in c.execute(select(s.events.c.trace_id, func.max(s.events.c.sequence))
                                  .where(s.events.c.trace_id.in_(need)).group_by(s.events.c.trace_id)):
                nxt[t] = int(m or 0) + 1
        out = []
        for row, evs in rows:
            for e in evs:
                e = dict(e)
                if not e.get("sequence"):
                    e["sequence"] = nxt[row["trace_id"]]
                    nxt[row["trace_id"]] += 1
                out.append(e)
        return out

    def _bulk_insert(self, c, rows, trace_tenant: dict[str, Any], new_trace) -> bool:
        """All candidate rows with three multi-row statements inside a savepoint; False (rolled back) on conflict."""
        new_traces, seen = [], set()
        for row, _ in rows:
            if row["trace_id"] not in trace_tenant and row["trace_id"] not in seen:
                seen.add(row["trace_id"])
                new_traces.append(new_trace(row))
        sp = c.begin_nested()
        try:
            if new_traces:
                c.execute(insert(s.traces), new_traces)
            c.execute(insert(s.spans), [r for r, _ in rows])
            evs = self._number_events(c, rows)
            if evs:
                c.execute(insert(s.events), evs)
            sp.commit()
        except IntegrityError:
            sp.rollback()
            return False
        for t in seen:
            trace_tenant[t] = None
        return True

    def _insert_one_by_one(self, c, rows, trace_tenant: dict[str, Any], foreign: set[str], new_trace) -> list[str]:
        res = []
        for row, evs in rows:
            tid = row["trace_id"]
            if tid in foreign:
                res.append("rejected")
                continue
            sp = c.begin_nested()
            try:
                if tid not in trace_tenant:
                    c.execute(insert(s.traces).values(**new_trace(row)))
                c.execute(insert(s.spans).values(**row))
                ev = self._number_events(c, [(row, evs)])
                if ev:
                    c.execute(insert(s.events), ev)
                sp.commit()
            except IntegrityError:
                sp.rollback()
                same = c.execute(select(s.spans.c.trace_id).where(s.spans.c.span_id == row["span_id"])).first()
                if same is not None and same[0] == tid:  # concurrent re-export of the same span
                    self.duplicate_span_exports += 1
                    res.append("duplicate")
                    continue
                if tid not in trace_tenant:
                    foreign.add(tid)  # invisible trace of another tenant (RLS): reject the rest of it too
                res.append("rejected")
                continue
            trace_tenant.setdefault(tid, None)
            res.append("inserted")
        return res

    def get_spans(self, trace_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            q = select(s.spans).where(s.spans.c.trace_id == trace_id).order_by(s.spans.c.start_ns, s.spans.c.span_id)
            return [_row(r) for r in c.execute(q)]

    def get_events(self, trace_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            q = select(s.events).where(s.events.c.trace_id == trace_id).order_by(s.events.c.sequence)
            return [_row(r) for r in c.execute(q)]

    # ---------------------------------------------------------------- messages
    def insert_message(self, row: dict[str, Any]) -> None:
        with self.engine.begin() as c:
            c.execute(insert(s.messages).values(**row))

    def mark_message_received(self, message_id: str, receive_span_id: str, received_at: str,
                              trace_id: str | None = None) -> None:
        cond = s.messages.c.message_id == message_id
        if trace_id is not None:  # R3-004: external receive spans may only complete a message of THEIR trace
            cond = and_(cond, s.messages.c.trace_id == trace_id)
        with self.engine.begin() as c:
            c.execute(update(s.messages).where(cond).values(receive_span_id=receive_span_id, received_at=received_at))

    def get_messages(self, trace_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            q = select(s.messages).where(s.messages.c.trace_id == trace_id).order_by(s.messages.c.sent_at)
            return [_row(r) for r in c.execute(q)]

    # ------------------------------------------------------------- checkpoints
    def insert_checkpoint(self, row: dict[str, Any]) -> None:
        with self.engine.begin() as c:
            c.execute(insert(s.checkpoints).values(**row))

    def get_checkpoints(self, trace_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            q = select(s.checkpoints).where(s.checkpoints.c.trace_id == trace_id).order_by(s.checkpoints.c.sequence)
            return [_row(r) for r in c.execute(q)]

    # ------------------------------------------------------------- evaluations
    def insert_evaluations(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        with self.engine.begin() as c:
            c.execute(insert(s.evaluations), rows)

    def get_evaluations(self, trace_id: str, evaluation_run_id: str | None = None) -> list[dict[str, Any]]:
        q = select(s.evaluations).where(s.evaluations.c.trace_id == trace_id)
        if evaluation_run_id:
            q = q.where(s.evaluations.c.evaluation_run_id == evaluation_run_id)
        with self.engine.connect() as c:
            return [_row(r) for r in c.execute(q.order_by(s.evaluations.c.id))]

    def latest_evaluation_run(self, trace_id: str) -> str | None:
        with self.engine.connect() as c:
            r = c.execute(
                select(s.evaluations.c.evaluation_run_id)
                .where(s.evaluations.c.trace_id == trace_id)
                .order_by(s.evaluations.c.id.desc())
                .limit(1)
            ).first()
            return r[0] if r else None

    def insert_annotation(self, row: dict[str, Any]) -> int:
        row = {**row, "created_at": row.get("created_at") or utc_now_iso()}
        with self.engine.begin() as c:
            res = c.execute(insert(s.annotations).values(**row))
            return int(res.inserted_primary_key[0])

    def get_annotations(self, trace_id: str | None = None) -> list[dict[str, Any]]:
        q = select(s.annotations)
        if trace_id:
            q = q.where(s.annotations.c.trace_id == trace_id)
        with self.engine.connect() as c:
            return [_row(r) for r in c.execute(q.order_by(s.annotations.c.id))]

    # ------------------------------------------------------------ attributions
    def insert_attribution(self, row: dict[str, Any]) -> int:
        row = {**row, "created_at": row.get("created_at") or utc_now_iso()}
        with self.engine.begin() as c:
            res = c.execute(insert(s.attributions).values(**row))
            return int(res.inserted_primary_key[0])

    def get_attributions(self, trace_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            q = select(s.attributions).where(s.attributions.c.trace_id == trace_id).order_by(s.attributions.c.id)
            return [_row(r) for r in c.execute(q)]

    # ----------------------------------------------------------------- replays
    def insert_replay(self, row: dict[str, Any]) -> None:
        row = {**row, "created_at": row.get("created_at") or utc_now_iso()}
        with self.engine.begin() as c:
            c.execute(insert(s.replays).values(**row))

    def get_replays(self, trace_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            q = select(s.replays).where(s.replays.c.source_trace_id == trace_id).order_by(s.replays.c.created_at)
            return [_row(r) for r in c.execute(q)]

    # ------------------------------------------------------------------- jobs
    def create_job(self, kind: str, params: dict[str, Any]) -> dict[str, Any]:
        from ..utils import new_id

        row = {"id": new_id(), "kind": kind, "params": params, "status": "queued", "attempts": 0,
               "created_at": utc_now_iso(), "updated_at": utc_now_iso()}
        with self.engine.begin() as c:
            c.execute(insert(s.jobs).values(**row))
        return row

    def update_job(self, job_id: str, **values: Any) -> None:
        values["updated_at"] = utc_now_iso()
        with self.engine.begin() as c:
            c.execute(update(s.jobs).where(s.jobs.c.id == job_id).values(**values))

    def claim_next_job(self) -> dict[str, Any] | None:
        """Atomically move the oldest queued job to running (compare-and-set on status)."""
        with self._lock:
            with self.engine.begin() as c:
                r = c.execute(select(s.jobs).where(s.jobs.c.status == "queued").order_by(s.jobs.c.created_at).limit(1)).first()
                if r is None:
                    return None
                res = c.execute(update(s.jobs).where(and_(s.jobs.c.id == r.id, s.jobs.c.status == "queued"))
                                .values(status="running", attempts=r.attempts + 1, updated_at=utc_now_iso()))
                if res.rowcount != 1:
                    return None
            return {**_row(r), "status": "running", "attempts": r.attempts + 1}

    def recover_jobs(self, max_attempts: int = 2) -> list[str]:
        """Jobs left 'running' by a dead process are re-queued (or failed after max_attempts)."""
        with self.engine.begin() as c:
            rows = [_row(r) for r in c.execute(select(s.jobs).where(s.jobs.c.status == "running"))]
            for r in rows:
                st = "queued" if r["attempts"] < max_attempts else "failed"
                c.execute(update(s.jobs).where(s.jobs.c.id == r["id"]).values(
                    status=st, error="interrupted by process restart", updated_at=utc_now_iso()))
        return [r["id"] for r in rows]

    def list_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            return [_row(r) for r in c.execute(select(s.jobs).order_by(s.jobs.c.created_at.desc()).limit(limit))]

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as c:
            r = c.execute(select(s.jobs).where(s.jobs.c.id == job_id)).first()
            return _row(r) if r else None

    # -------------------------------------------------------------- retention
    def apply_retention(self, older_than_days: float, mode: str = "payloads",
                        tenant_id: str | None = None) -> dict[str, int]:
        """mode='payloads': blank span/event/message payloads of old traces (structure kept);
        mode='delete': delete old traces and everything attached (cascade)."""
        from ..utils import now_ns

        cutoff = now_ns() - int(older_than_days * 86400 * 1e9)
        with self.engine.begin() as c:
            q = select(s.traces.c.trace_id).where(s.traces.c.start_ns < cutoff)
            if tenant_id is not None:
                q = q.where(s.traces.c.tenant_id == tenant_id)
            ids = [r[0] for r in c.execute(q)]
            if not ids:
                return {"traces": 0}
            if mode == "delete":
                for t in (s.events, s.messages, s.checkpoints, s.evaluations, s.annotations, s.attributions, s.spans):
                    c.execute(t.delete().where(t.c.trace_id.in_(ids)))
                c.execute(s.traces.delete().where(s.traces.c.trace_id.in_(ids)))
            elif mode == "payloads":
                c.execute(update(s.spans).where(s.spans.c.trace_id.in_(ids)).values(input=None, output=None))
                c.execute(update(s.messages).where(s.messages.c.trace_id.in_(ids)).values(payload=None))
                c.execute(update(s.checkpoints).where(s.checkpoints.c.trace_id.in_(ids)).values(state=None))
                c.execute(update(s.traces).where(s.traces.c.trace_id.in_(ids)).values(input=None, output=None))
            else:
                raise ValueError("mode must be payloads|delete")
        return {"traces": len(ids), "mode": mode}

    # ------------------------------------------------------------ side effects
    def get_side_effect(self, key: str) -> dict[str, Any] | None:
        with self.engine.connect() as c:
            r = c.execute(select(s.side_effects).where(s.side_effects.c.idempotency_key == key)).first()
            return _row(r) if r else None

    def put_side_effect(self, row: dict[str, Any]) -> bool:
        row = {**row, "created_at": row.get("created_at") or utc_now_iso()}
        try:
            with self.engine.begin() as c:
                c.execute(insert(s.side_effects).values(**row))
            return True
        except IntegrityError:
            return False

    def count_side_effects(self) -> int:
        with self.engine.connect() as c:
            return int(c.execute(select(func.count()).select_from(s.side_effects)).scalar_one())

    # --------------------------------------------------------------- benchmark
    def insert_benchmark_run(self, row: dict[str, Any]) -> None:
        row = {**row, "created_at": row.get("created_at") or utc_now_iso()}
        with self.engine.begin() as c:
            c.execute(insert(s.benchmark_runs).values(**row))

    def get_benchmark_run(self, run_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as c:
            r = c.execute(select(s.benchmark_runs).where(s.benchmark_runs.c.id == run_id)).first()
            return _row(r) if r else None

    def set_benchmark_tenant(self, run_id: str, tenant_id: str) -> None:
        with self.engine.begin() as c:
            c.execute(update(s.benchmark_runs).where(s.benchmark_runs.c.id == run_id).values(tenant_id=tenant_id))

    def list_benchmark_runs(self, tenant_id: str | None = None) -> list[dict[str, Any]]:
        cols = [c for c in s.benchmark_runs.c if c.name != "samples"]
        q = select(*cols).order_by(s.benchmark_runs.c.created_at.desc())
        if tenant_id is not None:
            q = q.where(s.benchmark_runs.c.tenant_id == tenant_id)
        with self.engine.connect() as c:
            return [_row(r) for r in c.execute(q)]

    # ------------------------------------------------------------------- stats
    def agent_stats(self, trace_id: str | None = None, experiment_id: str | None = None,
                    tenant_id: str | None = None) -> list[dict[str, Any]]:
        sp = s.spans
        q = select(
            sp.c.agent_id,
            sp.c.span_kind,
            func.count().label("span_count"),
            func.sum(case((sp.c.status == "error", 1), else_=0)).label("error_count"),
            func.avg(sp.c.duration_ms).label("avg_duration_ms"),
            func.max(sp.c.duration_ms).label("max_duration_ms"),
            func.sum(sp.c.input_tokens).label("input_tokens"),
            func.sum(sp.c.output_tokens).label("output_tokens"),
            func.sum(sp.c.cost).label("cost"),
            func.count(sp.c.cost).label("cost_known_spans"),
            func.count(sp.c.input_tokens).label("token_known_spans"),
        ).group_by(sp.c.agent_id, sp.c.span_kind)
        if trace_id:
            q = q.where(sp.c.trace_id == trace_id)
        if experiment_id:
            q = q.where(sp.c.trace_id.in_(select(s.traces.c.trace_id).where(s.traces.c.experiment_id == experiment_id)))
        if tenant_id is not None:
            q = q.where(sp.c.trace_id.in_(select(s.traces.c.trace_id).where(s.traces.c.tenant_id == tenant_id)))
        with self.engine.connect() as c:
            return [_row(r) for r in c.execute(q)]

    def trace_durations(self, limit: int = 1000, tenant_id: str | None = None) -> list[dict[str, Any]]:
        t = s.traces
        q = (
            select(t.c.trace_id, t.c.scenario_id, t.c.status, t.c.outcome, t.c.duration_ms, t.c.provider)
            .order_by(t.c.start_ns.desc())
            .limit(limit)
        )
        if tenant_id is not None:
            q = q.where(t.c.tenant_id == tenant_id)
        with self.engine.connect() as c:
            return [_row(r) for r in c.execute(q)]


class GroundTruthStore:
    """Separate store for fault-injection ground truth (never read by attribution code)."""

    def __init__(self, url: str):
        self.url = url
        self.engine = make_engine(url, aux=True)  # rarely used: small pool (D-047)
        with schema_lock(self.engine):
            s.gt_metadata.create_all(self.engine)

    def insert(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        rows = [{**r, "created_at": r.get("created_at") or utc_now_iso()} for r in rows]
        with self.engine.begin() as c:
            c.execute(insert(s.ground_truth), rows)

    def get(self, trace_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            q = select(s.ground_truth).where(s.ground_truth.c.trace_id == trace_id).order_by(s.ground_truth.c.id)
            return [_row(r) for r in c.execute(q)]


class BlindAnnotationStore:
    """Blind-annotation persistence (v1.2). Kept separate from Store's other facades; same database."""

    def __init__(self, store: Store):
        self.store = store
        self.engine = store.engine

    def create_items(self, batch_id: str, trace_ids: list[str], reference_path: str | None = None,
                     tenant_id: str = "default") -> list[str]:
        import secrets

        rows = [{"item_id": "ann-" + secrets.token_hex(8), "trace_id": t, "batch_id": batch_id,
                 "reference_path": reference_path, "created_at": utc_now_iso(), "tenant_id": tenant_id}
                for t in trace_ids]
        if rows:
            with self.engine.begin() as c:
                c.execute(insert(s.annotation_items), rows)
        return [r["item_id"] for r in rows]

    def get_item(self, item_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as c:
            r = c.execute(select(s.annotation_items).where(s.annotation_items.c.item_id == item_id)).first()
            return _row(r) if r else None

    def pending(self, annotator: str, batch_id: str | None = None, tenant_id: str | None = None) -> list[str]:
        done = select(s.blind_labels.c.item_id).where(s.blind_labels.c.annotator == annotator)
        q = select(s.annotation_items.c.item_id).where(s.annotation_items.c.item_id.not_in(done))
        if tenant_id is not None:
            q = q.where(s.annotation_items.c.tenant_id == tenant_id)
        if batch_id:
            q = q.where(s.annotation_items.c.batch_id == batch_id)
        with self.engine.connect() as c:
            return [r[0] for r in c.execute(q.order_by(s.annotation_items.c.item_id))]

    def put_label(self, row: dict[str, Any]) -> int:
        row = {**row, "created_at": utc_now_iso()}
        with self.engine.begin() as c:
            return int(c.execute(insert(s.blind_labels).values(**row)).inserted_primary_key[0])

    def labels(self, batch_id: str | None = None, tenant_id: str | None = None) -> list[dict[str, Any]]:
        q = select(s.blind_labels, s.annotation_items.c.batch_id).join(
            s.annotation_items, s.annotation_items.c.item_id == s.blind_labels.c.item_id)
        if tenant_id is not None:
            q = q.where(s.annotation_items.c.tenant_id == tenant_id)
        if batch_id:
            q = q.where(s.annotation_items.c.batch_id == batch_id)
        with self.engine.connect() as c:
            return [_row(r) for r in c.execute(q.order_by(s.blind_labels.c.id))]
