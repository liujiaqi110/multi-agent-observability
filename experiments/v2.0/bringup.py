"""v2.0 clean bring-up E2E against a FRESH docker-compose.prod.yml project (empty volumes), driven only through the
public API and the SDK — the same path an enterprise integrator uses:

  auth -> tenants/projects/principals/tokens -> external agents (LangGraph + OpenAI Agents SDK on local Ollama, via
  mao-sdk OTLP) -> trace query -> evaluation -> sandbox (recorded) replay -> benchmark + release gate (staging tenant)
  -> metrics / alert-rule preconditions -> audit -> export -> isolation negatives.

    MAO_BRINGUP_URL=http://127.0.0.1:18002 MAO_BRINGUP_ADMIN_TOKEN=<bootstrap token> \
        PYTHONPATH=src python experiments/v2.0/bringup.py [--no-frameworks]

Every check records the observed value; the verdict is computed from them, nothing is assumed. Writes
experiments/v2.0/logs/bringup_<ts>.json. Prometheus/Alertmanager are not part of the stack here: alert *firing* is
NOT RUN; only the metric series the rules reference are checked for presence.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "sdk" / "python"))
sys.path.insert(0, str(ROOT))
OUT = ROOT / "experiments" / "v2.0" / "logs"
URL, ADMIN = os.environ["MAO_BRINGUP_URL"], os.environ["MAO_BRINGUP_ADMIN_TOKEN"]
REQ = "Plan a 3-day trip from Shanghai to Kyoto for 2 travelers with a total budget of 3000 USD. Interests: food."
CHECKS: list[dict] = []


def check(name: str, observed, ok: bool) -> None:
    CHECKS.append({"check": name, "observed": observed, "pass": bool(ok)})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {str(observed)[:160]}", flush=True)


def wait_work(c: httpx.Client, h: dict, item_id: str, timeout_s: float = 300) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        w = c.get(f"/api/v2/work/{item_id}", headers=h).json()
        if w["status"] in ("succeeded", "failed", "dead_letter", "cancelled", "timed_out"):
            return w
        time.sleep(1)
    return w


def provision(c: httpx.Client, A: dict, tenant: str) -> dict:
    """tenant + project + 3 service accounts (ingest, operator, evaluator) + a tenant admin, all through the API."""
    r = c.post("/api/admin/tenants", json={"id": tenant}, headers=A)
    assert r.status_code == 200, r.text
    prj = c.post(f"/api/tenants/{tenant}/projects", json={"name": "agents", "environment": "staging"}, headers=A).json()
    toks = {"project": prj["id"]}
    for role, scopes in (("service_account", ["ingest:otlp", "trace:read"]), ("operator", None), ("evaluator", None),
                         ("tenant_admin", None)):
        sa = c.post(f"/api/tenants/{tenant}/principals", json={"kind": "service_account", "display_name": role},
                    headers=A).json()
        assert c.post(f"/api/tenants/{tenant}/members", json={"principal_id": sa["id"], "role": role},
                      headers=A).status_code == 200
        body = {"principal_id": sa["id"], "ttl_days": 1} | ({"scopes": scopes} if scopes else {})
        toks[role] = c.post(f"/api/tenants/{tenant}/tokens", json=body, headers=A).json()["token"]
    return toks


def hdr(tok: str) -> dict:
    return {"authorization": f"Bearer {tok}"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-frameworks", action="store_true", help="skip the real LangGraph/OpenAI-Agents runs")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    nonce = secrets.token_hex(3)
    A = hdr(ADMIN)
    rep: dict = {"url": URL, "nonce": nonce, "started": time.strftime("%Y-%m-%dT%H:%M:%S")}
    with httpx.Client(base_url=URL, timeout=120) as c:
        # ---------------------------------------------------------------- 1 auth
        ready = c.get("/api/ready").json()
        check("readiness (unauthenticated probe) at migration head", ready, ready.get("ready") and
              ready["migrations"]["at_head"])
        check("unauthenticated API call refused", c.get("/api/traces").status_code, c.get("/api/traces").status_code == 401)
        check("garbage token refused", c.get("/api/traces", headers=hdr("mao_0000000000000000_x")).status_code,
              c.get("/api/traces", headers=hdr("mao_0000000000000000_x")).status_code == 401)
        who = c.get("/api/whoami", headers=A).json()
        check("bootstrap admin is platform_admin", who.get("roles"), "platform_admin" in (who.get("roles") or []))

        # ------------------------------------------------------- 2 tenants etc.
        ta, tb = f"acme-{nonce}", f"beta-{nonce}"
        T = {ta: provision(c, A, ta), tb: provision(c, A, tb)}
        wa = c.get("/api/whoami", headers=hdr(T[ta]["operator"])).json()
        check("tenant operator token bound to its tenant only", wa, wa["tenant_id"] == ta and wa["roles"] == ["operator"])
        # R3-001/002 regression on the real stack: tenant admin cannot obtain platform rights
        r = c.post("/api/admin/tenants", json={"id": f"evil-{nonce}"}, headers=hdr(T[ta]["tenant_admin"]))
        check("tenant admin cannot create tenants", r.status_code, r.status_code == 403)

        # ------------------------------------------------ 3 external agents (SDK)
        traces: dict[str, list[str]] = {ta: [], tb: []}
        if args.no_frameworks:
            rep["frameworks"] = "NOT RUN (--no-frameworks)"
        else:
            import importlib.util  # noqa: PLC0415

            spec = importlib.util.spec_from_file_location("fw_e2e", ROOT / "experiments" / "v1.5" / "framework_e2e.py")
            fw_mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(fw_mod)
            run_langgraph, run_openai_agents = fw_mod.run_langgraph, fw_mod.run_openai_agents
            rep["langgraph"] = run_langgraph(URL, T[ta]["service_account"])
            rep["openai_agents"] = run_openai_agents(URL, T[tb]["service_account"])
            time.sleep(2)
        # a minimal framework-free SDK trace per tenant (always run)
        import mao_sdk  # noqa: PLC0415
        from opentelemetry.sdk.trace import TracerProvider  # noqa: PLC0415

        for t in (ta, tb):
            mao_sdk.configure(URL, T[t]["service_account"], service=f"bringup-{t}", provider=TracerProvider(),
                              schedule_delay_ms=100)
            with mao_sdk.run(f"bringup-{t}"):
                with mao_sdk.agent("planner", "plan") as h:
                    h.set_output({"plan": "ok"})
            mao_sdk.shutdown()  # flushes
            st = mao_sdk.stats()
            check(f"SDK export accepted ({t})", st, st.get("exported", 0) >= 2 and st.get("failed_spans", 1) == 0)
        time.sleep(1)

        # ------------------------------------------------------- 4 trace query
        for t in (ta, tb):
            items = c.get("/api/traces", headers=hdr(T[t]["evaluator"])).json()["items"]
            traces[t] = [i["trace_id"] for i in items]
            fw = set()
            for tid in traces[t]:
                full = c.get(f"/api/traces/{tid}", headers=hdr(T[t]["evaluator"])).json()
                fw |= {s["attributes"].get("framework") for s in full["spans"] if s["attributes"].get("framework")}
            check(f"tenant {t} sees its external traces", {"n": len(traces[t]), "frameworks": sorted(fw)},
                  len(traces[t]) >= (1 if args.no_frameworks else 3))
        # worker-executed platform run (mock provider) in tenant A
        w = c.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": REQ}}, headers=hdr(T[ta]["operator"])).json()
        w = wait_work(c, hdr(T[ta]["operator"]), w["id"])
        run_trace = (w.get("result") or {}).get("trace_id")
        check("queued platform task executed by a worker", w["status"], w["status"] == "succeeded" and run_trace)

        # ---------------------------------------------------------- 5 evaluation
        ev = c.post(f"/api/traces/{run_trace}/evaluate", json={}, headers=hdr(T[ta]["evaluator"])).json()
        check("evaluation of the run trace", ev.get("summary"), bool(ev.get("results")))
        ext = traces[ta][0] if traces[ta] else None
        if ext:
            ev2 = c.post(f"/api/traces/{ext}/evaluate", json={}, headers=hdr(T[ta]["evaluator"])).json()
            check("rule evaluation of an external trace", ev2.get("summary"), "results" in ev2)

        # ------------------------------------------------------ 6 sandbox replay
        rp = c.post(f"/api/traces/{run_trace}/replay", json={"mode": "recorded"}, headers=hdr(T[ta]["operator"]))
        check("recorded (sandbox) replay", rp.status_code, rp.status_code == 200)
        rx = c.post(f"/api/traces/{run_trace}/replay", json={"mode": "reexecute"}, headers=hdr(T[ta]["evaluator"]))
        check("re-execution refused for evaluator (privileged)", rx.status_code, rx.status_code in (403, 404))

        # ------------------------------------------------- 7 benchmark + gate
        fi = os.environ.get("MAO_BRINGUP_EXPECT_FAULT_INJECTION", "0") == "1"
        runs = []
        for name in ("baseline", "candidate"):
            r = c.post("/api/v2/work", json={"kind": "benchmark", "payload": {"split": "dev", "limit": 6,
                                                                               "name": f"bringup-{name}"}},
                       headers=hdr(T[ta]["operator"]))
            if not fi:
                check("benchmarks refused when fault injection is disabled (production profile)", r.status_code,
                      r.status_code == 403)
                break
            w = wait_work(c, hdr(T[ta]["operator"]), r.json()["id"], 600)
            runs.append((w.get("result") or {}).get("run_id"))
            check(f"benchmark {name} executed", w["status"], w["status"] == "succeeded")
        if fi and all(runs):
            g = c.get("/api/gate", params={"baseline": runs[0], "candidate": runs[1]}, headers=hdr(T[ta]["evaluator"])).json()
            check("release gate decision computed", g.get("verdict"), g.get("verdict") in ("PASS", "FAIL", "INCONCLUSIVE"))
            rep["gate"] = g
            gx = c.get("/api/gate", params={"baseline": runs[0], "candidate": runs[1]}, headers=hdr(T[tb]["evaluator"]))
            check("other tenant cannot read the gate (404)", gx.status_code, gx.status_code == 404)

        # ------------------------------------------- 8 metrics / alert precond.
        m = c.get("/metrics", headers=A)
        names = set(re.findall(r"^(mao_[a-z_]+?)(?:_bucket|_count|_sum|_created)?[{ ]", m.text, re.M))
        rules = yaml.safe_load((ROOT / "deploy" / "monitoring" / "alert_rules.yml").read_text(encoding="utf-8"))
        wanted = set()
        for grp in rules["groups"]:
            for rule in grp["rules"]:
                wanted |= set(re.findall(r"\b(mao_[a-z_]+?)(?:_bucket|_count|_sum)?\b", rule["expr"]))
        missing = sorted(w_ for w_ in wanted if w_ not in names)
        check("every metric referenced by an alert rule is exported", {"missing": missing}, not missing)
        check("metrics require metrics:read", c.get("/metrics", headers=hdr(T[ta]["operator"])).status_code,
              c.get("/metrics", headers=hdr(T[ta]["operator"])).status_code == 403)
        rep["alert_firing"] = "NOT RUN (no Prometheus/Alertmanager in this environment)"

        # --------------------------------------------------------------- 9 audit
        au = c.get("/api/audit-log", headers=hdr(T[ta]["tenant_admin"]), params={"limit": 500}).json()["items"]
        acts = {a["action"] for a in au}
        check("tenant audit log records writes", sorted(acts)[:8], any(a.startswith("POST /api/v2/work") for a in acts))
        check("tenant audit log contains no other tenant's rows", {a.get("tenant_id") for a in au},
              {a.get("tenant_id") for a in au} <= {ta})
        txt = json.dumps(au)
        check("audit log contains no raw token secrets", None, not re.search(r"mao_[0-9a-f]{16}_[A-Za-z0-9_-]{20,}", txt))

        # -------------------------------------------------------------- 10 export
        exp = c.get(f"/api/traces/{run_trace}", headers=hdr(T[ta]["evaluator"])).json()
        (OUT / f"bringup_export_{nonce}.json").write_text(json.dumps(exp, default=str)[:2_000_000], encoding="utf-8")
        check("trace export (JSON) contains spans and no ground truth", len(exp.get("spans", [])),
              exp.get("spans") and "ground_truth" not in exp)

        # ---------------------------------------------------- 11 isolation negatives
        for tid in [run_trace] + traces[ta][:3]:
            s = c.get(f"/api/traces/{tid}", headers=hdr(T[tb]["evaluator"])).status_code
            check(f"tenant B cannot read tenant A trace {tid[:8]}", s, s == 404)
        lb = c.get("/api/traces", headers=hdr(T[tb]["evaluator"])).json()["items"]
        check("tenant B list contains no tenant A trace", len(set(i["trace_id"] for i in lb) & set(traces[ta] + [run_trace])),
              not (set(i["trace_id"] for i in lb) & set(traces[ta] + [run_trace])))
        gt = c.get(f"/api/traces/{run_trace}/ground-truth", headers=hdr(T[ta]["evaluator"])).status_code
        check("ground truth not exposed in production profile", gt, gt in (403, 404))

    rep["checks"] = CHECKS
    rep["passed"], rep["failed"] = sum(c_["pass"] for c_ in CHECKS), sum(not c_["pass"] for c_ in CHECKS)
    rep["verdict"] = "PASS" if rep["failed"] == 0 else "FAIL"
    p = OUT / f"bringup_{time.strftime('%Y%m%dT%H%M%S')}.json"
    p.write_text(json.dumps(rep, indent=1, default=str), encoding="utf-8")
    print(f"\n{rep['verdict']}: {rep['passed']} passed, {rep['failed']} failed -> {p}")
    return 0 if rep["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
