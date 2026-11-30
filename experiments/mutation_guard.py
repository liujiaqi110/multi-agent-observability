"""Safety for mutation checks (rc.2, D-063 / D-071): an interrupted mutation run (stopped while a mutated test hung)
kept running in the background, raced with a second run on the same source file and left src/.../gateway/core.py
EMPTY (D-063). On Windows the scripts also crashed on cp936-decoded test output, rewrote restored files with CRLF and
overwrote committed evidence (D-071).

* exclusive lock: two mutation runs can never touch the source tree concurrently
* byte-exact I/O: files are read and written as bytes (no newline translation), so LF / CRLF are preserved exactly
* atomic writes: temp file + os.replace -- a kill never leaves a truncated file
* verification: after restoring, the file's bytes must equal the original's, otherwise the run aborts loudly
* subprocess output is decoded as UTF-8 (errors replaced), independent of the console code page
* evidence: results go to a NEW file (default: the system temp directory); an existing file is never overwritten
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

LOCK = Path(__file__).resolve().parent / ".mutation.lock"


@contextmanager
def exclusive_run(lock: Path = LOCK):
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise SystemExit(f"another mutation run holds {lock} (delete it only if no such run is alive)") from exc
    try:
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        yield
    finally:
        lock.unlink(missing_ok=True)


def read_exact(p: Path) -> str:
    """Read without newline translation (Path.read_text turns CRLF into LF)."""
    return p.read_bytes().decode("utf-8")


def atomic_write(p: Path, text: str) -> None:
    tmp = p.with_name(p.name + ".mutation-tmp")
    tmp.write_bytes(text.encode("utf-8"))  # bytes: no newline translation on any platform
    os.replace(tmp, p)


def sha(text: str | bytes) -> str:
    return hashlib.sha256(text.encode("utf-8") if isinstance(text, str) else text).hexdigest()


def restore_and_verify(p: Path, orig: str) -> None:
    atomic_write(p, orig)
    if sha(p.read_bytes()) != sha(orig):
        raise SystemExit(f"RESTORE FAILED for {p}: content differs from the original -- stop and inspect")


def run_tests(args: list[str], *, cwd: Path, env: dict, timeout: float) -> tuple[int | None, str]:
    """Run a test command; returns (returncode or None on timeout, decoded stdout). stderr is not mixed in, so the
    last stdout line stays pytest's summary line."""
    try:
        r = subprocess.run(args, cwd=cwd, env={**env, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
                           capture_output=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, f"error: test timed out after {timeout:.0f} s (hang)"
    return r.returncode, r.stdout or ""


def new_output_path(out: str | None, stem: str) -> Path:
    """A fresh evidence path: the given one (must not exist) or a unique file in the system temp directory."""
    if out:
        p = Path(out)
        if p.exists():
            raise SystemExit(f"refusing to overwrite existing evidence {p} (D-064/D-071); pick a new path")
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    d = Path(tempfile.gettempdir()) / "mao-mutation"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{stem}-{time.strftime('%Y%m%dT%H%M%S')}-{os.getpid()}.json"


def write_new(p: Path, text: str) -> None:
    with open(p, "x", encoding="utf-8", newline="\n") as f:  # "x": fail if it appeared meanwhile
        f.write(text)
