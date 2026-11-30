"""One transaction body, two drivers (ADR-003).

A *transaction generator* yields ``(mode, statement)`` requests and receives the results; it contains all the logic
and none of the I/O. ``run_sync`` executes it on a synchronous Engine (threads, CLI, tests); ``run_async`` on an
AsyncDB (event loop). Both run the whole generator inside ONE transaction. A statement error is thrown back into the
generator (``gen.throw``) so the logic can handle it, typically inside a savepoint.

Modes: ``first`` (dict | None), ``all`` (list[dict]), ``rows`` (raw rows), ``scalar``, ``rowcount``, ``none``,
``savepoint`` (statement ignored; returns a handle), ``sp_commit`` / ``sp_rollback`` (statement = the handle).
"""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

Tx = Generator[tuple[str, Any], Any, Any]


def consume(mode: str, res) -> Any:
    if mode == "first":
        r = res.first()
        return dict(r._mapping) if r is not None else None
    if mode == "all":
        return [dict(r._mapping) for r in res]
    if mode == "rows":
        return res.all()
    if mode == "scalar":
        return res.scalar_one()
    if mode == "rowcount":
        return res.rowcount
    return None


def run_sync(engine, gen: Tx, write: bool = True) -> Any:
    ctx = engine.begin() if write else engine.connect()
    with ctx as c:
        send: Any = None
        exc: BaseException | None = None
        while True:
            try:
                mode, stmt = gen.throw(exc) if exc is not None else gen.send(send)
            except StopIteration as stop:
                return stop.value
            exc = None
            try:
                if mode == "savepoint":
                    send = c.begin_nested()
                elif mode == "sp_commit":
                    stmt.commit()
                    send = None
                elif mode == "sp_rollback":
                    stmt.rollback()
                    send = None
                elif mode == "many":  # executemany: compiled once and cached (rc.2 D-073)
                    c.execute(stmt[0], stmt[1])
                    send = None
                else:
                    send = consume(mode, c.execute(stmt))
            except Exception as e:  # noqa: BLE001 - handed to the transaction logic
                exc = e


async def run_async(db, gen: Tx, write: bool = True) -> Any:
    ctx = db.begin() if write else db.connect()
    async with ctx as c:
        send: Any = None
        exc: BaseException | None = None
        while True:
            try:
                mode, stmt = gen.throw(exc) if exc is not None else gen.send(send)
            except StopIteration as stop:
                return stop.value
            exc = None
            try:
                if mode == "savepoint":
                    send = await c.begin_nested()
                elif mode == "sp_commit":
                    await stmt.commit()
                    send = None
                elif mode == "sp_rollback":
                    await stmt.rollback()
                    send = None
                elif mode == "many":  # executemany: compiled once and cached (rc.2 D-073)
                    await c.execute(stmt[0], stmt[1])
                    send = None
                else:
                    send = consume(mode, await c.execute(stmt))
            except Exception as e:  # noqa: BLE001 - handed to the transaction logic
                exc = e
