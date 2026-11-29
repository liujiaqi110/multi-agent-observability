"""Asynchronous database access (ADR-003).

``AsyncDB`` wraps a SQLAlchemy ``AsyncEngine``: psycopg 3 in async mode on PostgreSQL (``postgresql+psycopg``),
aiosqlite on SQLite (development / tests). The connection pool is an ``AsyncAdaptedQueuePool`` sized with the same
per-process budget as the synchronous engines (D-047). Row-level security: every transaction starts with
``set_config('mao.tenant_id', <CURRENT_TENANT>, true)`` -- the listener runs inside SQLAlchemy's greenlet, i.e. it is
awaited like any other statement and never blocks the event loop; the tenant comes from the coroutine's contextvar.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from ..security.context import install_rls_context
from .store import pool_settings


def async_url(url: str) -> str:
    if url.startswith("sqlite+aiosqlite"):
        return url
    if url.startswith("sqlite"):
        return "sqlite+aiosqlite" + url[len("sqlite"):]
    if url.startswith(("postgresql+psycopg://", "postgresql+psycopg_async://")):
        return url  # psycopg 3 serves both sync and async engines
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    raise ValueError(f"unsupported database url for async access: {url.split('://')[0]}")


class AsyncDB:
    def __init__(self, url: str, *, aux: bool = False, echo: bool = False):
        self.url = async_url(url)
        kwargs: dict[str, Any] = {"echo": echo}
        if self.url.startswith("postgresql"):
            kwargs.update(pool_settings(aux), pool_pre_ping=True)
        else:
            # SQLite (development / tests only) has one writer at a time; with several pooled connections concurrent
            # coroutines starve each other in SQLite's busy-wait. One connection = fair FIFO at the asyncio level.
            kwargs.update(connect_args={"timeout": 30}, pool_size=1, max_overflow=0, pool_timeout=120)
        self.engine: AsyncEngine = create_async_engine(self.url, **kwargs)
        if self.url.startswith("sqlite"):

            @event.listens_for(self.engine.sync_engine, "connect")
            def _pragma(dbapi_conn, _rec):  # pragma: no cover - trivial
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA foreign_keys=ON")
                cur.execute("PRAGMA busy_timeout=30000")
                cur.close()
        install_rls_context(self.engine.sync_engine)

    @property
    def dialect(self) -> str:
        return self.engine.dialect.name

    @asynccontextmanager
    async def begin(self):
        async with self.engine.begin() as conn:
            yield conn

    @asynccontextmanager
    async def connect(self):
        async with self.engine.connect() as conn:
            yield conn

    async def dispose(self) -> None:
        await self.engine.dispose()


__all__ = ["AsyncConnection", "AsyncDB", "async_url"]
