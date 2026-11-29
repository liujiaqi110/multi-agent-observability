"""rc.2 P1 item 10: API overload, backpressure and recovery (single API process, isolated PostgreSQL).

The API runs as a subprocess (``mao serve``, development auth, no in-process worker) with MAO_API_MAX_INFLIGHT=32.
Phases: baseline (light load) -> overload (400 concurrent clients, mixed list/enqueue/get + client-side cancellations)
-> recovery (light load again). Probes (/api/health, /api/ready, /metrics) are polled throughout; the API's RSS is
sampled (tasklist) to show memory stays bounded. Queue depth backpressure (QueueFull -> 429) is checked separately
with a small per-tenant depth on the same database.

    python p1_api.py
"""

from __future__ import annotations

import asyncio
import json
import random
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402

PORT = 18921
BASE = f"http://127.0.0.1:{PORT}"
REQUEST = "Plan a 3-day trip from Shanghai to Kyoto for 2 travelers with a total budget of 3000 USD."


def server_pid(pid: int) -> int:
    """The venv python.exe on Windows is a launcher: the API runs in its child process."""
    r = subprocess.run(["powershell", "-NoProfile", "-Command",
                        f"(Get-CimInstance Win32_Process -Filter 'ParentProcessId={pid}').ProcessId"],
                       capture_output=True, text=True)
    kids = [int(x) for x in r.stdout.split() if x.strip().isdigit()]
    return kids[0] if kids else pid


def rss_mb(pid: int) -> float | None:
    r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True)
    try:
        return round(int(r.stdout.strip().split('","')[4].strip('"').replace(",", "").replace(" K", "")
                         .replace("\xa0K", "").split()[0]) / 1024, 1)
    except Exception:  # noqa: BLE001
        return None


def pct(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(p * len(xs)))], 1)


async def client(c: httpx.AsyncClient, stop: asyncio.Event, log: list, work_ids: list, cancel_frac: float):
    rng = random.Random(id(log) ^ len(log))
    while not stop.is_set():
        r = rng.random()
        t0 = time.perf_counter()
        kind = "list" if r < 0.6 else ("enqueue" if r < 0.8 or not work_ids else "get")
        try:
            coro = (c.get("/api/traces?limit=20") if kind == "list" else
                    c.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": REQUEST,
                                                                                "provider": "mock"}})
                    if kind == "enqueue" else c.get(f"/api/v2/work/{rng.choice(work_ids)}"))
            if rng.random() < cancel_frac:  # client gives up early: the server must release the request
                resp = await asyncio.wait_for(coro, timeout=0.05)
            else:
                resp = await coro
            code = resp.status_code
            if kind == "enqueue" and code in (200, 201, 202):
                try:
                    work_ids.append(resp.json()["id"])
                except Exception:  # noqa: BLE001
                    pass
            ra = resp.headers.get("retry-after")
            log.append((kind, code, (time.perf_counter() - t0) * 1000, ra))
        except TimeoutError:
            log.append((kind, "client_cancel", (time.perf_counter() - t0) * 1000, None))
        except httpx.HTTPError as exc:
            log.append((kind, f"err:{type(exc).__name__}", (time.perf_counter() - t0) * 1000, None))
            await asyncio.sleep(0.05)


async def probes(stop: asyncio.Event, log: list):
    async with httpx.AsyncClient(base_url=BASE, timeout=5) as c:
        while not stop.is_set():
            for path in ("/api/health", "/api/ready", "/metrics"):
                t0 = time.perf_counter()
                try:
                    r = await c.get(path)
                    log.append((path, r.status_code, (time.perf_counter() - t0) * 1000))
                except httpx.HTTPError as exc:
                    log.append((path, f"err:{type(exc).__name__}", (time.perf_counter() - t0) * 1000))
            await asyncio.sleep(0.2)


async def phase(name: str, clients: int, seconds: float, work_ids: list, pid: int, cancel_frac: float = 0.0):
    stop = asyncio.Event()
    log: list = []
    plog: list = []
    mem: list = []
    limits = httpx.Limits(max_connections=clients + 10, max_keepalive_connections=clients + 10)
    async with httpx.AsyncClient(base_url=BASE, timeout=30, limits=limits) as c:
        tasks = [asyncio.create_task(client(c, stop, log, work_ids, cancel_frac)) for _ in range(clients)]
        pt = asyncio.create_task(probes(stop, plog))
        t0 = time.time()
        while time.time() - t0 < seconds:
            mem.append(rss_mb(pid))
            await asyncio.sleep(1.0)
        stop.set()
        await asyncio.gather(*tasks, pt, return_exceptions=True)
    codes = Counter(f"{k}:{c}" for k, c, _, _ in log)
    ok = [ms for k, c, ms, _ in log if c == 200 and k == "list"]
    rej = [x for x in log if x[1] == 503]
    other5xx = [x for x in log if isinstance(x[1], int) and x[1] >= 500 and x[1] != 503]
    probe_codes = Counter(f"{p}:{c}" for p, c, _ in plog)
    return {"phase": name, "clients": clients, "seconds": seconds, "requests": len(log),
            "rps": round(len(log) / seconds, 1), "codes": dict(codes),
            "list_200_p50_ms": pct(ok, 0.5), "list_200_p95_ms": pct(ok, 0.95), "list_200_p99_ms": pct(ok, 0.99),
            "rejected_503": len(rej), "rejected_with_retry_after": sum(1 for x in rej if x[3]),
            "other_5xx": len(other5xx), "probe_codes": dict(probe_codes),
            "probe_p95_ms": pct([ms for _, c, ms in plog if c == 200], 0.95),
            "probe_failures": sum(1 for _, c, _ in plog if c != 200),
            "rss_mb": {"min": min(m for m in mem if m), "max": max(m for m in mem if m),
                       "samples": mem} if any(mem) else None}


async def inflight_metric() -> str:
    async with httpx.AsyncClient(base_url=BASE, timeout=5) as c:
        txt = (await c.get("/metrics")).text
    return "\n".join(ln for ln in txt.splitlines() if ln.startswith(("mao_api_inflight", "mao_api_overload")))


def queue_depth_backpressure() -> dict:
    from agent_observability.queue.store import QueueFull, QueueStore
    from agent_observability.storage.store import Store

    st = Store(C.URL)
    qs = QueueStore(st, max_depth_per_tenant=50)
    ok = full = 0
    for _ in range(80):
        try:
            qs.enqueue("diag.sleep", {"seconds": 0}, tenant_key="t-depth", actor="p1")
            ok += 1
        except QueueFull:
            full += 1
    other = qs.enqueue("diag.sleep", {"seconds": 0}, tenant_key="t-other", actor="p1")
    st.engine.dispose()
    return {"max_depth_per_tenant": 50, "attempts": 80, "accepted": ok, "queue_full": full,
            "other_tenant_still_accepted": bool(other)}


async def main_async(pid: int) -> dict:
    work_ids: list = []
    res = {"baseline": await phase("baseline", 4, 15, work_ids, pid)}
    res["overload"] = await phase("overload", 400, 30, work_ids, pid, cancel_frac=0.1)
    await asyncio.sleep(2)
    res["after_overload_metrics"] = await inflight_metric()
    res["recovery"] = await phase("recovery", 4, 15, work_ids, pid)
    return res


def main() -> dict:
    C.require_pg()
    C.reset_db()
    env = C.worker_env({"MAO_API_MAX_INFLIGHT": "32", "MAO_INPROCESS_WORKER": "0", "MAO_ENV": "development"})
    logd = C.RAW / "logs"
    logd.mkdir(parents=True, exist_ok=True)
    api = subprocess.Popen([C.PY, "-m", "agent_observability", "serve", "--host", "127.0.0.1", "--port", str(PORT)],
                           env=env, cwd=C.ROOT, stdout=open(logd / "api.out", "w"), stderr=open(logd / "api.err", "w"),
                           creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    try:
        for _ in range(120):
            try:
                if httpx.get(BASE + "/api/ready", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        out = {"meta": C.env_meta(), "api_max_inflight": 32, "api_pid": api.pid}
        out["api_server_pid"] = server_pid(api.pid)
        out.update(asyncio.run(main_async(out["api_server_pid"])))
        out["api_alive_after"] = api.poll() is None
        out["queue_depth"] = queue_depth_backpressure()
        out["work_items_total"] = C.q("SELECT count(*) FROM work_items")[0][0]
    finally:
        C.graceful_stop(api)
        try:
            api.wait(20)
        except subprocess.TimeoutExpired:
            api.kill()
    return out


if __name__ == "__main__":
    t0 = time.time()
    r = main()
    r["elapsed_s"] = round(time.time() - t0, 1)
    print("->", C.write("overload", r))
    print(json.dumps({k: {kk: vv for kk, vv in v.items() if kk not in ("codes", "rss_mb")} if isinstance(v, dict)
                      else v for k, v in r.items() if k in ("baseline", "overload", "recovery", "queue_depth")},
                     default=str)[:2500])
