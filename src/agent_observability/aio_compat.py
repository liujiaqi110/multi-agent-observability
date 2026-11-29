"""Event-loop compatibility (D-060, ADR-003).

psycopg 3 in async mode cannot run on Windows' default ``ProactorEventLoop``. Every entry point that runs the async
database driver (``mao serve``, ``mao worker``, the test suite) installs the selector event loop policy on Windows.
Linux / macOS are unaffected (no-op).
"""

from __future__ import annotations

import asyncio
import sys


def install_event_loop_policy() -> None:
    if sys.platform == "win32" and not isinstance(asyncio.get_event_loop_policy(),
                                                 asyncio.WindowsSelectorEventLoopPolicy):
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def is_loop_incompatibility(exc: BaseException) -> bool:
    """A configuration error, not a transient database fault: retrying cannot help."""
    return "ProactorEventLoop" in str(exc)
