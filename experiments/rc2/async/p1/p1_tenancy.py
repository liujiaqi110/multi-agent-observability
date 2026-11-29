"""rc.2 P1 item 8: concurrent cross-tenant safety on real PostgreSQL row-level security.

Three worker processes run as the NON-superuser role ``mao_app`` (NOBYPASSRLS, created here with a random password
held only in memory / the child environment) with a deliberately tiny pool (1 + 1 connections per engine) so that
connections are reused across tenants all the time. Load: 3 tenants x 50 run_task with ``evaluate_after`` (async
evaluation jobs) + hostile evaluation jobs that name another tenant's trace ids. Afterwards the owner role checks
every row's tenant against the work item that produced it, and the app role checks what each tenant can see.

    python p1_tenancy.py
"""

from __future__ import annotations

import json
import secrets
import sys
import time
from collections import Counter
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402

REQUEST = ("Plan a 4-day trip from Shanghai to Kyoto for 2 travelers with a total budget of 3000 USD. "
           "Interests: food and culture. Hotel at least 3 stars.")
TENANTS = ("t-alpha", "t-beta", "t-gamma")


def setup_app_role() -> str:
    eng = create_engine(C.URL)
    with eng.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
        c.execute(text("DROP ROLE IF EXISTS mao_app"))
    pw = secrets.token_hex(12)
    with eng.begin() as c:
        c.execute(text(f"CREATE ROLE mao_app LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '{pw}'"))
        c.execute(text("GRANT USAGE ON SCHEMA public TO mao_app"))
        c.execute(text("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES "
                       "TO mao_app"))
        c.execute(text("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO mao_app"))
    eng.dispose()
    from agent_observability.storage.store import GroundTruthStore, Store

    st = Store(C.URL)  # migrations as owner (RLS policies)
    st.engine.dispose()
    gt = GroundTruthStore(C.URL)  # ground-truth table is created by the owner as well (the app role has no DDL)
    gt.engine.dispose()
    return make_url(C.URL).set(username="mao_app", password=pw).render_as_string(hide_password=False)


def as_app(app_url: str, tenant: str | None, sql: str, **p) -> list[tuple]:
    eng = create_engine(app_url, pool_size=1, max_overflow=0)
    try:
        with eng.begin() as c:
            if tenant is not None:
                c.execute(text("SELECT set_config('mao.tenant_id', :t, true)"), {"t": tenant})
            return [tuple(r) for r in c.execute(text(sql), p)]
    finally:
        eng.dispose()


def run_workers(app_url: str, ids: list[str], kinds: str, name: str) -> list:
    env = {"MAO_DB_URL": app_url, "MAO_GROUND_TRUTH_DB_URL": app_url, "MAO_AUTO_MIGRATE": "0",
           "MAO_DB_POOL_SIZE": "1", "MAO_DB_MAX_OVERFLOW": "1"}
    procs = [C.spawn_worker(f"{name}{i}", kinds=kinds, concurrency=12, seconds=600, extra_env=env)
             for i in range(3)]
    C.wait_terminal(ids, timeout=500)
    # evaluations enqueued by run_task (evaluate_after) are new items: wait for them as well
    C.wait_terminal(kind="evaluate", timeout=300)
    for p in procs:
        C.graceful_stop(p)
    return [C.worker_stats(p) for p in procs]


def main() -> dict:
    C.require_pg()
    app_url = setup_app_role()
    out = {"meta": C.env_meta(), "tenants": TENANTS, "role": "mao_app NOSUPERUSER NOBYPASSRLS",
           "pool_per_engine": "1 + 1 overflow (connection reuse across tenants)"}
    ids, owner_of = [], {}
    for t in TENANTS:
        for iid in (C.enqueue_many("run_task", [{"request": REQUEST, "workflow": "travel",
                                                             "provider": "mock", "seed": k + 1,
                                                             "evaluate_after": True} for k in range(50)],
                                               tenant=t)):
            ids.append(iid)
            owner_of[iid] = t
    t0 = time.time()
    ws1 = run_workers(app_url, ids, "run_task,evaluate", "ten")
    out["phase1_s"] = round(time.time() - t0, 1)
    out["phase1_status"] = C.status_counts(ids)
    out["evaluate_jobs"] = C.status_counts(kind="evaluate")
    # hostile phase: each tenant enqueues evaluate jobs for the other tenants' traces (+ its own as control)
    tr = C.q("SELECT trace_id, tenant_id FROM traces")
    by_t = {t: [x for x, tt in tr if tt == t] for t in TENANTS}
    hostile, control = [], []
    for t in TENANTS:
        foreign = [x for u in TENANTS if u != t for x in by_t[u][:10]]
        hostile += C.enqueue_many("evaluate", [{"trace_id": x} for x in foreign], tenant=t)
        control += C.enqueue_many("evaluate", [{"trace_id": x} for x in by_t[t][:5]], tenant=t)
    ev_before = C.q("SELECT count(*) FROM evaluations")[0][0]
    ws2 = run_workers(app_url, hostile + control, "evaluate", "hos")
    hs = C.q("SELECT status, error_code, left(error, 60), count(*) FROM work_items WHERE id = ANY(:ids) "
             "GROUP BY 1, 2, 3", ids=hostile)
    cs = C.status_counts(control)
    ev_after = C.q("SELECT count(*) FROM evaluations")[0][0]
    out["hostile_evaluate"] = {"jobs": len(hostile), "outcomes": [list(r) for r in hs],
                               "succeeded": sum(r[3] for r in hs if r[0] == "succeeded")}
    out["control_evaluate"] = {"jobs": len(control), "outcomes": cs}
    out["evaluation_rows_added_by_phase2"] = ev_after - ev_before
    # owner-side consistency: every row carries the tenant of the work item that produced it
    mism = C.q("SELECT count(*) FROM work_items w JOIN traces t ON t.trace_id = w.result->>'trace_id' "
               "WHERE w.kind = 'run_task' AND t.tenant_id <> w.tenant_key")[0][0]
    ev_mism = C.q("SELECT count(*) FROM work_items w JOIN traces t ON t.trace_id = w.result->>'trace_id' "
                  "WHERE w.kind = 'evaluate' AND w.status = 'succeeded' AND t.tenant_id <> w.tenant_key")[0][0]
    orphan_spans = C.q("SELECT count(*) FROM spans s LEFT JOIN traces t USING (trace_id) "
                       "WHERE t.trace_id IS NULL")[0][0]
    out["owner_checks"] = {"run_task_trace_tenant_mismatch": mism, "evaluate_success_on_foreign_trace": ev_mism,
                           "orphan_spans": orphan_spans,
                           "traces_per_tenant": dict(Counter(t for _, t in tr))}
    # app-role visibility per tenant (RLS) and fail-closed without context
    vis = {}
    for t in TENANTS:
        own = as_app(app_url, t, "SELECT tenant_id, count(*) FROM traces GROUP BY tenant_id")
        sp = as_app(app_url, t, "SELECT count(*) FROM spans s JOIN traces t USING (trace_id) "
                                "WHERE t.tenant_id <> :t", t=t)
        foreign_spans_direct = as_app(app_url, t, "SELECT count(*) FROM spans WHERE trace_id = ANY(:x)",
                                      x=[x for u in TENANTS if u != t for x in by_t[u]])
        wi = as_app(app_url, t, "SELECT tenant_key, count(*) FROM work_items GROUP BY tenant_key")
        ins = None
        try:
            as_app(app_url, t, "INSERT INTO traces (trace_id, task_id, session_id, run_id, scenario_id, status, "
                               "started_at, start_ns, config_version, tenant_id) VALUES (md5(random()::text), "
                               "'x','x','x','x','completed','x',0,'v',:o)", o=[u for u in TENANTS if u != t][0])
            ins = "INSERTED (violation)"
        except Exception as exc:  # noqa: BLE001 - expected: RLS WITH CHECK
            ins = f"rejected: {type(exc).__name__}"
        vis[t] = {"traces_visible_by_tenant": dict(own), "foreign_spans_via_join": sp[0][0],
                  "foreign_spans_by_id": foreign_spans_direct[0][0], "work_items_visible": dict(wi),
                  "foreign_trace_insert": ins}
    vis["<no context>"] = {"traces_visible": as_app(app_url, None, "SELECT count(*) FROM traces")[0][0],
                           "spans_visible": as_app(app_url, None, "SELECT count(*) FROM spans")[0][0]}
    out["app_role_visibility"] = vis
    out["worker_stats"] = {"phase1": ws1, "phase2": ws2}
    out["cross_tenant_successes"] = (mism + ev_mism + out["hostile_evaluate"]["succeeded"]
                                     + sum(v.get("foreign_spans_via_join", 0) + v.get("foreign_spans_by_id", 0)
                                           + len([k for k in v.get("traces_visible_by_tenant", {}) if k != t])
                                           + (1 if str(v.get("foreign_trace_insert", "")).startswith("INSERTED")
                                              else 0)
                                           for t, v in vis.items() if t in TENANTS)
                                     + vis["<no context>"]["traces_visible"] + vis["<no context>"]["spans_visible"])
    return out


if __name__ == "__main__":
    t0 = time.time()
    res = main()
    res["elapsed_s"] = round(time.time() - t0, 1)
    print("->", C.write("tenancy", res))
    print(json.dumps({k: res[k] for k in ("hostile_evaluate", "control_evaluate", "owner_checks",
                                          "cross_tenant_successes")}, default=str))
