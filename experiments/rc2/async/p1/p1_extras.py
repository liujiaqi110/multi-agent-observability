"""rc.2 P1 additional checks (AGENTS.md §5 "专项追加核验"), isolated PostgreSQL test instance.

    python p1_extras.py evaluate     # evaluate jobs: idempotency, cancellation, retry after a DB outage, permanent
                                     # failure, reading a not-yet-finished trace
    python p1_extras.py span_limit   # MAO_MAX_SPANS_PER_TRACE exceeded: effect on work-item and trace status
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402

REQUEST = ("Plan a 4-day trip from Shanghai to Kyoto for 2 travelers with a total budget of 3000 USD. "
           "Interests: food and culture. Hotel at least 3 stars.")
CONTAINER = os.environ.get("MAO_TEST_PG_CONTAINER", "mao-pg-test")


def run_until(ids, kinds, *, extra_env=None, timeout=180, name="x", concurrency=8):
    p = C.spawn_worker(name, kinds=kinds, concurrency=concurrency, seconds=timeout + 30, extra_env=extra_env)
    final = C.wait_terminal(ids, timeout=timeout)
    C.graceful_stop(p)
    return final, C.worker_stats(p)


def item(iid: str) -> dict:
    r = C.q("SELECT status, attempts, error_code, left(error, 120), result::text FROM work_items WHERE id = :i", i=iid)[0]
    return {"status": r[0], "attempts": r[1], "error_code": r[2], "error": r[3],
            "result": json.loads(r[4]) if r[4] else None}


def exp_evaluate() -> dict:
    from agent_observability.queue.store import QueueStore
    from agent_observability.storage.store import Store

    C.reset_db()
    out = {"meta": C.env_meta()}
    runs = C.enqueue_many("run_task", [{"request": REQUEST, "workflow": "travel", "provider": "mock", "seed": i + 1}
                                       for i in range(6)])
    run_until(runs, "run_task", name="ev-run")
    traces = [item(i)["result"]["trace_id"] for i in runs]
    st = Store(C.URL)
    qs = QueueStore(st)
    # 1. idempotency: same key twice -> one item; run_task re-execution path uses evaluate-after:<trace>
    a = qs.enqueue("evaluate", {"trace_id": traces[0]}, idempotency_key=f"evaluate-after:{traces[0]}", actor="p1")
    b = qs.enqueue("evaluate", {"trace_id": traces[0]}, idempotency_key=f"evaluate-after:{traces[0]}", actor="p1")
    mismatch = None
    try:
        qs.enqueue("evaluate", {"trace_id": traces[1]}, idempotency_key=f"evaluate-after:{traces[0]}", actor="p1")
    except Exception as exc:  # noqa: BLE001 - expected IdempotencyMismatch
        mismatch = type(exc).__name__
    # 2. cancellation while queued: never executed
    c = qs.enqueue("evaluate", {"trace_id": traces[2]}, actor="p1")
    cancel_res = qs.cancel(c["id"], actor="p1")
    # 3. permanent failure: unknown trace -> failed, not retried
    d = qs.enqueue("evaluate", {"trace_id": "0" * 32}, actor="p1")
    # 4. not-yet-finished trace: mark one trace running again (as if the run were still in flight)
    C.x("UPDATE traces SET status = 'running', ended_at = NULL, end_ns = NULL WHERE trace_id = :t",
        t=traces[3])
    e = qs.enqueue("evaluate", {"trace_id": traces[3]}, actor="p1")
    ids = [a["id"], d["id"], e["id"]]
    final, ws = run_until(ids, "evaluate", name="ev-1")
    ev_rows = C.q("SELECT count(DISTINCT evaluation_run_id) FROM evaluations WHERE trace_id = :t", t=traces[0])[0][0]
    out["idempotency"] = {"same_key_same_item": a["id"] == b["id"], "different_payload_same_key": mismatch,
                          "evaluation_runs_for_trace": ev_rows, "item": item(a["id"])}
    out["cancel_queued"] = {"cancel_result": cancel_res, "item": item(c["id"]),
                            "evaluations_for_trace": C.q("SELECT count(*) FROM evaluations WHERE trace_id = :t",
                                                         t=traces[2])[0][0]}
    out["permanent_unknown_trace"] = item(d["id"])
    rr = item(e["id"])
    out["unfinished_trace"] = {"item": {k: v for k, v in rr.items() if k != "result"},
                               "summary_keys": sorted((rr["result"] or {}).get("summary", {}))[:30],
                               "trace_closed_results": C.q(
                                   "SELECT metric, verdict, left(evidence::text, 160) FROM evaluations WHERE trace_id = :t "
                                   "AND evidence::text ILIKE '%trace_closed%'", t=traces[3])}
    # 5. retry + recovery: the database disappears while evaluate jobs are being executed
    f_ids = [qs.enqueue("evaluate", {"trace_id": t}, actor="p1")["id"] for t in traces[4:6] + traces[:2]]
    st.engine.dispose()
    p = C.spawn_worker("ev-outage", kinds="evaluate", concurrency=1, seconds=200, poll=0.5)
    time.sleep(0.3)
    subprocess.run(["docker", "pause", CONTAINER], capture_output=True)
    paused_at = time.time()
    time.sleep(8)
    subprocess.run(["docker", "unpause", CONTAINER], capture_output=True)
    outage = time.time() - paused_at
    final2 = C.wait_terminal(f_ids, timeout=150)
    C.graceful_stop(p)
    ws2 = C.worker_stats(p)
    out["db_outage_during_evaluate"] = {"outage_s": round(outage, 1), "final": final2,
                                        "items": [item(i) | {"result": None} for i in f_ids],
                                        "worker_stats": ws2}
    out["worker_stats"] = ws
    out["final_first_batch"] = final
    return out


def exp_span_limit() -> dict:
    out = {"meta": C.env_meta(), "limit": 10}
    C.reset_db()
    ids = C.enqueue_many("run_task", [{"request": REQUEST, "workflow": "travel", "provider": "mock", "seed": i + 1}
                                      for i in range(5)])
    final, ws = run_until(ids, "run_task", extra_env={"MAO_MAX_SPANS_PER_TRACE": "10"}, name="span-limit")
    items = [item(i) for i in ids]
    tids = [(x["result"] or {}).get("trace_id") for x in items]
    traces = C.q("SELECT trace_id, status, outcome, (SELECT count(*) FROM spans s WHERE s.trace_id = t.trace_id) "
                 "FROM traces t")
    reasons = C.q("SELECT left(attributes::text, 200) FROM events WHERE event_type = 'termination' LIMIT 5")
    out.update({"final": final, "items": items, "traces": [list(r[:4]) for r in traces if r[0] in tids],
                "termination_events": reasons, "worker_stats": ws})
    return out


EXPS = {"evaluate": exp_evaluate, "span_limit": exp_span_limit}

if __name__ == "__main__":
    C.require_pg()
    for name in sys.argv[1:]:
        t0 = time.time()
        res = EXPS[name]()
        res["elapsed_s"] = round(time.time() - t0, 1)
        print(name, "->", C.write(name, res))
        print(json.dumps(res, default=str)[:2500])
