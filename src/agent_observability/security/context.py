"""Per-request / per-work-item tenant context.

``CURRENT_TENANT`` is a contextvar set by the API after authentication and by workers per claimed item. On
PostgreSQL every transaction begins with ``set_config('mao.tenant_id', <tenant>, true)`` (transaction-local), which
the row-level-security policies of migration 5 read. '*' means platform/internal context (bypass); it is the default
for background code that is not acting for one tenant (reaper, migrations, telemetry flush of internal runs).
Application-level checks remain the primary control; RLS is defence in depth.
"""

from __future__ import annotations

import contextvars
from contextlib import contextmanager

from sqlalchemy import Engine, event

CURRENT_TENANT: contextvars.ContextVar[str] = contextvars.ContextVar("mao_tenant", default="*")
_INSTALLED: set[int] = set()


def install_rls_context(engine: Engine) -> None:
    if engine.dialect.name != "postgresql" or id(engine) in _INSTALLED:
        return
    _INSTALLED.add(id(engine))

    @event.listens_for(engine, "begin")
    def _set_tenant(conn) -> None:  # pragma: no cover - exercised by the PostgreSQL tests
        conn.exec_driver_sql("SELECT set_config('mao.tenant_id', %(t)s, true)", {"t": CURRENT_TENANT.get()})


@contextmanager
def tenant_scope(tenant_id: str):
    tok = CURRENT_TENANT.set(tenant_id)
    try:
        yield
    finally:
        CURRENT_TENANT.reset(tok)
