"""End-to-end v1.4 checks against a running docker-compose.prod.yml stack (isolated project).

    MAO_SMOKE_URL=http://127.0.0.1:18001 MAO_SMOKE_ADMIN_TOKEN=<bootstrap token> python experiments/v1.4/prod_security_smoke.py
"""

from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path

import httpx
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

URL, ADMIN = os.environ["MAO_SMOKE_URL"], os.environ["MAO_SMOKE_ADMIN_TOKEN"]
OUT = Path(__file__).resolve().parent / "logs" / "prod_security_smoke.json"
REQ = "Plan a 3-day trip from Shanghai to Kyoto for 2 travelers with a total budget of 3000 USD. Interests: food."
NONCE = str(int(time.time()))[-6:]


def otlp(trace_hex: str, span_hex: str) -> bytes:
    req = ExportTraceServiceRequest()
    sp = req.resource_spans.add().scope_spans.add().spans.add()
    sp.trace_id, sp.span_id, sp.name = bytes.fromhex(trace_hex), bytes.fromhex(span_hex), "external-agent-step"
    sp.start_time_unix_nano, sp.end_time_unix_nano = time.time_ns(), time.time_ns() + 1000
    return req.SerializeToString()


def main() -> None:
    rep: dict = {}
    A = {"authorization": f"Bearer {ADMIN}"}
    with httpx.Client(base_url=URL, timeout=60) as c:
        rep["whoami_admin"] = c.get("/api/whoami", headers=A).json()["roles"]
        tenants = [f"acme{NONCE}", f"beta{NONCE}"]
        tok = {}
        for t in tenants:
            assert c.post("/api/admin/tenants", json={"id": t}, headers=A).status_code == 200
            sa = c.post(f"/api/tenants/{t}/principals", json={"kind": "service_account", "display_name": "ingest"},
                        headers=A).json()
            c.post(f"/api/tenants/{t}/members", json={"principal_id": sa["id"], "role": "service_account"}, headers=A)
            op = c.post(f"/api/tenants/{t}/principals", json={"kind": "service_account", "display_name": "op"},
                        headers=A).json()
            c.post(f"/api/tenants/{t}/members", json={"principal_id": op["id"], "role": "operator"}, headers=A)
            tok[t] = c.post(f"/api/tenants/{t}/tokens", json={"principal_id": sa["id"], "scopes": ["ingest:otlp", "trace:read"]},
                            headers=A).json()["token"]
            tok[t + ":op"] = c.post(f"/api/tenants/{t}/tokens", json={"principal_id": op["id"]}, headers=A).json()["token"]
        ha, hb = ({"authorization": f"Bearer {tok[t]}", "content-type": "application/x-protobuf"} for t in tenants)
        tr_a = secrets.token_hex(16)  # fresh id per run (ids are global; reusing one would be rejected)
        rep["otlp_a"] = dict(c.post("/v1/traces", content=otlp(tr_a, secrets.token_hex(8)), headers=ha).headers)
        rep["otlp_b_into_a"] = c.post("/v1/traces", content=otlp(tr_a, secrets.token_hex(8)), headers=hb).headers.get("x-mao-rejected")
        hoa = {"authorization": f"Bearer {tok[tenants[0] + ':op']}"}
        hob = {"authorization": f"Bearer {tok[tenants[1] + ':op']}"}
        run = c.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": REQ}}, headers=hoa).json()
        for _ in range(60):
            w = c.get(f"/api/v2/work/{run['id']}", headers=hoa).json()
            if w["status"] in ("succeeded", "failed", "dead_letter"):
                break
            time.sleep(1)
        rep["worker_run_status"] = w["status"]
        trace_run = (w.get("result") or {}).get("trace_id")
        rep["owner_sees_run_trace"] = c.get(f"/api/traces/{trace_run}", headers=hoa).status_code
        rep["other_tenant_run_trace"] = c.get(f"/api/traces/{trace_run}", headers=hob).status_code
        rep["other_tenant_otlp_trace"] = c.get(f"/api/traces/{tr_a}", headers=hob).status_code
        rep["owner_otlp_trace"] = c.get(f"/api/traces/{tr_a}", headers=hoa).status_code
        rep["list_a"] = c.get("/api/traces", headers=hoa).json()["total"]
        rep["list_b"] = c.get("/api/traces", headers=hob).json()["total"]
        rep["fault_injection_refused"] = c.post("/api/runs", json={"request": REQ, "faults": [
            {"fault_type": "tool_error", "target_agent": "researcher", "target": "search_hotels"}]},
            headers=hoa).status_code
        rep["unauthenticated"] = c.get("/api/traces").status_code
        rep["legacy_static_token"] = c.get("/api/traces", headers={"authorization": "Bearer docker-e2e-token"}).status_code
        rep["audit_entries_admin"] = len(c.get("/api/audit-log", headers=A).json()["items"])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(rep, indent=1, default=str), encoding="utf-8")
    print(json.dumps(rep, indent=1, default=str))


if __name__ == "__main__":
    main()
