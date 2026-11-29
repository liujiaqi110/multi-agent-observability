"""Authorization boundary matrix against a running production-profile stack (isolated instance).

Tenant A owns: a worker-executed run trace, an OTLP trace, a work item, an evaluation, a replay.
Every role of tenant B attacks every object of A; A's low-privilege roles attempt privileged operations. A cell passes
when the observed status is in the allowed set (404 for cross-tenant objects -- no existence oracle -- or 401/403
for missing permission). Writes experiments/rc2/security/authz_matrix.json.

    MAO_URL=http://127.0.0.1:18005 MAO_ADMIN_TOKEN=<bootstrap token> python experiments/rc2/security/authz_matrix.py
"""

from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path

import httpx
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

URL, ADMIN = os.environ["MAO_URL"], os.environ["MAO_ADMIN_TOKEN"]
OUT = Path(__file__).resolve().parent / "authz_matrix.json"
REQ = "Plan a 3-day trip from Shanghai to Kyoto for 2 travelers with a total budget of 3000 USD. Interests: food."
ROLES = ("viewer", "operator", "evaluator", "tenant_admin", "service_account")


def h(tok: str, **extra) -> dict:
    return {"authorization": f"Bearer {tok}", **extra}


def provision(c: httpx.Client, A: dict, tenant: str) -> dict[str, str]:
    assert c.post("/api/admin/tenants", json={"id": tenant}, headers=A).status_code == 200
    toks = {}
    for role in ROLES:
        sa = c.post(f"/api/tenants/{tenant}/principals", json={"kind": "service_account", "display_name": role},
                    headers=A).json()
        assert c.post(f"/api/tenants/{tenant}/members", json={"principal_id": sa["id"], "role": role},
                      headers=A).status_code == 200
        r = c.post(f"/api/tenants/{tenant}/tokens", json={"principal_id": sa["id"], "ttl_days": 1}, headers=A).json()
        toks[role] = r["token"]
        toks[role + ":token_id"] = r["token_meta"]["id"]
        toks[role + ":principal"] = sa["id"]
    return toks


def otlp(trace_hex: str) -> bytes:
    req = ExportTraceServiceRequest()
    sp = req.resource_spans.add().scope_spans.add().spans.add()
    sp.trace_id, sp.span_id, sp.name = bytes.fromhex(trace_hex), bytes.fromhex(secrets.token_hex(8)), "ext"
    sp.start_time_unix_nano, sp.end_time_unix_nano = time.time_ns(), time.time_ns() + 1000
    return req.SerializeToString()


def main() -> int:
    A = h(ADMIN)
    n = secrets.token_hex(3)
    ta, tb = f"authz-a-{n}", f"authz-b-{n}"
    cells: list[dict] = []
    with httpx.Client(base_url=URL, timeout=120) as c:
        TA, TB = provision(c, A, ta), provision(c, A, tb)
        # --- objects of tenant A
        w = c.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": REQ}}, headers=h(TA["operator"])).json()
        for _ in range(120):
            st = c.get(f"/api/v2/work/{w['id']}", headers=h(TA["operator"])).json()
            if st["status"] in ("succeeded", "failed", "dead_letter"):
                break
            time.sleep(1)
        run_trace = st["result"]["trace_id"]
        ext_trace = secrets.token_hex(16)
        assert c.post("/v1/traces", content=otlp(ext_trace), headers=h(TA["service_account"], **{
            "content-type": "application/x-protobuf"})).headers.get("x-mao-ingested") == "1"
        assert c.post(f"/api/traces/{run_trace}/evaluate", json={}, headers=h(TA["evaluator"])).status_code == 200
        assert c.post(f"/api/traces/{run_trace}/replay", json={"mode": "recorded"},
                      headers=h(TA["operator"])).status_code == 200
        queued = c.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": REQ}, "priority": 1000,
                                              "deadline_s": 3600}, headers=h(TA["operator"])).json()["id"]

        def cell(name: str, method: str, path: str, tok: str, allowed: set[int], **kw) -> None:
            r = c.request(method, path, headers=h(tok, **kw.pop("headers", {})), **kw)
            cells.append({"check": name, "method": method, "path": path.replace(run_trace, "<A-run>").replace(
                ext_trace, "<A-otlp>").replace(w["id"], "<A-item>").replace(queued, "<A-queued>"),
                "status": r.status_code, "allowed": sorted(allowed), "pass": r.status_code in allowed})

        # --- cross-tenant: every role of B against A's objects (object-level checks -> 404, or 403 if the role
        #     lacks the permission altogether)
        for role in ROLES:
            t = TB[role]
            deny = {403, 404}
            for tid, label in ((run_trace, "run"), (ext_trace, "otlp")):
                cell(f"B.{role} read A {label} trace", "GET", f"/api/traces/{tid}", t, deny)
                cell(f"B.{role} export A {label} trace topology", "GET", f"/api/traces/{tid}/topology", t, deny)
                cell(f"B.{role} read A {label} evaluations", "GET", f"/api/traces/{tid}/evaluations", t, deny)
                cell(f"B.{role} evaluate A {label} trace", "POST", f"/api/traces/{tid}/evaluate", t, deny, json={})
                cell(f"B.{role} replay A {label} trace", "POST", f"/api/traces/{tid}/replay", t, deny,
                     json={"mode": "recorded"})
                cell(f"B.{role} list replays of A {label}", "GET", f"/api/traces/{tid}/replays", t, deny)
                cell(f"B.{role} attribute A {label}", "POST", f"/api/traces/{tid}/attribute", t, deny, json={})
                cell(f"B.{role} annotate A {label}", "POST", f"/api/traces/{tid}/annotations", t, deny,
                     json={"metric": "task_success", "label": "pass", "annotator": "x"})
                cell(f"B.{role} ground truth of A {label}", "GET", f"/api/traces/{tid}/ground-truth", t, deny)
            cell(f"B.{role} read A work item", "GET", f"/api/v2/work/{w['id']}", t, deny)
            cell(f"B.{role} cancel A queued item", "POST", f"/api/v2/work/{queued}/cancel", t, deny)
            cell(f"B.{role} requeue A item", "POST", f"/api/v2/work/{w['id']}/requeue", t, deny | {409, 422},
                 json={"reason": "x"})
            cell(f"B.{role} list A tokens", "GET", f"/api/tenants/{ta}/tokens", t, deny)
            cell(f"B.{role} add member to A", "POST", f"/api/tenants/{ta}/members", t, deny,
                 json={"principal_id": TB[role + ':principal'], "role": "viewer"})
            cell(f"B.{role} revoke A token", "POST", f"/api/tokens/{TA['viewer:token_id']}/revoke", t, deny)
            cell(f"B.{role} rotate A token", "POST", f"/api/tokens/{TA['viewer:token_id']}/rotate", t, deny)
            cell(f"B.{role} OTLP into A trace (accepted request, span rejected)", "POST", "/v1/traces", t,
                 {200, 403}, content=otlp(ext_trace), headers={"content-type": "application/x-protobuf"})
            listed = c.get("/api/traces", params={"limit": 200}, headers=h(t))
            ids = {x["trace_id"] for x in listed.json().get("items", [])} if listed.status_code == 200 else set()
            cells.append({"check": f"B.{role} list contains no A trace", "status": listed.status_code,
                          "pass": not ({run_trace, ext_trace} & ids)})
        # B's OTLP must not have added spans to A's trace
        spans = c.get(f"/api/traces/{ext_trace}", headers=h(TA["viewer"])).json()["spans"]
        cells.append({"check": "A's OTLP trace unchanged by B's injection attempts", "spans": len(spans),
                      "pass": len(spans) == 1})
        # --- privilege boundaries inside A and towards the platform
        for role in ("viewer", "operator", "evaluator", "service_account"):
            t = TA[role]
            cell(f"A.{role} create tenant", "POST", "/api/admin/tenants", t, {403}, json={"id": f"evil-{n}-{role[:3]}"})
            cell(f"A.{role} disable tenant", "POST", f"/api/admin/tenants/{tb}/status", t, {403},
                 params={"status": "disabled"})
            cell(f"A.{role} retention admin", "POST", "/api/admin/retention", t, {403, 422})
            cell(f"A.{role} issue token", "POST", f"/api/tenants/{ta}/tokens", t, {403},
                 json={"principal_id": TA['viewer:principal']})
            cell(f"A.{role} read metrics", "GET", "/metrics", t, {403})
            cell(f"A.{role} read audit log", "GET", "/api/audit-log", t, {403})
        cell("A.viewer re-execute (privileged replay)", "POST", f"/api/traces/{run_trace}/replay", TA["viewer"], {403},
             json={"mode": "reexecute"})
        cell("A.evaluator re-execute (privileged replay)", "POST", f"/api/traces/{run_trace}/replay", TA["evaluator"],
             {403}, json={"mode": "reexecute"})
        cell("A.viewer enqueue work", "POST", "/api/v2/work", TA["viewer"], {403},
             json={"kind": "run_task", "payload": {"request": REQ}})
        cell("A.tenant_admin create tenant (platform right)", "POST", "/api/admin/tenants", TA["tenant_admin"], {403},
             json={"id": f"evil-{n}-ta"})
        cell("A.tenant_admin grant platform_admin", "POST", f"/api/tenants/{ta}/members", TA["tenant_admin"], {403},
             json={"principal_id": TA['viewer:principal'], "role": "platform_admin"})
        cell("unauthenticated trace read", "GET", f"/api/traces/{run_trace}", "x", {401})
        cell("revoked token rejected", "GET", "/api/whoami", TA["viewer"], {200})  # sanity: valid before revoke
        c.post(f"/api/tokens/{TA['viewer:token_id']}/revoke", headers=h(TA["tenant_admin"]))
        cell("revoked token rejected after revoke", "GET", "/api/whoami", TA["viewer"], {401})
    rep = {"tenants": [ta, tb], "cells": cells, "n": len(cells), "failed": [x for x in cells if not x["pass"]]}
    OUT.write_text(json.dumps(rep, indent=1), encoding="utf-8")
    print(f"{len(cells)} cells, {len(rep['failed'])} failed")
    for x in rep["failed"]:
        print("FAIL", x)
    return 1 if rep["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
