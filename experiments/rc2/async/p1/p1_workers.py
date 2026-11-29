"""rc.2 P1 worker-side experiments on the isolated PostgreSQL test instance.

    python p1_workers.py concurrency     # item 2: real coroutine concurrency (overlapping timelines, counts)
    python p1_workers.py inflight1000    # item 4: 1000 in-flight tasks, queued/running/terminal convergence
    python p1_workers.py scale           # item 11: same total load, 1/2/4 worker processes
    python p1_workers.py model_quota     # extra: is MAO_MODEL_MAX_CONCURRENCY effective across worker processes?
    python p1_workers.py crash           # item 6: hard kill of a worker, lease takeover, fencing, side effects
Every run starts from an empty, migrated database. Raw results: raw/<name>.json; worker logs: raw/logs/<name>/.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402

REQUEST = ("Plan a 4-day trip from Shanghai to Kyoto for 2 travelers with a total budget of 3000 USD. "
           "Interests: food and culture. Hotel at least 3 stars.")


def run_payloads(n: int, **extra) -> list[dict]:
    return [{"request": REQUEST, "workflow": "travel", "provider": "mock", "seed": i + 1, **extra} for i in range(n)]


def iso_ns(s: str) -> int:
    return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() * 1e9)


def item_intervals(ids: list[str]) -> list[tuple[int, int]]:
    """[claim, terminal] per work item from the audit trail (work_item_events)."""
    rows = C.q("SELECT item_id, to_status, at FROM work_item_events WHERE item_id = ANY(:ids) ORDER BY id", ids=ids)
    start, end = {}, {}
    for iid, to, at in rows:
        if to == "running":
            start[iid] = iso_ns(at)  # last claim
        elif to in C.TERMINAL:
            end[iid] = iso_ns(at)
    return [(start[i], end[i]) for i in ids if i in start and i in end]


def trace_intervals(ids: list[str]) -> list[tuple[int, int]]:
    rows = C.q("SELECT t.start_ns, t.end_ns FROM traces t JOIN work_items w ON w.result->>'trace_id' = t.trace_id "
               "WHERE w.id = ANY(:ids) AND t.end_ns IS NOT NULL", ids=ids)
    return [(int(a), int(b)) for a, b in rows]


def run_workers(n_proc: int, *, kinds: str, concurrency: int, ids: list[str], timeout: float, name: str,
                extra_env: dict | None = None, sample: bool = True) -> dict:
    procs = [C.spawn_worker(f"{name}-w{i}", kinds=kinds, concurrency=concurrency, seconds=timeout + 30,
                            extra_env=extra_env) for i in range(n_proc)]
    samples: list = []
    t0 = time.time()
    final = C.wait_terminal(ids, timeout=timeout, samples=samples if sample else None)
    wall = time.time() - t0
    for p in procs:
        C.graceful_stop(p)
    stats = [C.worker_stats(p) for p in procs]
    return {"final": final, "wall_s": round(wall, 2), "samples": samples, "worker_stats": stats}


def loop_lag(ws: list) -> dict:
    lags = [s["stats"].get("max_loop_lag_ms") for s in ws if s and "stats" in s]
    over = [s["stats"].get("loop_lag_over_100ms") for s in ws if s and "stats" in s]
    return {"max_loop_lag_ms_per_worker": lags, "loop_lag_over_100ms_per_worker": over}


# ----------------------------------------------------------------------------------------------- item 2
def exp_concurrency() -> dict:
    out = {"meta": C.env_meta()}
    C.reset_db()
    ids = C.enqueue_many("diag.sleep", [{"seconds": 1.0} for _ in range(64)])
    r = run_workers(1, kinds="diag.sleep", concurrency=16, ids=ids, timeout=120, name="conc-sleep")
    prof = C.overlap_profile(item_intervals(ids))
    se = C.q("SELECT count(*) FROM side_effects")[0][0]
    out["sleep_64x1s_c16"] = {**{k: r[k] for k in ("final", "wall_s")}, "overlap": prof, "side_effects": se,
                              **loop_lag(r["worker_stats"]), "worker_stats": r["worker_stats"],
                              "expectation": "serial = 64 s; c=16 -> >= 4 s, max_overlap <= 16"}
    C.reset_db()
    ids = C.enqueue_many("run_task", run_payloads(200))
    r = run_workers(1, kinds="run_task", concurrency=16, ids=ids, timeout=300, name="conc-run")
    out["run_task_200_c16"] = {**{k: r[k] for k in ("final", "wall_s")},
                               "item_overlap": C.overlap_profile(item_intervals(ids)),
                               "trace_overlap": C.overlap_profile(trace_intervals(ids)),
                               **loop_lag(r["worker_stats"]), "worker_stats": r["worker_stats"]}
    C.reset_db()
    ids = C.enqueue_many("run_task", run_payloads(200))
    r = run_workers(1, kinds="run_task", concurrency=1, ids=ids, timeout=600, name="conc-run-c1")
    out["run_task_200_c1_control"] = {**{k: r[k] for k in ("final", "wall_s")},
                                      "item_overlap": C.overlap_profile(item_intervals(ids)),
                                      "trace_overlap": C.overlap_profile(trace_intervals(ids)),
                                      **loop_lag(r["worker_stats"])}
    return out


# ----------------------------------------------------------------------------------------------- item 4
def exp_inflight1000() -> dict:
    C.reset_db()
    t0 = time.time()
    ids = C.enqueue_many("run_task", run_payloads(1000))
    enq = time.time() - t0
    before = C.status_counts(ids)
    r = run_workers(2, kinds="run_task", concurrency=16, ids=ids, timeout=900, name="inflight1000")
    peak_running = max((s.get("running", 0) for s in r["samples"]), default=0)
    traces = dict(C.q("SELECT status, count(*) FROM traces GROUP BY status"))
    linked = C.q("SELECT count(*) FROM work_items w JOIN traces t ON t.trace_id = w.result->>'trace_id' "
                 "WHERE w.id = ANY(:ids) AND w.status='succeeded' AND t.status='completed'", ids=ids)[0][0]
    attempts = dict(C.q("SELECT attempts, count(*) FROM work_items WHERE id = ANY(:ids) GROUP BY attempts", ids=ids))
    spans = C.q("SELECT count(*), count(DISTINCT trace_id) FROM spans")[0]
    open_spans = C.q("SELECT count(*) FROM spans WHERE end_ns IS NULL")[0][0]
    return {"meta": C.env_meta(), "enqueue_s": round(enq, 2), "status_before_workers": before,
            "capacity": "2 processes x concurrency 16 = 32 executing at most", "final": r["final"],
            "wall_s": r["wall_s"], "peak_running": peak_running, "peak_queued": max(s.get("queued", 0)
                                                                                    for s in r["samples"]),
            "traces_by_status": traces, "succeeded_items_with_completed_trace": linked, "attempts": attempts,
            "spans_total_and_traces": list(spans), "open_spans": open_spans,
            "throughput_tasks_per_s": round(1000 / r["wall_s"], 2), **loop_lag(r["worker_stats"]),
            "worker_stats": r["worker_stats"], "samples": r["samples"]}


# ----------------------------------------------------------------------------------------------- item 11
def exp_scale() -> dict:
    out = {"meta": C.env_meta(), "load": "600 run_task (mock), concurrency 8 per process, empty DB each run",
           "runs": {}}
    for n in (1, 2, 4):
        C.reset_db()
        ids = C.enqueue_many("run_task", run_payloads(600))
        r = run_workers(n, kinds="run_task", concurrency=8, ids=ids, timeout=900, name=f"scale{n}")
        iv = item_intervals(ids)
        wall = (max(e for _, e in iv) - min(s for s, _ in iv)) / 1e9
        dbconn = C.q("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()")[0][0]
        out["runs"][str(n)] = {"final": r["final"], "wall_s_poll": r["wall_s"], "wall_s_first_claim_to_last_end":
                               round(wall, 2), "tasks_per_s": round(len(iv) / wall, 2),
                               "item_overlap": C.overlap_profile(iv), **loop_lag(r["worker_stats"]),
                               "db_connections_after": dbconn,
                               "worker_stats": r["worker_stats"]}
    base = out["runs"]["1"]["tasks_per_s"]
    out["speedup"] = {k: round(v["tasks_per_s"] / base, 2) for k, v in out["runs"].items()}
    return out


# ----------------------------------------------------------------------------------------------- extra: model quota
def exp_model_quota(port: int = 18911) -> dict:
    stub = C.subprocess.Popen([C.PY, str(Path(__file__).with_name("model_stub.py")), "--port", str(port),
                               "--delay", "0.3"], cwd=C.ROOT)
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            httpx.get(base + "/stats", timeout=1)
            break
        except httpx.HTTPError:
            time.sleep(0.2)
    env = {"MAO_OPENAI_BASE_URL": base + "/v1", "MAO_OPENAI_API_KEY": "stub-not-a-secret",
           "MAO_OPENAI_MODEL": "stub-model", "MAO_MODEL_MAX_CONCURRENCY": "4"}
    out = {"meta": C.env_meta(), "limit": 4, "stub_delay_s": 0.3, "runs": {}}
    try:
        for scope in ("process", "global"):
            for n in (1, 2, 3):
                C.reset_db()
                httpx.post(base + "/reset")
                ids = C.enqueue_many("diag.model", [{"calls": 3} for _ in range(48)])
                r = run_workers(n, kinds="diag.model", concurrency=16, ids=ids, timeout=300, name=f"mq{scope}{n}",
                                extra_env={**env, "MAO_MODEL_CONCURRENCY_SCOPE": scope}, sample=False)
                st = httpx.get(base + "/stats").json()
                out["runs"][f"{scope}-{n}"] = {"scope": scope, "processes": n, "final": r["final"],
                                               "wall_s": r["wall_s"], "stub_requests": st["requests"],
                                               "stub_max_inflight": st["max_inflight"],
                                               "expected_if_global": 4, "expected_if_per_process": 4 * n}
        # crash safety of the global slots: hard-kill a worker that holds slots; the survivor must still get all 4
        C.reset_db()
        httpx.post(base + "/reset")
        ids = C.enqueue_many("diag.model", [{"calls": 20} for _ in range(16)])
        genv = {**env, "MAO_MODEL_CONCURRENCY_SCOPE": "global"}
        a = C.spawn_worker("mqkill-a", kinds="diag.model", concurrency=16, seconds=300, lease=3, extra_env=genv)
        time.sleep(4)
        C.hard_kill(a)
        a.communicate()
        httpx.post(base + "/reset")
        b = C.spawn_worker("mqkill-b", kinds="diag.model", concurrency=16, seconds=300, lease=3, extra_env=genv)
        time.sleep(6)
        st = httpx.get(base + "/stats").json()
        locks = C.q("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted")[0][0]
        final = C.wait_terminal(ids, timeout=240)
        C.graceful_stop(b)
        out["global_after_hard_kill"] = {"survivor_max_inflight_after_kill": st["max_inflight"],
                                         "advisory_locks_held_during": locks, "final": final,
                                         "survivor_stats": C.worker_stats(b),
                                         "advisory_locks_after": C.q("SELECT count(*) FROM pg_locks WHERE "
                                                                     "locktype = 'advisory'")[0][0]}
    finally:
        stub.kill()
    return out


# ----------------------------------------------------------------------------------------------- item 6
def exp_crash() -> dict:
    C.reset_db()
    out = {"meta": C.env_meta()}
    # part A: diag.sleep with an idempotent side effect; kill -9 one of two workers while it owns items
    ids = C.enqueue_many("diag.sleep", [{"seconds": 2.0} for _ in range(40)])
    kw = dict(kinds="diag.sleep", concurrency=8, seconds=200, lease=3.0, heartbeat=0.5)
    a = C.spawn_worker("crashA", **kw)
    time.sleep(1.5)
    owned = C.q("SELECT count(*) FROM work_items WHERE lease_owner='crashA' AND status='running'")[0][0]
    C.hard_kill(a)
    killed_at = time.time()
    b = C.spawn_worker("crashB", **kw)
    final = C.wait_terminal(ids, timeout=180)
    takeover = time.time() - killed_at
    C.graceful_stop(b)
    bstats = C.worker_stats(b)
    a.communicate()
    se = C.q("SELECT count(*), count(DISTINCT idempotency_key) FROM side_effects")[0]
    multi = C.q("SELECT count(*) FROM work_items WHERE id = ANY(:ids) AND attempts > 1", ids=ids)[0][0]
    ev = dict(C.q("SELECT to_status, count(*) FROM work_item_events WHERE item_id = ANY(:ids) GROUP BY to_status",
                  ids=ids))
    out["diag_sleep"] = {"items": 40, "owned_by_killed_worker_at_kill": owned, "final": final,
                         "takeover_to_all_terminal_s": round(takeover, 2), "re_executed_items": multi,
                         "side_effect_rows_and_distinct_keys": list(se), "events_by_to_status": ev,
                         "survivor_stats": bstats}
    # part B: run_task (real orchestrator + TraceWriter); kill while traces are being written
    C.reset_db()
    ids = C.enqueue_many("run_task", run_payloads(120))
    kw = dict(kinds="run_task", concurrency=16, seconds=400, lease=3.0, heartbeat=0.5)
    a = C.spawn_worker("crashRA", **kw)
    for _ in range(200):
        done = C.status_counts(ids).get("succeeded", 0)
        if done >= 20:
            break
        time.sleep(0.05)
    owned = C.q("SELECT count(*) FROM work_items WHERE lease_owner='crashRA' AND status='running'")[0][0]
    C.hard_kill(a)
    a.communicate()
    b = C.spawn_worker("crashRB", **kw)
    final = C.wait_terminal(ids, timeout=300)
    C.graceful_stop(b)
    bstats = C.worker_stats(b)
    traces = dict(C.q("SELECT status, count(*) FROM traces GROUP BY status"))
    ok_linked = C.q("SELECT count(*) FROM work_items w JOIN traces t ON t.trace_id = w.result->>'trace_id' "
                    "WHERE w.status='succeeded' AND t.status='completed'")[0][0]
    multi = C.q("SELECT count(*) FROM work_items WHERE id = ANY(:ids) AND attempts > 1", ids=ids)[0][0]
    # every trace that belongs to a superseded attempt must not be 'completed' and 'running' forever
    stale_running = C.q("SELECT count(*) FROM traces WHERE status = 'running'")[0][0]
    open_spans_on_completed = C.q("SELECT count(*) FROM spans s JOIN traces t USING (trace_id) "
                                  "WHERE t.status='completed' AND s.end_ns IS NULL")[0][0]
    out["run_task"] = {"items": 120, "owned_by_killed_worker_at_kill": owned, "final": final,
                       "re_executed_items": multi, "traces_by_status": traces,
                       "succeeded_items_with_completed_trace": ok_linked, "traces_left_running": stale_running,
                       "open_spans_in_completed_traces": open_spans_on_completed, "survivor_stats": bstats}
    return out


EXPS = {"concurrency": exp_concurrency, "inflight1000": exp_inflight1000, "scale": exp_scale,
        "model_quota": exp_model_quota, "crash": exp_crash}

if __name__ == "__main__":
    C.require_pg()
    for name in sys.argv[1:]:
        t0 = time.time()
        res = EXPS[name]()
        res["elapsed_s"] = round(time.time() - t0, 1)
        print(name, "->", C.write(name, res))
        print(json.dumps({k: v for k, v in res.items() if k not in ("samples", "meta")}, default=str)[:1500])
