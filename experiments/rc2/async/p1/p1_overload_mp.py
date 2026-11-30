"""rc.2 P1 item 10 re-test: API overload with a MULTI-PROCESS load generator, separating client- from server-side
latency (the first run, raw/overload.json, used one client process whose event loop saturated -> INCONCLUSIVE).

Same server setup as p1_api.py (one ``mao serve`` process, development auth, MAO_API_MAX_INFLIGHT=32, isolated PG)
and the same request mix (60 % trace list, 20 % enqueue, 20 % get, 10 % client-side cancellations under overload).
Load: ``--procs`` client processes x ``--clients`` coroutines each (default 8 x 50 = 400, as in the first run).

Latency is measured at three points so the bottleneck can be attributed:
  1. loaded clients: end-to-end latency + each client process's own event-loop lag and CPU time (if the client loop
     lags, its latencies include client-side queueing);
  2. reference probe: a separate, otherwise idle process sending one ``/api/traces?limit=20`` every 200 ms -- the
     server latency as seen by an unsaturated client (includes accept/parse/loop queueing on the server);
  3. server histogram: delta of ``mao_http_request_duration_seconds`` (handler time after admission) per phase.

    python p1_overload_mp.py [--procs 8 --clients 50]
    python p1_overload_mp.py --client <out.json> --clients 50 --seconds 30 --cancel 0.1   (internal)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402
from p1_api import BASE, PORT, REQUEST, pct, queue_depth_backpressure, rss_mb, server_pid  # noqa: E402


# --------------------------------------------------------------------------------------------- client process
async def _client(c, stop, log, work_ids, cancel_frac, seed):
    rng = random.Random(seed)
    while not stop.is_set():
        r = rng.random()
        kind = "list" if r < 0.6 else ("enqueue" if r < 0.8 or not work_ids else "get")
        t0 = time.perf_counter()
        try:
            coro = (c.get("/api/traces?limit=20") if kind == "list" else
                    c.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": REQUEST,
                                                                                "provider": "mock"}})
                    if kind == "enqueue" else c.get(f"/api/v2/work/{rng.choice(work_ids)}"))
            resp = await (asyncio.wait_for(coro, 0.05) if rng.random() < cancel_frac else coro)
            if kind == "enqueue" and resp.status_code in (200, 201, 202):
                try:
                    work_ids.append(resp.json()["id"])
                except Exception:  # noqa: BLE001
                    pass
            log.append((kind, resp.status_code, (time.perf_counter() - t0) * 1000,
                        bool(resp.headers.get("retry-after"))))
        except TimeoutError:
            log.append((kind, "client_cancel", (time.perf_counter() - t0) * 1000, False))
        except httpx.HTTPError as exc:
            log.append((kind, f"err:{type(exc).__name__}", (time.perf_counter() - t0) * 1000, False))
            await asyncio.sleep(0.05)


async def _lag(stop, lags):
    while not stop.is_set():
        t0 = time.perf_counter()
        await asyncio.sleep(0.01)
        lags.append((time.perf_counter() - t0 - 0.01) * 1000)


async def client_main(clients: int, seconds: float, cancel_frac: float, seed: int) -> dict:
    stop = asyncio.Event()
    log: list = []
    lags: list = []
    work_ids: list = []
    limits = httpx.Limits(max_connections=clients + 4, max_keepalive_connections=clients + 4)
    cpu0 = time.process_time()
    async with httpx.AsyncClient(base_url=BASE, timeout=30, limits=limits) as c:
        tasks = [asyncio.create_task(_client(c, stop, log, work_ids, cancel_frac, seed * 1000 + i))
                 for i in range(clients)]
        lt = asyncio.create_task(_lag(stop, lags))
        await asyncio.sleep(seconds)
        stop.set()
        await asyncio.gather(*tasks, lt, return_exceptions=True)
    return {"log": log, "loop_lag_ms": {"p50": pct(lags, 0.5), "p95": pct(lags, 0.95), "p99": pct(lags, 0.99),
                                        "max": round(max(lags), 1) if lags else None},
            "cpu_s": round(time.process_time() - cpu0, 2), "wall_s": seconds}


async def ref_probe_main(seconds: float) -> dict:
    out: list = []
    async with httpx.AsyncClient(base_url=BASE, timeout=30) as c:
        t_end = time.time() + seconds
        while time.time() < t_end:
            t0 = time.perf_counter()
            try:
                r = await c.get("/api/traces?limit=20")
                out.append((r.status_code, (time.perf_counter() - t0) * 1000))
            except httpx.HTTPError as exc:
                out.append((f"err:{type(exc).__name__}", (time.perf_counter() - t0) * 1000))
            await asyncio.sleep(0.2)
    return {"log": out}


# --------------------------------------------------------------------------------------------- orchestration
def scrape_hist() -> dict:
    """{route: {le: cumulative count}} for GET routes of the server-side latency histogram."""
    txt = httpx.get(BASE + "/metrics", timeout=10).text
    h: dict = {}
    for ln in txt.splitlines():
        if ln.startswith("mao_http_request_duration_seconds_bucket{") and 'method="GET"' in ln:
            labels, val = ln.split("} ")
            d = dict(kv.split("=", 1) for kv in labels.split("{", 1)[1].split(","))
            route, le = d["route"].strip('"'), d["le"].strip('"')
            h.setdefault(route, {})[le] = float(val)
    return h


def hist_delta_pct(a: dict, b: dict, route: str) -> dict:
    """Bucket-resolution percentiles of the server handler time for one route between two scrapes."""
    ra, rb = a.get(route, {}), b.get(route, {})
    les = sorted((k for k in rb), key=lambda x: float("inf") if x == "+Inf" else float(x))
    cum = [(le, rb.get(le, 0) - ra.get(le, 0)) for le in les]
    n = cum[-1][1] if cum else 0
    res = {"count": int(n)}
    for p in (0.5, 0.95, 0.99):
        res[f"p{int(p * 100)}_le_s"] = next((le for le, c in cum if n and c >= p * n), None)
    return res


def run_phase(name: str, procs: int, clients: int, seconds: float, cancel: float, pid: int, tmp: Path) -> dict:
    env = {**os.environ, "PYTHONPATH": "src"}
    me = str(Path(__file__).resolve())
    h0 = scrape_hist()
    outs = [tmp / f"{name}-c{i}.json" for i in range(procs)]
    ps = [subprocess.Popen([C.PY, me, "--client", str(o), "--clients", str(clients), "--seconds", str(seconds),
                            "--cancel", str(cancel), "--seed", str(i + 1)], env=env, cwd=C.ROOT,
                           stdout=subprocess.DEVNULL, stderr=open(tmp / f"{name}-c{i}.err", "w"))
          for i, o in enumerate(outs)]
    ref_out = tmp / f"{name}-ref.json"
    ref = subprocess.Popen([C.PY, me, "--ref", str(ref_out), "--seconds", str(seconds)], env=env, cwd=C.ROOT,
                           stdout=subprocess.DEVNULL, stderr=open(tmp / f"{name}-ref.err", "w"))
    mem, plog = [], []
    t0 = time.time()
    while time.time() - t0 < seconds:
        mem.append(rss_mb(pid))
        for path in ("/api/health", "/api/ready", "/metrics"):
            ts = time.perf_counter()
            try:
                plog.append((path, httpx.get(BASE + path, timeout=5).status_code, (time.perf_counter() - ts) * 1000))
            except httpx.HTTPError as exc:
                plog.append((path, f"err:{type(exc).__name__}", (time.perf_counter() - ts) * 1000))
        time.sleep(0.8)
    for p in ps + [ref]:
        p.wait(timeout=seconds + 120)
    h1 = scrape_hist()
    log, lags, cpu = [], [], []
    for o in outs:
        d = json.loads(o.read_text(encoding="utf-8"))
        log += d["log"]
        lags.append(d["loop_lag_ms"])
        cpu.append(d["cpu_s"])
    refd = json.loads(ref_out.read_text(encoding="utf-8"))["log"]
    ok_list = [ms for k, c, ms, _ in log if k == "list" and c == 200]
    rej = [x for x in log if x[1] == 503]
    return {
        "phase": name, "client_procs": procs, "clients_per_proc": clients, "clients": procs * clients,
        "seconds": seconds, "requests": len(log), "rps": round(len(log) / seconds, 1),
        "codes": dict(Counter(f"{k}:{c}" for k, c, _, _ in log)),
        "loaded_clients_list_200_ms": {"p50": pct(ok_list, 0.5), "p95": pct(ok_list, 0.95),
                                       "p99": pct(ok_list, 0.99), "n": len(ok_list)},
        "reference_probe_list_ms": {"p50": pct([ms for c, ms in refd if c == 200], 0.5),
                                    "p95": pct([ms for c, ms in refd if c == 200], 0.95),
                                    "max": pct([ms for c, ms in refd if c == 200], 1.0),
                                    "codes": dict(Counter(str(c) for c, _ in refd))},
        "server_handler_traces_list": hist_delta_pct(h0, h1, "/api/traces"),
        "client_loop_lag_ms_per_proc": lags,
        "client_cpu_utilisation_per_proc": [round(c / seconds, 2) for c in cpu],
        "rejected_503": len(rej), "rejected_with_retry_after": sum(1 for x in rej if x[3]),
        "other_5xx": sum(1 for x in log if isinstance(x[1], int) and x[1] >= 500 and x[1] != 503),
        "probe_codes": dict(Counter(f"{p}:{c}" for p, c, _ in plog)),
        "probe_failures": sum(1 for _, c, _ in plog if c != 200),
        "probe_p95_ms": pct([ms for _, c, ms in plog if c == 200], 0.95),
        "rss_mb": {"min": min(m for m in mem if m), "max": max(m for m in mem if m)} if any(mem) else None,
    }


def main(procs: int, clients: int) -> dict:
    C.require_pg()
    C.reset_db()
    env = C.worker_env({"MAO_API_MAX_INFLIGHT": "32", "MAO_INPROCESS_WORKER": "0", "MAO_ENV": "development"})
    logd = C.RAW / "logs"
    logd.mkdir(parents=True, exist_ok=True)
    tmp = logd / f"overload_mp_{time.strftime('%Y%m%dT%H%M%S')}"
    tmp.mkdir()
    api = subprocess.Popen([C.PY, "-m", "agent_observability", "serve", "--host", "127.0.0.1", "--port", str(PORT)],
                           env=env, cwd=C.ROOT, stdout=open(tmp / "api.out", "w"), stderr=open(tmp / "api.err", "w"),
                           creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    try:
        for _ in range(120):
            try:
                if httpx.get(BASE + "/api/ready", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        out = {"meta": C.env_meta(), "api_max_inflight": 32, "cpu_count": os.cpu_count(),
               "load_generator": f"{procs} processes x {clients} coroutines", "raw_dir": str(tmp.relative_to(C.ROOT))}
        pid = out["api_server_pid"] = server_pid(api.pid)
        out["baseline"] = run_phase("baseline", 1, 4, 15, 0.0, pid, tmp)
        out["overload"] = run_phase("overload", procs, clients, 30, 0.1, pid, tmp)
        time.sleep(2)
        txt = httpx.get(BASE + "/metrics", timeout=10).text
        out["after_overload_metrics"] = "\n".join(ln for ln in txt.splitlines()
                                                  if ln.startswith(("mao_api_inflight", "mao_api_overload")))
        out["recovery"] = run_phase("recovery", 1, 4, 15, 0.0, pid, tmp)
        # control: same 400 clients from a single client process (the first run's configuration), same server
        out["control_single_client_proc"] = run_phase("control_1proc", 1, procs * clients, 30, 0.1, pid, tmp)
        out["api_alive_after"] = api.poll() is None
        out["queue_depth"] = queue_depth_backpressure()
    finally:
        C.graceful_stop(api)
        try:
            api.wait(20)
        except subprocess.TimeoutExpired:
            api.kill()
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--client")
    ap.add_argument("--ref")
    ap.add_argument("--procs", type=int, default=8)
    ap.add_argument("--clients", type=int, default=50)
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--cancel", type=float, default=0.0)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    from agent_observability.aio_compat import install_event_loop_policy

    install_event_loop_policy()
    if a.client:
        Path(a.client).write_text(json.dumps(asyncio.run(client_main(a.clients, a.seconds, a.cancel, a.seed))),
                                  encoding="utf-8")
    elif a.ref:
        Path(a.ref).write_text(json.dumps(asyncio.run(ref_probe_main(a.seconds))), encoding="utf-8")
    else:
        t0 = time.time()
        r = main(a.procs, a.clients)
        r["elapsed_s"] = round(time.time() - t0, 1)
        print("->", C.write("overload_mp", r))
        for k in ("baseline", "overload", "recovery", "control_single_client_proc"):
            v = r[k]
            print(k, json.dumps({kk: v[kk] for kk in ("clients", "rps", "loaded_clients_list_200_ms",
                                                       "reference_probe_list_ms", "server_handler_traces_list",
                                                       "client_loop_lag_ms_per_proc", "rejected_503", "other_5xx",
                                                       "probe_failures", "rss_mb")}))
