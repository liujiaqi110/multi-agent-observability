"""168 h soak runner (rc.2 P5). Drives the FROZEN 100 % load mix (configs/v1.6/slo.yaml via experiments/v1.6/loadtest.py)
against a running stack in fixed-length segments and records every segment; nothing is extrapolated.

* raw data: ``<out>/segments.ndjson`` (one JSON object per segment: latency percentiles per endpoint, 5xx/429/shed,
  OTLP spans accepted vs stored, work-item status, container resources, disk free) and ``<out>/state.json``
* resume: re-running with the same ``--out`` continues the accumulated duration; any gap between the previous
  segment's end and the new start (> 5 s) is recorded as an INTERRUPTION and every restart as a RESUME -- a run
  with either is never reported as continuous (D-074)
* safe stop: create ``<out>/STOP`` (or Ctrl+C / SIGTERM) -> the current segment finishes, state is written, exit 0;
  re-running with the same ``--out`` consumes the STOP file (renamed, recorded as ``resumed_after_stop``)
* fault exit: stops with exit 3 when a segment raises (recorded as ``segment_error``) or a guard trips: 5xx rate of a segment > --max-5xx-rate, completeness of a segment
  < --min-completeness, free disk < --min-free-gb, or the API is not ready for --max-unready-s
* the 30-day SLO is NOT proven by this run; the report must state the actual continuous duration

    MAO_LOAD_URL=http://127.0.0.1:18006 MAO_LOAD_TOKEN=<operator token> MAO_LOAD_PROJECT=mao-perf \
        python experiments/rc2/soak/soak_runner.py --out experiments/rc2/soak/runs/<label> --hours 168
    # short self-test (NOT a soak result):  --hours 0.05 --segment-minutes 1
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import shutil
import signal
import sys
import threading
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[3]
GAP_TOLERANCE_S = 5.0  # D-074: between back-to-back segments the gap is ~0.1 s; more than this is an interruption


def load_loadtest():
    spec = importlib.util.spec_from_file_location("loadtest_v16", ROOT / "experiments" / "v1.6" / "loadtest.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def read_state(p: Path, hours: float) -> dict:
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"target_hours": hours, "accumulated_s": 0.0, "segments": 0, "interruptions": [], "first_start": None,
            "last_end": None, "stopped_reason": None, "guard_trips": []}


def write_state(p: Path, st: dict) -> None:
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
    tmp.replace(p)


async def ready(url: str) -> bool:
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            return (await c.get(url + "/api/ready")).status_code == 200
    except httpx.HTTPError:
        return False


async def segment(lt, seconds: float) -> dict:
    rec = lt.Recorder()
    res: list = []
    stop = threading.Event()
    th = threading.Thread(target=lt.sample_resources, args=(stop, res), daemon=True)
    th.start()
    limits = httpx.Limits(max_connections=400, max_keepalive_connections=100)
    async with httpx.AsyncClient(base_url=lt.URL, timeout=30, limits=limits) as c:
        await lt.run_phase(c, rec, "soak", seconds, 1.0)
    stop.set()
    th.join(timeout=15)
    summ = lt.summarize(rec)["soak"]
    accepted = sum(n for _, n in rec.otlp)
    tids = [t for t, _ in rec.otlp]
    stored = 0
    for i in range(0, len(tids), 500):
        chunk = ",".join(f"'{t}'" for t in tids[i:i + 500])
        stored += int(lt.psql(f"SELECT count(*) FROM spans WHERE trace_id IN ({chunk})") or 0)
    sent = sum(v["sent"] for k, v in summ.items() if isinstance(v, dict))
    e5 = sum(v["5xx"] for k, v in summ.items() if isinstance(v, dict))
    return {"endpoints": summ, "otlp_spans_accepted": accepted, "otlp_spans_stored": stored,
            "completeness": (stored / accepted) if accepted else None, "requests_sent": sent, "5xx": e5,
            "5xx_rate": (e5 / sent) if sent else 0.0, "work_enqueued": len(rec.work_ids),
            "work_status_all": lt.psql("SELECT json_object_agg(status, n) FROM (SELECT status, count(*) n "
                                       "FROM work_items GROUP BY status) x"),
            "resources_last": res[-4:] if res else []}


async def main_async(a) -> int:
    lt = load_loadtest()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    sp, seg_log, stop_file = out / "state.json", out / "segments.ndjson", out / "STOP"
    st = read_state(sp, a.hours)
    now = time.time()
    if st["last_end"] is not None:  # D-074: every restart of the runner is a resume; any load gap is an interruption
        st.setdefault("resumes", []).append({"at": now, "gap_s": round(now - st["last_end"], 1)})
        if now - st["last_end"] > GAP_TOLERANCE_S:
            st["interruptions"].append({"from": st["last_end"], "to": now, "gap_s": round(now - st["last_end"], 1)})
    st["first_start"] = st["first_start"] or now
    if stop_file.exists():  # a STOP left by the previous run: re-running is an explicit resume, record it
        stop_file.rename(out / f"STOP.consumed-{int(now)}")
        st.setdefault("resumed_after_stop", []).append(now)
    stopping = {"flag": False}

    def _stop(*_):
        stopping["flag"] = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _stop)
    unready_since = None
    while st["accumulated_s"] < a.hours * 3600 and not stopping["flag"] and not stop_file.exists():
        if not await ready(lt.URL):
            unready_since = unready_since or time.time()
            if time.time() - unready_since > a.max_unready_s:
                st["guard_trips"].append({"t": time.time(), "guard": "api_not_ready"})
                st["stopped_reason"] = "guard:api_not_ready"
                write_state(sp, st)
                return 3
            await asyncio.sleep(5)
            continue
        unready_since = None
        secs = min(a.segment_minutes * 60, a.hours * 3600 - st["accumulated_s"])
        t0 = time.time()
        try:
            r = await segment(lt, secs)
        except Exception as exc:  # noqa: BLE001 - fault exit: record it, never die without state
            st["guard_trips"].append({"t": time.time(), "guard": "segment_error",
                                      "error": f"{type(exc).__name__}: {str(exc)[:300]}"})
            st["stopped_reason"] = "guard:segment_error"
            write_state(sp, st)
            return 3
        t1 = time.time()
        free_gb = shutil.disk_usage(str(ROOT)).free / 1e9
        rec = {"segment": st["segments"] + 1, "start": t0, "end": t1, "seconds": round(t1 - t0, 1),
               "disk_free_gb": round(free_gb, 1), **r}
        with seg_log.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        st["segments"] += 1
        st["accumulated_s"] += t1 - t0
        st["last_end"] = t1
        trips = []
        if r["5xx_rate"] > a.max_5xx_rate:
            trips.append("5xx_rate")
        if r["completeness"] is not None and r["completeness"] < a.min_completeness:
            trips.append("completeness")
        if free_gb < a.min_free_gb:
            trips.append("disk_free")
        if trips:
            st["guard_trips"].append({"t": t1, "segment": rec["segment"], "guards": trips})
            st["stopped_reason"] = "guard:" + ",".join(trips)
            write_state(sp, st)
            return 3
        write_state(sp, st)
    st["stopped_reason"] = ("completed" if st["accumulated_s"] >= a.hours * 3600 else
                            "stop_file" if stop_file.exists() else "signal")
    st["continuous"] = not st["interruptions"] and not st.get("resumes")  # D-074
    write_state(sp, st)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--hours", type=float, default=168.0)
    ap.add_argument("--segment-minutes", type=float, default=10.0)
    ap.add_argument("--max-5xx-rate", type=float, default=0.001)   # frozen control_plane_5xx_rate
    ap.add_argument("--min-completeness", type=float, default=0.999)  # frozen trace_completeness
    ap.add_argument("--min-free-gb", type=float, default=20.0)
    ap.add_argument("--max-unready-s", type=float, default=300.0)
    a = ap.parse_args()
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    return asyncio.run(main_async(a))


if __name__ == "__main__":
    raise SystemExit(main())
