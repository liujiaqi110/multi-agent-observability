"""rc.2 P2: horizontal scaling INSIDE containers -- the same total work drained by 1 / 2 / 4 worker containers of the
production compose stack (isolated project ``mao-perf``, recreated from empty volumes for every size, same image,
same host, same per-container settings: --concurrency 2, pool sizes from docker-compose.prod.yml).

The frozen 100 % load does not saturate the workers (worker CPU 9-14 % in M1), so scaling is measured on a backlog:
``--items`` run_task work items (mock provider) are enqueued through the API as fast as admission allows, then the
time until every item is terminal is measured. Reported per size: wall time, items/s, queue wait (created -> first
running) and run time (running -> succeeded) percentiles from work_item_events, attempts > 1, container CPU, and
PostgreSQL connections in use. Sizes run in the order given (default 1,2,4,2,1 to expose drift).

    python experiments/rc2/perf/container_scale.py --image mao:rc2-d073 --out experiments/rc2/perf/runs/scale-<label>.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import statistics
import sys
import threading
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "experiments" / "rc2" / "perf"))
import perf_run as PR  # noqa: E402

REQ = "Plan a 3-day trip from Shanghai to Kyoto for 2 travelers with a total budget of 3000 USD. Interests: food."


def pct(xs, p):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(p * len(xs)))], 1) if xs else None


def sample(stop: threading.Event, out: list) -> None:
    while not stop.is_set():
        r = PR.sh(["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.CPUPerc}}"], check=False).stdout
        out.append({ln.split()[0]: float(ln.split()[1].rstrip("%")) for ln in r.splitlines()
                    if ln.startswith(PR.P + "-") and len(ln.split()) == 2})
        conns = PR.psql("SELECT count(*) FROM pg_stat_activity WHERE backend_type='client backend'")
        out[-1]["pg_client_backends"] = int(conns or 0)
        stop.wait(2)


async def enqueue(url: str, tok: str, n: int) -> float:
    sem = asyncio.Semaphore(16)
    H = {"authorization": f"Bearer {tok}"}
    async with httpx.AsyncClient(base_url=url, timeout=60) as c:
        async def one(i):
            async with sem:
                for _ in range(50):
                    r = await c.post("/api/v2/work", headers=H, json={"kind": "run_task", "payload": {
                        "request": REQ, "provider": "mock", "seed": i + 1}})
                    if r.status_code in (200, 201, 202):
                        return
                    await asyncio.sleep(float(r.headers.get("retry-after") or 0.5))
                raise RuntimeError(f"enqueue {i} refused: {r.status_code}")
        t0 = time.time()
        await asyncio.gather(*(one(i) for i in range(n)))
        return time.time() - t0


def run_size(image: str, workers: int, items: int) -> dict:
    env = {"MAO_PG_PASSWORD": secrets.token_urlsafe(18), "MAO_APP_DB_PASSWORD": secrets.token_urlsafe(18),
           "MAO_HTTP_PORT": PR.PORT, "MAO_IMAGE": image, "MAO_PG_ARCHIVE": "0"}
    PR.sh(PR.COMPOSE + ["down", "-v"], env=env, check=False)
    PR.sh(PR.COMPOSE + ["up", "-d", "--no-build", "--scale", f"worker={workers}"], env=env)
    url = f"http://127.0.0.1:{PR.PORT}"
    for _ in range(180):
        try:
            if httpx.get(url + "/api/ready", timeout=3).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(1)
    boot = json.loads(PR.sh(PR.COMPOSE + ["run", "--rm", "--no-deps", "api", "python", "-m", "agent_observability",
                                          "admin", "bootstrap", "--name", "scale-admin", "--ttl-days", "1"],
                            env=env).stdout)
    A = {"authorization": f"Bearer {boot['token']}"}
    with httpx.Client(base_url=url, timeout=30) as c:
        assert c.post("/api/admin/tenants", json={"id": "load"}, headers=A).status_code in (200, 409)
        sa = c.post("/api/tenants/load/principals", json={"kind": "service_account", "display_name": "scale"},
                    headers=A).json()
        assert c.post("/api/tenants/load/members", json={"principal_id": sa["id"], "role": "operator"},
                      headers=A).status_code == 200
        tok = c.post("/api/tenants/load/tokens", json={"principal_id": sa["id"], "ttl_days": 1}, headers=A).json()["token"]
    running = int(PR.sh(["docker", "ps", "-q", "--filter", f"name={PR.P}-worker"]).stdout.count("\n"))
    samples: list = []
    stop = threading.Event()
    th = threading.Thread(target=sample, args=(stop, samples), daemon=True)
    t0 = time.time()
    th.start()
    enq_s = asyncio.run(enqueue(url, tok, items))
    while True:
        left = int(PR.psql("SELECT count(*) FROM work_items WHERE status NOT IN "
                           "('succeeded','failed','cancelled','timed_out','dead_letter')") or 0)
        if left == 0 or time.time() - t0 > 1800:
            break
        time.sleep(0.5)
    wall = time.time() - t0
    stop.set()
    th.join(10)
    rows = json.loads(PR.psql(
        "SELECT coalesce(json_agg(x), '[]') FROM (SELECT w.created_ns / 1e6 AS c_ms, "
        "(SELECT min(extract(epoch from e.at::timestamptz) * 1000) FROM work_item_events e WHERE e.item_id = w.id "
        " AND e.to_status = 'running') AS r_ms, "
        "(SELECT max(extract(epoch from e.at::timestamptz) * 1000) FROM work_item_events e WHERE e.item_id = w.id "
        " AND e.to_status = 'succeeded') AS s_ms, w.attempts, w.status FROM work_items w) x") or "[]")
    qwait = [r["r_ms"] - r["c_ms"] for r in rows if r["r_ms"]]
    runt = [r["s_ms"] - r["r_ms"] for r in rows if r["s_ms"] and r["r_ms"]]
    cpu: dict = {}
    for s in samples:
        for k, v in s.items():
            cpu.setdefault(k, []).append(v)
    return {"workers_requested": workers, "worker_containers_running": running, "items": items,
            "enqueue_s": round(enq_s, 1), "wall_s": round(wall, 1), "items_per_s": round(items / wall, 2),
            "status": dict(json.loads(PR.psql("SELECT json_object_agg(status, n) FROM (SELECT status, count(*) n FROM "
                                              "work_items GROUP BY status) x") or "{}")),
            "attempts_gt1": sum(1 for r in rows if (r["attempts"] or 0) > 1),
            "queue_wait_ms": {"p50": pct(qwait, .5), "p95": pct(qwait, .95), "max": pct(qwait, 1.0)},
            "run_ms": {"p50": pct(runt, .5), "p95": pct(runt, .95)},
            "cpu_pct_mean": {k: round(statistics.fmean(v), 1) for k, v in cpu.items() if k != "pg_client_backends"},
            "pg_client_backends_max": max(cpu.get("pg_client_backends", [0]))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--items", type=int, default=600)
    ap.add_argument("--sizes", default="1,2,4,2,1")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = Path(a.out)
    if out.exists():
        raise SystemExit(f"{out} exists (D-064)")
    PR.set_project("mao-perf")
    res = {"image": a.image, "image_id": PR.sh(["docker", "image", "inspect", "-f", "{{.Id}}", a.image]).stdout.strip(),
           "git_head": PR.sh(["git", "-C", str(ROOT), "rev-parse", "HEAD"]).stdout.strip(),
           "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "per_worker": "--concurrency 2 (compose)", "runs": []}
    try:
        for n in [int(x) for x in a.sizes.split(",")]:
            r = run_size(a.image, n, a.items)
            res["runs"].append(r)
            print(json.dumps({k: r[k] for k in ("workers_requested", "worker_containers_running", "wall_s",
                                                "items_per_s", "queue_wait_ms", "attempts_gt1", "status")}), flush=True)
    finally:
        PR.sh(PR.COMPOSE + ["down", "-v"], env={"MAO_IMAGE": a.image, "MAO_PG_PASSWORD": "x",
                                                "MAO_APP_DB_PASSWORD": "x"}, check=False)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(res, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
