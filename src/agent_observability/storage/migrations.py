"""Versioned migration ledger (v1.3).

Each migration is (version, name, function(conn)). ``migrate`` applies pending migrations in order, each in its own
transaction together with its ledger row (PostgreSQL DDL is transactional, so a failing migration leaves no partial
schema and no ledger row). Migrations are additive (expand); destructive "contract" steps need a later release.

Development databases are still created with ``metadata.create_all`` by ``Store`` (auto_migrate=True); production
instances run ``mao db migrate`` explicitly and readiness fails while the database is behind ``HEAD``.
Rollback: restore the pre-migration backup (see docs/v1.3/migrations_and_rollback.md); down-migrations are not
provided for additive steps because older code ignores the added tables/columns.
"""

from __future__ import annotations

import hashlib
import inspect
from collections.abc import Callable

from sqlalchemy import Connection, Engine, func, insert, select, text
from sqlalchemy import inspect as sa_inspect

from ..utils import utc_now_iso
from . import schema as s


def _add_column(conn: Connection, table: str, column: str, ddl: str) -> None:
    have = {c["name"] for c in sa_inspect(conn).get_columns(table)}
    if column not in have:
        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))


def m1_baseline(conn: Connection) -> None:
    """v1.0/v1.1 schema (traces, spans, events, messages, checkpoints, evaluations, annotations, attributions,
    replays, jobs, side_effects, benchmark_runs) + additive v1.1 columns."""
    legacy = [s.traces, s.spans, s.events, s.messages, s.checkpoints, s.evaluations, s.annotations, s.attributions,
              s.replays, s.jobs, s.side_effects, s.benchmark_runs]
    s.metadata.create_all(conn, tables=legacy)
    _add_column(conn, "traces", "workflow", "VARCHAR(32)")


def m2_blind_annotation(conn: Connection) -> None:
    s.metadata.create_all(conn, tables=[s.annotation_items, s.blind_labels])


def m3_work_queue(conn: Connection) -> None:
    s.metadata.create_all(conn, tables=[s.work_items, s.work_item_events])
    _add_column(conn, "checkpoints", "schema_version", "INTEGER")


def m4_identity_tenancy(conn: Connection) -> None:
    s.metadata.create_all(conn, tables=[s.tenants, s.projects, s.principals, s.role_bindings, s.api_tokens,
                                        s.audit_log])
    for table in ("traces", "benchmark_runs", "annotation_items"):
        _add_column(conn, table, "tenant_id", "VARCHAR(64) NOT NULL DEFAULT 'default'")
    _add_column(conn, "traces", "project_id", "VARCHAR(64)")
    have = {r for (r,) in conn.execute(text("SELECT id FROM tenants"))}
    if "default" not in have:  # pre-v1.4 data belongs to the "default" tenant
        conn.execute(text("INSERT INTO tenants (id, name, status, created_at) VALUES ('default', 'default', 'active', :t)"),
                     {"t": utc_now_iso()})


def m5_postgres_rls(conn: Connection) -> None:
    """Defence in depth (PostgreSQL only): row-level security keyed by the transaction-local setting
    ``mao.tenant_id`` (set per request/work item, see security/context.py). '*' = platform/internal context.
    The audit log gets INSERT and SELECT policies only, so the application role cannot UPDATE/DELETE audit rows
    through normal statements (the table owner can still ALTER the table: this is not tamper-proof storage)."""
    if conn.dialect.name != "postgresql":
        return
    cond = "(current_setting('mao.tenant_id', true) = '*' OR tenant_id = current_setting('mao.tenant_id', true))"
    for table, col in (("traces", "tenant_id"), ("benchmark_runs", "tenant_id"), ("annotation_items", "tenant_id"),
                       ("work_items", "tenant_key")):
        c = cond.replace("tenant_id =", f"{col} =")
        conn.execute(text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
        conn.execute(text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
        conn.execute(text(f"DROP POLICY IF EXISTS mao_tenant ON {table}"))
        conn.execute(text(f"CREATE POLICY mao_tenant ON {table} USING {c} WITH CHECK {c}"))
    child = ("(current_setting('mao.tenant_id', true) = '*' OR "
             "EXISTS (SELECT 1 FROM traces t WHERE t.trace_id = {tbl}.trace_id))")
    for table in ("spans", "events", "messages", "checkpoints", "evaluations", "annotations", "attributions"):
        c = child.format(tbl=table)
        conn.execute(text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
        conn.execute(text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
        conn.execute(text(f"DROP POLICY IF EXISTS mao_tenant ON {table}"))
        conn.execute(text(f"CREATE POLICY mao_tenant ON {table} USING {c} WITH CHECK {c}"))
    conn.execute(text("ALTER TABLE audit_log ENABLE ROW LEVEL SECURITY"))
    conn.execute(text("ALTER TABLE audit_log FORCE ROW LEVEL SECURITY"))
    for name in ("mao_audit_insert", "mao_audit_select"):
        conn.execute(text(f"DROP POLICY IF EXISTS {name} ON audit_log"))
    conn.execute(text("CREATE POLICY mao_audit_insert ON audit_log FOR INSERT WITH CHECK (true)"))
    conn.execute(text(f"CREATE POLICY mao_audit_select ON audit_log FOR SELECT USING {cond}"))
    has_app_role = conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = 'mao_app'")).first() is not None
    if has_app_role:  # the application role may append and read audit rows, never change them
        conn.execute(text("GRANT SELECT, INSERT ON audit_log TO mao_app"))
        conn.execute(text("REVOKE UPDATE, DELETE, TRUNCATE ON audit_log FROM mao_app"))


def m6_model_gateway(conn: Connection) -> None:
    s.metadata.create_all(conn, tables=[s.model_budgets, s.model_reservations])


MIGRATIONS: list[tuple[int, str, Callable[[Connection], None]]] = [
    (1, "baseline_v1_1", m1_baseline),
    (2, "blind_annotation_v1_2", m2_blind_annotation),
    (3, "work_queue_v1_3", m3_work_queue),
    (4, "identity_tenancy_v1_4", m4_identity_tenancy),
    (5, "postgres_rls_v1_4", m5_postgres_rls),
    (6, "model_gateway_v1_5", m6_model_gateway),
]
HEAD = MIGRATIONS[-1][0]


def checksum(fn: Callable) -> str:
    return hashlib.sha256(inspect.getsource(fn).encode()).hexdigest()


def applied(engine: Engine) -> dict[int, dict]:
    s.metadata.create_all(engine, tables=[s.schema_migrations])
    with engine.connect() as c:
        return {r.version: dict(r._mapping) for r in c.execute(select(s.schema_migrations))}


def ledger_head(engine: Engine) -> int | None:
    """Fast readiness check: one query, no DDL/reflection (D-044: status() did create_all + reflection, ~50 ms)."""
    try:
        with engine.connect() as c:
            return int(c.execute(select(func.coalesce(func.max(s.schema_migrations.c.version), 0))).scalar_one())
    except Exception:
        return None


def status(engine: Engine) -> dict:
    done = applied(engine)
    current = max(done) if done else 0
    drift = [v for v, n, fn in MIGRATIONS if v in done and done[v]["checksum"] != checksum(fn)]
    return {"current": current, "head": HEAD, "pending": [v for v, _, _ in MIGRATIONS if v not in done],
            "at_head": current >= HEAD and not [v for v, _, _ in MIGRATIONS if v not in done],
            "checksum_drift": drift}


def migrate(engine: Engine, migrations: list | None = None, locked: bool = False) -> list[int]:
    """Apply pending migrations. Concurrent callers are serialised by a PostgreSQL advisory lock (D-027)."""
    if not locked:
        from .store import schema_lock

        with schema_lock(engine):
            return migrate(engine, migrations, locked=True)
    done = applied(engine)
    ran = []
    for v, name, fn in migrations or MIGRATIONS:
        if v in done:
            continue
        with engine.begin() as conn:  # one transaction per migration incl. its ledger row
            fn(conn)
            conn.execute(insert(s.schema_migrations).values(version=v, name=name, checksum=checksum(fn),
                                                            applied_at=utc_now_iso()))
        ran.append(v)
    return ran
