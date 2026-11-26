"""Reproducible open-loop load test against a running docker-compose.prod.yml stack (frozen profile:
configs/v1.6/slo.yaml). Mock provider only: numbers say nothing about real-LLM throughput.

    MAO_LOAD_URL=http://127.0.0.1:18001 MAO_LOAD_TOKEN=<operator token> MAO_LOAD_PROJECT=mao-prodtest \
        python experiments/v1.6/loadtest.py [--soak-minutes 20] [--phases default]
Writes experiments/v1.6/logs/load_<mode>_<ts>.json.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import secrets
import statistics
import subprocess
import threading
import time
from collections import defaultdict
from pathlib import Path

import httpx
import yaml
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

ROOT = Path(__file__).resolve().parents[2]
CFG = yaml.safe_load((ROOT / "configs" / "v1.6" / "slo.yaml").read_text(encoding="utf-8"))
URL, TOKEN = os.environ["MAO_LOAD_URL"], os.environ["MAO_LOAD_TOKEN"]
PROJECT = os.environ.get("MAO_LOAD_PROJECT", "mao-prodtest")
H = {"authorization": f"Bearer {TOKEN}"}
REQ = "Plan a 3-day trip from Shanghai to Kyoto for 2 travelers with a total budget of 3000 USD. Interests: food."


def otlp_batch(n: int = 20) -> tuple[bytes, str]:
    tid = secrets.token_hex(16)
    req = ExportTraceServiceRequest()
    ss = req.resource_spans.add().scope_spans.add()
    now = time.time_ns()
    for i in range(n):
        sp = ss.spans.add()
        sp.trace_id, sp.span_id, sp.name = bytes.fromhex(tid), secrets.token_bytes(8), f"step{i}"
        sp.start_time_unix_nano, sp.end_time_unix_nano = now + i * 1000, now + i * 1000 + 500
        for k, v in (("mao.span_kind", "tool"), ("mao.agent_id", f"agent{i % 4}"), ("mao.operation", f"op{i % 5}")):
            kv = sp.attributes.add()
            kv.key, kv.value.string_value = k, v
    return req.SerializeToString(), tid


class Recorder:
    def __init__(self):
        self.rows: list[tuple] = []
        self.work_ids: list[str] = []
        self.otlp: list[tuple[str, int]] = []  # (trace id, accepted spans)
        self.lock = threading.Lock()

    def add(self, *row):
        with self.lock:
            self.rows.append(row)


async def one(c: httpx.AsyncClient, rec: Recorder, phase: str, kind: str):
    t0 = time.perf_counter()
    status, extra = -1, None
    try:
        if kind == "list_traces":
            r = await c.get("/api/traces", params={"limit": 20}, headers=H)
        elif kind == "get_work":
            wid = random.choice(rec.work_ids) if rec.work_ids else "none"
            r = await c.get(f"/api/v2/work/{wid}", headers=H)
        elif kind == "enqueue_work":
            r = await c.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": REQ}}, headers=H)
            if r.status_code == 200:
                rec.work_ids.append(r.json()["id"])
        else:
            body, tid = otlp_batch()
            r = await c.post("/v1/traces", content=body, headers={**H, "content-type": "application/x-protobuf"})
            if r.status_code == 200:
                rec.otlp.append((tid, int(r.headers.get("x-mao-ingested", 0))))
        status = r.status_code
    except Exception as exc:  # timeouts / connection errors are recorded, not hidden
        extra = type(exc).__name__
    rec.add(phase, kind, status, time.perf_counter() - t0, extra)


MAX_IN_FLIGHT = int(os.environ.get("MAO_LOAD_MAX_IN_FLIGHT", "200"))
_inflight = {"n": 0}


async def guarded(c, rec, phase, kind):
    _inflight["n"] += 1
    try:
        await one(c, rec, phase, kind)
    finally:
        _inflight["n"] -= 1


async def run_phase(c, rec, name: str, seconds: float, frac: float):
    """D-043: open loop with an in-flight cap. A request that would exceed the cap is NOT sent and is recorded as
    'shed' (offered load the system did not absorb) instead of queueing without bound in the client, which turned the
    load generator itself into the bottleneck in the first attempt."""
    tasks = []
    t_start = time.perf_counter()
    events = []
    for kind, rps in CFG["target_load_rps"].items():
        rate = rps * frac
        if rate <= 0:
            continue
        n = int(seconds * rate)
        events += [(i / rate, kind) for i in range(n)]
    events.sort()
    for at, kind in events:  # open loop: fire at the scheduled time regardless of outstanding requests
        delay = t_start + at - time.perf_counter()
        if delay > 0:
            await asyncio.sleep(delay)
        if _inflight["n"] >= MAX_IN_FLIGHT:
            rec.add(name, kind, -2, 0.0, "shed")
            continue
        tasks.append(asyncio.create_task(guarded(c, rec, name, kind)))
    await asyncio.gather(*tasks)
    rec.add(name, "_phase", 0, time.perf_counter() - t_start, f"offered={len(events)}")


def sample_resources(stop: threading.Event, out: list):
    while not stop.is_set():
        r = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}},{{.CPUPerc}},{{.MemUsage}}"],
                           capture_output=True, text=True)
        ts = time.time()
        for line in r.stdout.splitlines():
            if line.startswith(PROJECT):
                name, cpu, mem = line.split(",", 2)
                out.append({"t": ts, "container": name, "cpu_pct": float(cpu.rstrip("%") or 0), "mem": mem})
        stop.wait(10)


def pct(xs, q):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] * 1000


def summarize(rec: Recorder) -> dict:
    out: dict = defaultdict(dict)
    by = defaultdict(list)
    for phase, kind, status, lat, extra in rec.rows:
        by[(phase, kind)].append((status, lat, extra))
    for (phase, kind), xs in by.items():
        if kind == "_phase":
            out[phase]["_wall_s"] = xs[0][1]
            continue
        lats = [lat for st, lat, _ in xs if st not in (-1, -2)]
        out[phase][kind] = {"n": len(xs), "p50_ms": pct(lats, 0.5), "p95_ms": pct(lats, 0.95), "p99_ms": pct(lats, 0.99),
                            "mean_ms": statistics.mean(lats) * 1000 if lats else None,
                            "5xx": sum(1 for st, _, _ in xs if st >= 500), "429": sum(1 for st, _, _ in xs if st == 429),
                            "other_4xx": sum(1 for st, _, _ in xs if 400 <= st < 500 and st != 429),
                            "client_errors": sum(1 for st, _, _ in xs if st == -1),
                            "shed": sum(1 for st, _, _ in xs if st == -2),
                            "sent": sum(1 for st, _, _ in xs if st != -2)}
    return out


def psql(q: str) -> str:
    return subprocess.run(["docker", "exec", f"{PROJECT}-db-1", "psql", "-U", "mao", "-d", "mao", "-Atc", q],
                          capture_output=True, text=True).stdout.strip()


async def main_async(args) -> dict:
    rec = Recorder()
    res_samples: list = []
    stop = threading.Event()
    th = threading.Thread(target=sample_resources, args=(stop, res_samples), daemon=True)
    th.start()
    limits = httpx.Limits(max_connections=400, max_keepalive_connections=100)
    async with httpx.AsyncClient(base_url=URL, timeout=30, limits=limits) as c:
        await c.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": REQ}}, headers=H)
        t0 = time.time()
        if args.soak_minutes:
            await run_phase(c, rec, "soak", args.soak_minutes * 60, 1.0)
        else:
            for name, sec, frac in CFG["phases"]:
                await run_phase(c, rec, name, sec, frac)
        wall = time.time() - t0
    # drain: wait for all enqueued work to finish (max 10 min)
    t_drain = time.time()
    while time.time() - t_drain < 600:
        pending = psql("SELECT count(*) FROM work_items WHERE status IN ('queued','running','retry_wait')")
        if pending == "0":
            break
        time.sleep(5)
    drain_s = time.time() - t_drain
    stop.set()
    th.join(timeout=15)
    accepted = sum(n for _, n in rec.otlp)
    tids = [t for t, _ in rec.otlp]
    stored = 0
    for i in range(0, len(tids), 500):
        chunk = ",".join(f"'{t}'" for t in tids[i:i + 500])
        stored += int(psql(f"SELECT count(*) FROM spans WHERE trace_id IN ({chunk})") or 0)
    ids = rec.work_ids
    statuses = {}
    for i in range(0, len(ids), 500):
        chunk = ",".join(f"'{x}'" for x in ids[i:i + 500])
        for line in psql(f"SELECT status, count(*) FROM work_items WHERE id IN ({chunk}) GROUP BY status").splitlines():
            st, n = line.split("|")
            statuses[st] = statuses.get(st, 0) + int(n)
    return {"mode": "soak" if args.soak_minutes else "phases", "wall_s": wall, "drain_after_load_s": drain_s,
            "phases": summarize(rec), "otlp": {"requests_ok": len(rec.otlp), "spans_accepted": accepted,
                                               "spans_stored": stored,
                                               "completeness": stored / accepted if accepted else None},
            "work": {"enqueued": len(ids), "final_status": statuses,
                     "completed_fraction": statuses.get("succeeded", 0) / len(ids) if ids else None},
            "resources": res_samples, "slo_config_sha256": __import__("hashlib").sha256(
                (ROOT / "configs" / "v1.6" / "slo.yaml").read_bytes().replace(b"\r\n", b"\n")).hexdigest()}


def verdicts(rep: dict) -> dict:
    slo = CFG["slo"]
    cp = ("list_traces", "get_work", "enqueue_work")
    v = {}
    ph = rep["phases"]
    main = ph.get("step_100") or ph.get("soak") or {}
    p95 = {k: main.get(k, {}).get("p95_ms") for k in cp}
    v["control_plane_p95_ms"] = {"values": p95, "target": slo["control_plane_p95_ms"],
                                 "status": "PASS" if all(x is not None and x <= slo["control_plane_p95_ms"]
                                                         for x in p95.values()) else "FAIL"}
    n = sum(main.get(k, {}).get("n", 0) for k in cp)
    e = sum(main.get(k, {}).get("5xx", 0) + main.get(k, {}).get("client_errors", 0) + main.get(k, {}).get("shed", 0)
            for k in cp)
    v["control_plane_5xx_rate"] = {"value": e / n if n else None, "target": slo["control_plane_5xx_rate"],
                                   "status": "PASS" if n and e / n <= slo["control_plane_5xx_rate"] else "FAIL"}
    o = main.get("otlp_batch", {}).get("p95_ms")
    v["otlp_p95_ms"] = {"value": o, "target": slo["otlp_p95_ms"],
                        "status": "PASS" if o is not None and o <= slo["otlp_p95_ms"] else "FAIL"}
    comp = rep["otlp"]["completeness"]
    wf = rep["work"]["completed_fraction"]
    v["trace_completeness"] = {"otlp": comp, "work_completed": wf, "target": slo["trace_completeness"],
                               "status": "PASS" if comp is not None and comp >= slo["trace_completeness"] and
                               wf is not None and wf >= slo["trace_completeness"] else "FAIL"}
    if "burst_300" in ph:
        b = ph["burst_300"]
        be = sum(x["5xx"] + x["client_errors"] for k, x in b.items() if isinstance(x, dict))
        bn = sum(x["n"] for k, x in b.items() if isinstance(x, dict))
        v["overload_no_crash"] = {"5xx_or_client_error_rate": be / bn if bn else None,
                                  "status": "PASS" if bn and be / bn < 0.01 else "FAIL"}
    if "recovery_50" in ph:
        r = [ph["recovery_50"].get(k, {}).get("p95_ms") for k in cp]
        v["recovery_p95_ms"] = {"values": r, "status": "PASS" if all(x is not None and x <= slo["recovery_p95_ms"]
                                                                     for x in r) else "FAIL"}
    return v


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--soak-minutes", type=float, default=0)
    args = ap.parse_args()
    rep = asyncio.run(main_async(args))
    rep["verdicts"] = verdicts(rep)
    out = ROOT / "experiments" / "v1.6" / "logs" / f"load_{rep['mode']}_{time.strftime('%Y%m%dT%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rep, indent=1, default=str), encoding="utf-8")
    print(out)
    print(json.dumps({"verdicts": rep["verdicts"], "otlp": rep["otlp"], "work": rep["work"], "wall_s": rep["wall_s"],
                      "drain_after_load_s": rep["drain_after_load_s"]}, indent=1, default=str))


if __name__ == "__main__":
    main()
