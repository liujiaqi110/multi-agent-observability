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

from sqlalchemy import Connection, Engine, insert, select, text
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


MIGRATIONS: list[tuple[int, str, Callable[[Connection], None]]] = [
    (1, "baseline_v1_1", m1_baseline),
    (2, "blind_annotation_v1_2", m2_blind_annotation),
    (3, "work_queue_v1_3", m3_work_queue),
]
HEAD = MIGRATIONS[-1][0]


def checksum(fn: Callable) -> str:
    return hashlib.sha256(inspect.getsource(fn).encode()).hexdigest()


def applied(engine: Engine) -> dict[int, dict]:
    s.metadata.create_all(engine, tables=[s.schema_migrations])
    with engine.connect() as c:
        return {r.version: dict(r._mapping) for r in c.execute(select(s.schema_migrations))}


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
