"""Safety for mutation checks (rc.2, D-063): an interrupted mutation run (stopped while a mutated test hung) kept
running in the background, raced with a second run on the same source file and left src/.../gateway/core.py EMPTY.

* exclusive lock: two mutation runs can never touch the source tree concurrently
* atomic writes: temp file + os.replace -- a kill never leaves a truncated file
* verification: after restoring, the file's SHA-256 must equal the original's, otherwise the run aborts loudly
"""

from __future__ import annotations

import hashlib
import os
from contextlib import contextmanager
from pathlib import Path

LOCK = Path(__file__).resolve().parent / ".mutation.lock"


@contextmanager
def exclusive_run():
    try:
        fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise SystemExit(f"another mutation run holds {LOCK} (delete it only if no such run is alive)") from exc
    try:
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        yield
    finally:
        LOCK.unlink(missing_ok=True)


def atomic_write(p: Path, text: str) -> None:
    tmp = p.with_name(p.name + ".mutation-tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, p)


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def restore_and_verify(p: Path, orig: str) -> None:
    atomic_write(p, orig)
    got = p.read_text(encoding="utf-8")
    if sha(got) != sha(orig):
        raise SystemExit(f"RESTORE FAILED for {p}: content differs from the original -- stop and inspect")
