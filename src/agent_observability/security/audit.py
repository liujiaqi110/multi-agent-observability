"""Append-only audit log (application level). There is no update/delete API; on PostgreSQL the application role
only has INSERT/SELECT on ``audit_log`` (deploy/init-db.sql) and RLS restricts SELECT to the caller's tenant. This
is not tamper-proof storage: a database owner can still alter rows (documented limitation)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import and_, insert, select

from ..storage import schema as s
from ..storage.store import Store
from ..utils import redact, utc_now_iso


class AuditLog:
    def __init__(self, store: Store):
        self.engine = store.engine

    @staticmethod
    def _stmt(*, action: str, result: str, actor_id: str | None, actor_kind: str | None, tenant_id: str | None,
              request_id: str | None = None, object_type: str | None = None, object_id: str | None = None,
              status_code: int | None = None, detail: dict[str, Any] | None = None):
        return insert(s.audit_log).values(at=utc_now_iso(), request_id=request_id, actor_id=actor_id,
                                          actor_kind=actor_kind, tenant_id=tenant_id, action=action[:64],
                                          object_type=object_type, object_id=(object_id or "")[:128] or None,
                                          result=result, status_code=status_code, detail=redact(detail or {}))

    def write(self, **kw: Any) -> None:
        with self.engine.begin() as c:
            c.execute(self._stmt(**kw))

    async def awrite(self, db, **kw: Any) -> None:
        """ADR-003: the per-request audit write on the asynchronous driver (never blocks the event loop)."""
        async with db.begin() as c:
            await c.execute(self._stmt(**kw))

    def query(self, tenant_id: str | None, *, action: str | None = None, limit: int = 100,
              before_id: int | None = None) -> list[dict[str, Any]]:
        q = select(s.audit_log)
        conds = []
        if tenant_id is not None:
            conds.append(s.audit_log.c.tenant_id == tenant_id)
        if action:
            conds.append(s.audit_log.c.action == action)
        if before_id:
            conds.append(s.audit_log.c.id < before_id)
        if conds:
            q = q.where(and_(*conds))
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q.order_by(s.audit_log.c.id.desc()).limit(min(limit, 500)))]
