"""Shared helpers for the rc.2 P1 asynchronous-concurrency verification (docs/rc2/ASYNC_CONCURRENCY_REPORT.md).

Every experiment runs against the isolated PostgreSQL test instance (container ``mao-pg-test``) given by
``MAO_TEST_PG_URL`` (owner role; the password is injected through the environment, never written to a file).
Raw results go to ``experiments/rc2/async/p1/raw/<name>.json`` (new path; no historical evidence is touched, D-064).
"""

from __future__ import annotations

import json
import os
import platform
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[4]
RAW = Path(os.environ.get("MAO_P1_RAW_DIR") or (Path(__file__).resolve().parent / "raw"))
URL = os.environ.get("MAO_TEST_PG_URL", "")
PY = sys.executable
TERMINAL = ("succeeded", "failed", "cancelled", "timed_out", "dead_letter")

sys.path.insert(0, str(ROOT / "src"))


def require_pg() -> None:
    if not URL.startswith("postgresql"):
        raise SystemExit("MAO_TEST_PG_URL must point at the isolated PostgreSQL test instance")


def git_head() -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()


def env_meta() -> dict[str, Any]:
    return {"git_head": git_head(), "python": sys.version.split()[0], "platform": platform.platform(),
            "cpu_count": os.cpu_count(), "db": URL.split("@")[-1], "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")}


def reset_db() -> None:
    """Empty the isolated test database and migrate it to head (same as tests/integration/test_v13_pg.py)."""
    eng = create_engine(URL)
    with eng.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    eng.dispose()
    from agent_observability.storage.store import Store

    st = Store(URL)
    st.engine.dispose()


def engine():
    return create_engine(URL, pool_size=2, max_overflow=0)


def q(sql: str, **params: Any) -> list[tuple]:
    eng = engine()
    try:
        with eng.connect() as c:
            return [tuple(r) for r in c.execute(text(sql), params)]
    finally:
        eng.dispose()


def x(sql: str, **params: Any) -> int:
    """Execute a write statement in its own committed transaction; returns the row count."""
    eng = engine()
    try:
        with eng.begin() as c:
            return c.execute(text(sql), params).rowcount
    finally:
        eng.dispose()


def worker_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    return {**os.environ, "MAO_DB_URL": URL, "MAO_GROUND_TRUTH_DB_URL": URL, "MAO_ENABLE_DIAGNOSTIC_HANDLERS": "1",
            "PYTHONPATH": str(ROOT / "src"), "PYTHONUNBUFFERED": "1", **(extra or {})}


def spawn_worker(wid: str, *, kinds: str, concurrency: int, seconds: float, lease: float = 5.0,
                 heartbeat: float = 1.0, poll: float = 0.05, grace: float = 10.0, processes: int = 1,
                 extra_env: dict[str, str] | None = None, log_dir: Path | None = None) -> subprocess.Popen:
    args = [PY, "-m", "agent_observability", "worker", "--concurrency", str(concurrency), "--kinds", kinds,
            "--lease", str(lease), "--heartbeat", str(heartbeat), "--poll", str(poll), "--grace", str(grace),
            "--max-seconds", str(seconds), "--worker-id", wid, "--processes", str(processes)]
    # always files: an undrained pipe blocks the worker as soon as its log output fills the pipe buffer
    log_dir = log_dir or (RAW / "logs")
    log_dir.mkdir(parents=True, exist_ok=True)
    out = open(log_dir / f"{wid}.out", "w", encoding="utf-8")
    err = open(log_dir / f"{wid}.err", "w", encoding="utf-8")
    p = subprocess.Popen(args, env=worker_env(extra_env), stdout=out, stderr=err, text=True, cwd=ROOT,
                         creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    p.log_out, p.log_err = log_dir / f"{wid}.out", log_dir / f"{wid}.err"  # type: ignore[attr-defined]
    out.close()
    err.close()
    return p


def graceful_stop(p: subprocess.Popen) -> None:
    if p.poll() is not None:
        return
    if os.name == "nt":
        p.send_signal(signal.CTRL_BREAK_EVENT)
    else:
        p.terminate()


def hard_kill(p: subprocess.Popen) -> None:
    """SIGKILL equivalent (TerminateProcess on Windows): no drain, no lease release, no writer flush."""
    p.kill()


def worker_stats(p: subprocess.Popen, timeout: float = 120.0) -> dict[str, Any] | None:
    """The worker prints one JSON object {"worker", "stats"} on exit (cli.cmd_worker)."""
    try:
        p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
    out = Path(p.log_out).read_text(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    err = Path(p.log_err).read_text(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    text_ = out or ""
    starts = [i for i in range(len(text_)) if text_.startswith("{", i) and (i == 0 or text_[i - 1] == "\n")]
    for i in reversed(starts):  # the stats object is printed indented over several lines
        try:
            return json.loads(text_[i:])
        except json.JSONDecodeError:
            continue
    return {"unparsed_stdout_tail": text_[-500:], "stderr_tail": (err or "")[-1500:]}


def status_counts(ids: list[str] | None = None, kind: str | None = None) -> dict[str, int]:
    where, params = [], {}
    if ids is not None:
        where.append("id = ANY(:ids)")
        params["ids"] = ids
    if kind:
        where.append("kind = :kind")
        params["kind"] = kind
    sql = "SELECT status, count(*) FROM work_items" + (" WHERE " + " AND ".join(where) if where else "") + \
          " GROUP BY status"
    return {r[0]: int(r[1]) for r in q(sql, **params)}


def wait_terminal(ids: list[str] | None = None, *, kind: str | None = None, timeout: float = 600.0,
                  sample_s: float = 0.5, samples: list | None = None) -> dict[str, int]:
    t0 = time.time()
    while True:
        c = status_counts(ids, kind)
        if samples is not None:
            samples.append({"t": round(time.time() - t0, 2), **c})
        if not set(c) & {"queued", "running", "retry_wait"} or time.time() - t0 > timeout:
            return c
        time.sleep(sample_s)


def overlap_profile(intervals: list[tuple[int, int]]) -> dict[str, Any]:
    """Maximum and time-weighted mean number of simultaneously open intervals (ns timestamps)."""
    ev = sorted([(s, 1) for s, _ in intervals] + [(e, -1) for _, e in intervals], key=lambda x: (x[0], x[1]))
    cur = peak = 0
    area = 0.0
    last = ev[0][0] if ev else 0
    for t, d in ev:
        area += cur * (t - last)
        last = t
        cur += d
        peak = max(peak, cur)
    span = (max(e for _, e in intervals) - min(s for s, _ in intervals)) if intervals else 0
    busy = sum(e - s for s, e in intervals)
    return {"n": len(intervals), "max_overlap": peak, "mean_overlap": round(area / span, 2) if span else 0.0,
            "wall_s": round(span / 1e9, 3), "sum_of_durations_s": round(busy / 1e9, 3),
            "speedup_vs_serial": round(busy / span, 2) if span else 0.0}


def write(name: str, data: dict[str, Any]) -> Path:
    RAW.mkdir(parents=True, exist_ok=True)
    p = RAW / f"{name}.json"
    p.write_text(json.dumps(data, indent=1, default=str, ensure_ascii=False), encoding="utf-8")
    return p


def enqueue_many(kind: str, payloads: list[dict[str, Any]], tenant: str = "default", **kw: Any) -> list[str]:
    from agent_observability.queue.store import QueueStore
    from agent_observability.storage.store import Store

    st = Store(URL)
    qs = QueueStore(st, max_depth_per_tenant=kw.pop("max_depth", 100_000))
    ids = [qs.enqueue(kind, p, tenant_key=tenant, actor="p1", **kw)["id"] for p in payloads]
    st.engine.dispose()
    return ids
