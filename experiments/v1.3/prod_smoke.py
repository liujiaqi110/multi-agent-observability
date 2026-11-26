"""Smoke + kill drill against a running docker-compose.prod.yml stack (isolated project name).

    MAO_SMOKE_URL=http://127.0.0.1:18001 MAO_SMOKE_TOKEN=... MAO_SMOKE_PROJECT=mao-prodtest python experiments/v1.3/prod_smoke.py
Writes experiments/v1.3/logs/prod_smoke.json.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import httpx

URL, TOKEN, PROJECT = os.environ["MAO_SMOKE_URL"], os.environ["MAO_SMOKE_TOKEN"], os.environ["MAO_SMOKE_PROJECT"]
OUT = Path(__file__).resolve().parent / "logs" / "prod_smoke.json"
NONCE = str(int(time.time()))
H = {"authorization": f"Bearer {TOKEN}"}
REQ = "Plan a 3-day trip from Shanghai to Kyoto for 2 travelers with a total budget of 3000 USD. Interests: food."


def main() -> None:
    rep: dict = {}
    with httpx.Client(base_url=URL, timeout=30) as c:
        rep["health"] = c.get("/api/health").json()
        rep["ready_status"] = c.get("/api/ready").status_code
        rep["unauthenticated_status"] = c.get("/api/v2/work").status_code
        rep["oversized_status"] = c.post("/api/v2/work", headers={**H, "content-type": "application/json"},
                                         content=b"x" * 2_000_000).status_code
        rep["ground_truth_status"] = c.get("/api/traces/x/ground-truth", headers=H).status_code
        ids = [c.post("/api/v2/work", headers=H, json={"kind": "run_task", "payload": {"request": REQ, "seed": i},
                                                         "idempotency_key": f"smoke-{NONCE}-{i}"}).json()["id"]
               for i in range(20)]
        dup = c.post("/api/v2/work", headers=H, json={"kind": "run_task", "payload": {"request": REQ, "seed": 0},
                                                       "idempotency_key": f"smoke-{NONCE}-0"}).json()
        rep["duplicate_enqueue_deduplicated"] = dup["deduplicated"] and dup["id"] == ids[0]
        time.sleep(1.5)
        workers = subprocess.run(["docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={PROJECT}",
                                  "--filter", "label=com.docker.compose.service=worker"],
                                 capture_output=True, text=True).stdout.split()
        rep["workers_before_kill"] = len(workers)
        if workers:
            subprocess.run(["docker", "kill", workers[0]], check=True)  # SIGKILL: no drain
            rep["killed_worker"] = workers[0][:12]
        t0 = time.time()
        while time.time() - t0 < 240:
            st = [c.get(f"/api/v2/work/{i}", headers=H).json()["status"] for i in ids]
            if all(x in ("succeeded", "failed", "dead_letter") for x in st):
                break
            time.sleep(2)
        rep["completion_s_after_kill"] = time.time() - t0
        items = [c.get(f"/api/v2/work/{i}", headers=H).json() for i in ids]
        from collections import Counter
        rep["final_status"] = dict(Counter(x["status"] for x in items))
        rep["items_with_lease_takeover"] = sum(1 for x in items if any(e["to_status"] == "retry_wait" for e in x["events"]))
        traces = {x["result"]["trace_id"] for x in items if x.get("result")}
        rep["distinct_traces"] = len(traces)
        rep["traces_valid"] = all(c.get(f"/api/traces/{t}", headers=H).json()["validation"]["valid"] for t in traces)
        rep["ready_after"] = c.get("/api/ready").json()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(rep, indent=1, default=str), encoding="utf-8")
    print(json.dumps({k: v for k, v in rep.items() if k != "ready_after"}, indent=1, default=str))


if __name__ == "__main__":
    main()
