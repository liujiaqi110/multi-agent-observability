"""Event-loop blocking detection (rc.2, ADR-003).

Two independent instruments:

* ``SyncDbOnLoopDetector`` -- hooks the *synchronous* SQLAlchemy engines; every statement executed in a thread that is
  currently running an asyncio event loop is a blocking call on the loop. It records the statement and the
  call site (first frame inside ``agent_observability`` that is not storage code). In strict mode it raises, which
  tests use to prove that a code path performs no blocking database I/O at all.
* ``LoopLagMonitor`` -- a coroutine that sleeps for ``interval`` and measures how late it wakes up. Any blocking work
  (database, CPU, file I/O) on the loop shows up as lag; exported as ``mao_event_loop_lag_seconds``.

Neither changes behaviour unless strict mode is enabled.
"""

from __future__ import annotations

import asyncio
import threading
import time
import traceback
from collections import Counter
from dataclasses import dataclass, field

from sqlalchemy import event


class BlockingCallOnLoop(RuntimeError):
    pass


def _loop_running_in_this_thread() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def _call_site() -> str:
    for fr in reversed(traceback.extract_stack()[:-3]):
        f = fr.filename.replace("\\", "/")
        if "agent_observability/" in f and "/storage/" not in f and "/observability/loopguard" not in f \
                and "/security/context" not in f:
            return f"{f.split('agent_observability/')[-1]}:{fr.lineno} {fr.name}"
    return "?"


@dataclass
class SyncDbOnLoopDetector:
    strict: bool = False
    hits: Counter = field(default_factory=Counter)
    statements: Counter = field(default_factory=Counter)
    _engines: list = field(default_factory=list)

    def install(self, *engines) -> SyncDbOnLoopDetector:
        for eng in engines:
            if eng is None or eng in self._engines:
                continue
            event.listen(eng, "before_cursor_execute", self._on_execute)
            self._engines.append(eng)
        return self

    def uninstall(self) -> None:
        for eng in self._engines:
            event.remove(eng, "before_cursor_execute", self._on_execute)
        self._engines.clear()

    def _on_execute(self, conn, cursor, statement, parameters, context, executemany) -> None:
        if not _loop_running_in_this_thread():
            return
        site = _call_site()
        self.hits[site] += 1
        self.statements[" ".join(statement.split()[:4])] += 1
        if self.strict:
            raise BlockingCallOnLoop(f"synchronous database call on the event loop at {site}: {statement[:120]}")

    @property
    def total(self) -> int:
        return sum(self.hits.values())


class LoopLagMonitor:
    """Measures event-loop responsiveness: max / recent lag in seconds."""

    def __init__(self, interval: float = 0.05, gauge=None, histogram=None):
        self.interval, self.gauge, self.histogram = interval, gauge, histogram
        self.max_lag = 0.0
        self.samples = 0
        self.over_100ms = 0
        self._task: asyncio.Task | None = None

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            t0 = loop.time()
            await asyncio.sleep(self.interval)
            lag = max(0.0, loop.time() - t0 - self.interval)
            self.samples += 1
            self.max_lag = max(self.max_lag, lag)
            self.over_100ms += lag > 0.1
            if self.gauge is not None:
                self.gauge.set(lag)
            if self.histogram is not None:
                self.histogram.observe(lag)

    def start(self) -> LoopLagMonitor:
        self._task = asyncio.get_running_loop().create_task(self._run())
        return self

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass


def thread_name() -> str:  # small helper for reports
    return threading.current_thread().name


def now() -> float:
    return time.perf_counter()
