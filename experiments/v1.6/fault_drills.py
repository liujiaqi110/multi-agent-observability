"""Fault drills on the isolated production-reference stack (project mao-prodtest): API kill, database restart,
worker network partition. For each: inject, keep enqueuing work, measure recovery and verify no task is lost or
executed twice (side-effect rows), and that /api/ready recovers.

    MAO_LOAD_URL=http://127.0.0.1:18001 MAO_LOAD_TOKEN=<operator token> python experiments/v1.6/fault_drills.py
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
URL, TOKEN = os.environ["MAO_LOAD_URL"], os.environ["MAO_LOAD_TOKEN"]
P = "mao-prodtest"
H = {"authorization": f"Bearer {TOKEN}"}
REQ = "Plan a 3-day trip from Shanghai to Kyoto for 2 travelers with a total budget of 3000 USD. Interests: food."


def sh(*a):
    return subprocess.run(list(a), capture_output=True, text=True)


def psql(q):
    return sh("docker", "exec", f"{P}-db-1", "psql", "-U", "mao", "-d", "mao", "-Atc", q).stdout.strip()


def enqueue(c, n, tag):
    ids = []
    for i in range(n):
        try:
            r = c.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": REQ}, "idempotency_key": f"{tag}-{i}"},
                       headers=H, timeout=5)
            if r.status_code == 200:
                ids.append(r.json()["id"])
        except httpx.HTTPError:
            pass
    return ids


def wait_ready(c, timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if c.get("/api/ready", timeout=3).status_code == 200:
                return time.time() - t0
        except httpx.HTTPError:
            pass
        time.sleep(1)
    return None


def settle(ids, timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = psql("SELECT status, count(*) FROM work_items WHERE id IN ({}) GROUP BY status".format(",".join(f"'{i}'" for i in ids)))
        d = dict(line.split("|") for line in st.splitlines() if line)
        if not set(d) & {"queued", "running", "retry_wait"}:
            return {k: int(v) for k, v in d.items()}, time.time() - t0
        time.sleep(3)
    return {k: int(v) for k, v in d.items()}, None


def traces_for(ids):
    # each succeeded item produced one trace; duplicates would show as more traces than items
    return int(psql("SELECT count(*) FROM traces WHERE attributes->>'work_item_id' IN ({})".format(",".join(f"'{i}'" for i in ids))) or 0)


def main():
    rep = {}
    with httpx.Client(base_url=URL) as c:
        # 1) API kill: SIGKILL the API container; workers keep draining; API restarts via restart policy / up
        before = enqueue(c, 20, f"api-kill-{int(time.time())}")
        sh("docker", "kill", f"{P}-api-1")
        t0 = time.time()
        during = []
        sh("docker", "start", f"{P}-api-1")
        rec = wait_ready(c)
        during = enqueue(c, 10, f"api-kill-after-{int(time.time())}")
        st, dt = settle(before + during)
        rep["api_kill"] = {"ready_after_s": rec, "since_kill_s": time.time() - t0, "items": len(before + during),
                           "final": st, "settle_s": dt, "traces": traces_for(before + during)}
        # 2) database restart while work is in flight
        ids = enqueue(c, 30, f"db-restart-{int(time.time())}")
        time.sleep(1)
        t0 = time.time()
        sh("docker", "restart", f"{P}-db-1")
        rec = wait_ready(c)
        st, dt = settle(ids)
        rep["db_restart"] = {"ready_after_s": rec, "items": len(ids), "final": st, "settle_s": dt,
                             "traces": traces_for(ids)}
        # 3) network partition of one worker for 20 s (> 30 s lease? no: 20 s < lease 30 s -> its lease may expire
        #    only if the partition is longer; we use 40 s to force a takeover)
        ids = enqueue(c, 20, f"partition-{int(time.time())}")
        nets = sh("docker", "inspect", "-f", "{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}",
                  f"{P}-worker-1").stdout.split()
        net = nets[0] if nets else f"{P}_default"
        sh("docker", "network", "disconnect", net, f"{P}-worker-1")
        time.sleep(40)
        sh("docker", "network", "connect", net, f"{P}-worker-1")
        st, dt = settle(ids)
        rep["worker_partition_40s"] = {"network": net, "items": len(ids), "final": st, "settle_s": dt,
                                       "traces": traces_for(ids),
                                       "lease_takeovers": int(psql("SELECT count(*) FROM work_item_events WHERE reason LIKE "
                                                                   "'lease of %expired' AND item_id IN ({})".format(",".join(
                                                                       f"'{i}'" for i in ids))) or 0)}
        rep["ready_end"] = c.get("/api/ready").status_code
    out = ROOT / "experiments" / "v1.6" / "logs" / "fault_drills.json"
    out.write_text(json.dumps(rep, indent=1), encoding="utf-8")
    print(json.dumps(rep, indent=1))


if __name__ == "__main__":
    main()
