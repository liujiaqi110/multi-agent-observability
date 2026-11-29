"""Async read-your-write runtime records that cannot go through the batched TraceWriter (ADR-003).

Side effects need an immediate, atomic "insert unless the idempotency key exists" with the existing row returned
-- the same contract as ``Store.put_side_effect`` / ``get_side_effect``, without blocking the event loop.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite

from ..utils import utc_now_iso
from . import schema as s
from .aio import AsyncDB
from .store import _row


async def get_side_effect(db: AsyncDB, key: str) -> dict[str, Any] | None:
    async with db.connect() as c:
        r = (await c.execute(select(s.side_effects).where(s.side_effects.c.idempotency_key == key))).first()
        return _row(r) if r else None


async def put_side_effect(db: AsyncDB, row: dict[str, Any]) -> bool:
    """True if this call created the record; False if the key already existed (nothing written)."""
    ins = postgresql.insert if db.dialect == "postgresql" else sqlite.insert
    row = {**row, "created_at": row.get("created_at") or utc_now_iso()}
    async with db.begin() as c:
        r = await c.execute(ins(s.side_effects).values(**row).on_conflict_do_nothing()
                            .returning(s.side_effects.c.idempotency_key))
        return r.first() is not None
