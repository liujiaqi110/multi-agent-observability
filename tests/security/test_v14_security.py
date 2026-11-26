"""v1.4 negative security tests: authentication, tenant isolation (IDOR/BOLA), lists/aggregates, OTLP, tokens,
role escalation, permission matrix, malicious input, secret leakage, audit, OIDC, async propagation."""

from __future__ import annotations

import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from agent_observability.api.app import create_app
from agent_observability.config import Settings
from agent_observability.context import build_context
from agent_observability.security.identity import IdentityStore
from agent_observability.security.oidc import OIDCConfig, OIDCVerifier
from agent_observability.storage import schema

REQ = "Plan a 3-day trip from Shanghai to Kyoto for 2 travelers with a total budget of 3000 USD. Interests: food."


class Env:
    def __init__(self, tmp_path, **overrides):
        s = Settings(db_url=f"sqlite:///{(tmp_path / 'sec.db').as_posix()}",
                     ground_truth_db_url=f"sqlite:///{(tmp_path / 'gt.db').as_posix()}", auth_mode="token",
                     inprocess_worker=False, **overrides)
        self.ctx = build_context(s)
        self.idn = IdentityStore(self.ctx.store)
        self.tok: dict[str, str] = {}
        self.pid: dict[str, str] = {}
        for t in ("acme", "beta"):
            self.idn.create_tenant(t)
        pa = self.idn.create_principal("user", "root", issuer="https://idp.test", subject="root")
        self.idn.bind(pa["id"], "*", "platform_admin", None)
        self.tok["platform"] = self.idn.issue_token(pa["id"], "*")[0]
        for t in ("acme", "beta"):
            for role in ("tenant_admin", "operator", "evaluator", "viewer"):
                u = self.idn.create_principal("user", f"{t}-{role}", issuer="https://idp.test", subject=f"{t}-{role}")
                self.idn.bind(u["id"], t, role, None)
                self.pid[f"{t}:{role}"] = u["id"]
                self.tok[f"{t}:{role}"] = self.idn.issue_token(u["id"], t)[0]
            sa = self.idn.create_principal("service_account", f"{t}-ingest", home_tenant_id=t)
            self.idn.bind(sa["id"], t, "service_account", None)
            self.pid[f"{t}:sa"] = sa["id"]
            self.tok[f"{t}:sa"] = self.idn.issue_token(sa["id"], t)[0]
        self.client = TestClient(create_app(self.ctx))
        self.client.__enter__()

    def h(self, who: str, **extra) -> dict[str, str]:
        return {"authorization": f"Bearer {self.tok[who]}", **extra}

    def run(self, who: str) -> str:
        r = self.client.post("/api/runs", json={"request": REQ}, headers=self.h(who))
        assert r.status_code == 200, r.text
        return r.json()["trace_id"]

    def close(self):
        self.client.__exit__(None, None, None)


@pytest.fixture()
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.close()


def test_every_api_route_requires_authentication(env):
    probes = {"/api/health", "/api/ready"}
    routes = [r for r in env.client.app.routes if getattr(r, "path", "").startswith(("/api/", "/v1/"))]
    assert len(routes) > 40
    for r in routes:
        if r.path in probes:
            continue
        path = r.path.replace("{trace_id}", "x").replace("{item_id}", "x").replace("{run_id}", "x") \
            .replace("{job_id}", "x").replace("{token_id}", "x").replace("{tenant_id}", "acme") \
            .replace("{split}", "dev").replace("{metric}", "m")
        for m in r.methods - {"HEAD", "OPTIONS"}:
            for hdr in ({}, {"authorization": "Bearer mao_0123456789abcdef_forged"}, {"authorization": "Bearer x.y.z"}):
                resp = env.client.request(m, path, headers=hdr)
                assert resp.status_code == 401, (m, path, hdr, resp.status_code)


def test_cross_tenant_object_access_is_404_everywhere(env):
    tid = env.run("acme:operator")
    attacker = env.h("beta:tenant_admin")
    checks = [("GET", f"/api/traces/{tid}", None), ("GET", f"/api/traces/{tid}/topology", None),
              ("POST", f"/api/traces/{tid}/evaluate", {}), ("GET", f"/api/traces/{tid}/evaluations", None),
              ("POST", f"/api/traces/{tid}/annotations", {"metric": "m", "label": "pass", "annotator": "x"}),
              ("POST", f"/api/traces/{tid}/attribute", {"method": "graph"}),
              ("GET", f"/api/traces/{tid}/attributions", None), ("GET", f"/api/traces/{tid}/replay/events", None),
              ("POST", f"/api/traces/{tid}/replay", {"mode": "recorded"}),
              ("POST", f"/api/traces/{tid}/replay", {"mode": "reexecute"}),
              ("POST", f"/api/traces/{tid}/counterfactual", {"span_id": "x"}),
              ("GET", f"/api/traces/{tid}/replays", None), ("GET", f"/api/stats?trace_id={tid}", None)]
    for m, path, body in checks:
        r = env.client.request(m, path, json=body, headers=attacker)
        assert r.status_code == 404, (m, path, r.status_code, r.text[:200])
    # the owner reaches the same objects
    assert env.client.get(f"/api/traces/{tid}", headers=env.h("acme:viewer")).status_code == 200
    # platform admin can, and the cross-tenant read is audited when acting inside another tenant
    assert env.client.get(f"/api/traces/{tid}", headers=env.h("platform", **{"x-mao-tenant": "beta"})).status_code == 200
    rows = env.ctx.store.engine.connect().execute(schema.audit_log.select()).fetchall()
    assert any((r.detail or {}).get("cross_tenant") == "acme" for r in rows)


def test_lists_and_aggregates_are_tenant_scoped(env):
    a = env.run("acme:operator")
    b = env.run("beta:operator")
    la = env.client.get("/api/traces", headers=env.h("acme:viewer")).json()
    lb = env.client.get("/api/traces", headers=env.h("beta:viewer")).json()
    assert {x["trace_id"] for x in la["items"]} == {a} and la["total"] == 1
    assert {x["trace_id"] for x in lb["items"]} == {b} and lb["total"] == 1
    sa = env.client.get("/api/stats", headers=env.h("acme:viewer")).json()
    assert sum(r["span_count"] for r in sa["per_agent"]) == len(env.ctx.store.get_spans(a))
    assert len(env.client.get("/api/traces", headers=env.h("platform")).json()["items"]) == 2
    assert env.client.get("/api/whoami", headers=env.h("beta:viewer")).json()["traces_in_scope"] == 1
    # SQL-ish garbage in filters is just a value
    r = env.client.get("/api/traces", params={"status": "' OR 1=1 --"}, headers=env.h("acme:viewer"))
    assert r.status_code == 200 and r.json()["items"] == []


def test_work_queue_isolation_and_key_namespacing(env):
    a = env.client.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": REQ}, "idempotency_key": "k"},
                        headers=env.h("acme:operator")).json()
    b = env.client.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": REQ}, "idempotency_key": "k"},
                        headers=env.h("beta:operator")).json()
    assert a["id"] != b["id"] and not b["deduplicated"]  # same key, different tenants: independent items
    other = env.h("beta:tenant_admin")
    assert env.client.get(f"/api/v2/work/{a['id']}", headers=other).status_code == 404
    assert env.client.post(f"/api/v2/work/{a['id']}/cancel", headers=other).status_code == 404
    assert env.client.post(f"/api/v2/work/{a['id']}/requeue", json={"actor": "x", "reason": "y"},
                           headers=other).status_code == 404
    assert env.client.get(f"/api/jobs/{a['id']}", headers=other).status_code == 404
    ids = [x["id"] for x in env.client.get("/api/v2/work", headers=other).json()["items"]]
    assert ids == [b["id"]]
    assert env.client.get("/api/v2/work", params={"after": "zz:1"}, headers=other).status_code == 422
    # a project of another tenant cannot be referenced
    prj = env.idn.create_project("acme", "p1")
    r = env.client.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": REQ, "project_id": prj["id"]}},
                        headers=env.h("beta:operator"))
    assert r.status_code == 422


async def test_async_worker_propagates_tenant(env):
    import asyncio

    from agent_observability.queue.handlers import make_handlers
    from agent_observability.queue.store import QueueStore
    from agent_observability.queue.worker import Worker

    item = env.client.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": REQ}},
                           headers=env.h("beta:operator")).json()
    w = Worker(QueueStore(env.ctx.store), make_handlers(env.ctx), worker_id="t", poll_s=0.02, heartbeat_s=0.1)
    stop = asyncio.Event()
    t = asyncio.create_task(w.run(stop))
    for _ in range(100):
        await asyncio.sleep(0.05)
        if env.ctx.store.engine.connect().execute(schema.work_items.select().where(
                schema.work_items.c.id == item["id"])).first().status == "succeeded":
            break
    stop.set()
    await t
    res = env.client.get(f"/api/v2/work/{item['id']}", headers=env.h("beta:viewer")).json()["result"]
    assert env.ctx.store.get_trace(res["trace_id"])["tenant_id"] == "beta"
    assert env.client.get(f"/api/traces/{res['trace_id']}", headers=env.h("acme:tenant_admin")).status_code == 404


def _otlp(trace_hex: str, span_hex: str, name: str = "x") -> bytes:
    req = ExportTraceServiceRequest()
    sp = req.resource_spans.add().scope_spans.add().spans.add()
    sp.trace_id, sp.span_id, sp.name = bytes.fromhex(trace_hex), bytes.fromhex(span_hex), name
    sp.start_time_unix_nano, sp.end_time_unix_nano = time.time_ns(), time.time_ns() + 1000
    return req.SerializeToString()


def test_otlp_is_bound_to_the_token_tenant_and_rejects_cross_tenant_injection(env):
    ct = {"content-type": "application/x-protobuf"}
    victim = env.run("acme:operator")
    victim_span = env.ctx.store.get_spans(victim)[0]["span_id"]
    n_before = len(env.ctx.store.get_spans(victim))
    r = env.client.post("/v1/traces", content=_otlp(victim, "aa" * 8), headers=env.h("beta:sa", **ct))
    assert r.status_code == 200 and r.headers["x-mao-rejected"] == "1" and r.headers["x-mao-ingested"] == "0"
    assert len(env.ctx.store.get_spans(victim)) == n_before  # nothing injected into acme's trace
    r = env.client.post("/v1/traces", content=_otlp("bb" * 16, victim_span), headers=env.h("beta:sa", **ct))
    assert r.headers["x-mao-rejected"] == "1"  # span id collision with another tenant's span
    r = env.client.post("/v1/traces", content=_otlp("cc" * 16, "dd" * 8), headers=env.h("beta:sa", **ct))
    assert r.headers["x-mao-ingested"] == "1"
    assert env.ctx.store.get_trace("cc" * 16)["tenant_id"] == "beta"
    assert env.client.post("/v1/traces", content=_otlp("ee" * 16, "ff" * 8),
                           headers=env.h("acme:viewer", **ct)).status_code == 403
    assert env.client.post("/v1/traces", content=b"\x00garbage", headers=env.h("beta:sa", **ct)).status_code == 400


def test_token_lifecycle_revocation_expiry_scope_rotation(env):
    pid = env.pid["acme:operator"]
    raw, meta = env.idn.issue_token(pid, "acme", scopes=["trace:read"])
    h = {"authorization": f"Bearer {raw}"}
    assert env.client.get("/api/traces", headers=h).status_code == 200
    assert env.client.post("/api/runs", json={"request": REQ}, headers=h).status_code == 403  # scope-limited
    # plaintext secret is never stored; listing shows no hash
    blob = json.dumps([dict(r._mapping) for r in env.ctx.store.engine.connect().execute(schema.api_tokens.select())],
                      default=str)
    assert raw.split("_", 2)[2] not in blob
    listed = env.client.get("/api/tenants/acme/tokens", headers=env.h("acme:tenant_admin")).json()
    assert listed and all("secret_hash" not in t for t in listed)
    rot = env.client.post(f"/api/tokens/{meta['id']}/rotate", headers=h).json()
    assert env.client.get("/api/traces", headers=h).status_code == 401  # old token revoked by rotation
    h2 = {"authorization": f"Bearer {rot['token']}"}
    assert env.client.get("/api/traces", headers=h2).status_code == 200
    assert env.client.post(f"/api/tokens/{rot['token_meta']['id']}/revoke", headers=h2).status_code == 200
    assert env.client.get("/api/traces", headers=h2).status_code == 401
    short, _ = env.idn.issue_token(pid, "acme", ttl_s=0.2)
    time.sleep(0.3)
    assert env.client.get("/api/traces", headers={"authorization": f"Bearer {short}"}).status_code == 401
    # another tenant's admin can neither revoke nor rotate acme tokens
    _, m2 = env.idn.issue_token(pid, "acme")
    assert env.client.post(f"/api/tokens/{m2['id']}/revoke", headers=env.h("beta:tenant_admin")).status_code == 404
    # disabled principal / disabled tenant
    env.idn.disable_principal(env.pid["acme:viewer"])
    assert env.client.get("/api/traces", headers=env.h("acme:viewer")).status_code == 401
    env.client.post("/api/admin/tenants/beta/status", params={"status": "disabled"}, headers=env.h("platform"))
    assert env.client.get("/api/traces", headers=env.h("beta:operator")).status_code == 401


def test_no_role_escalation(env):
    ta = env.h("acme:tenant_admin")
    root_id = next(p for p in env.pid.values())  # any acme principal
    assert env.client.post("/api/tenants/acme/members", json={"principal_id": root_id, "role": "platform_admin"},
                           headers=ta).status_code == 403
    assert env.client.post("/api/tenants/beta/members", json={"principal_id": env.pid["acme:viewer"], "role": "viewer"},
                           headers=ta).status_code == 404
    assert env.client.post("/api/tenants/acme/members", json={"principal_id": env.pid["acme:viewer"],
                                                               "role": "tenant_admin"},
                           headers=env.h("acme:operator")).status_code == 403  # operator lacks member:manage
    assert env.client.post("/api/tenants/acme/members", json={"principal_id": env.pid["beta:sa"], "role": "viewer"},
                           headers=ta).status_code == 404  # service accounts stay in their tenant
    assert env.client.post("/api/admin/tenants", json={"id": "evil"}, headers=ta).status_code == 403
    # token for a principal with more permissions than the issuer, or scopes beyond the issuer
    env.idn.bind(env.pid["acme:operator"], "acme", "tenant_admin", None)
    op_tok = env.idn.issue_token(env.pid["acme:operator"], "acme", scopes=["token:manage", "trace:read"])[0]
    oh = {"authorization": f"Bearer {op_tok}"}
    assert env.client.post("/api/tenants/acme/tokens", json={"principal_id": env.pid["acme:tenant_admin"]},
                           headers=oh).status_code == 403
    assert env.client.post("/api/tenants/acme/tokens", json={"principal_id": env.pid["acme:viewer"],
                                                              "scopes": ["replay:reexecute"]},
                           headers=ta).status_code == 200
    assert env.client.post("/api/tenants/acme/tokens", json={"principal_id": env.pid["acme:viewer"],
                                                              "scopes": ["tenant:manage"]},
                           headers=ta).status_code == 403
    # subset rule: a granter with member:manage but a narrow token scope cannot grant a broader role
    narrow = env.idn.issue_token(env.pid["acme:tenant_admin"], "acme", scopes=["member:manage", "trace:read"])[0]
    assert env.client.post("/api/tenants/acme/members", json={"principal_id": env.pid["acme:viewer"],
                                                               "role": "operator"},
                           headers={"authorization": f"Bearer {narrow}"}).status_code == 403
    # legitimate grant works and is audited
    assert env.client.post("/api/tenants/acme/members", json={"principal_id": env.pid["acme:viewer"],
                                                               "role": "evaluator"}, headers=ta).status_code == 200
    log = env.client.get("/api/audit-log", headers=ta).json()["items"]
    assert any(r["action"].startswith("POST /api/tenants/{tenant_id}/members") and r["result"] == "allow" for r in log)
    assert any(r["result"] == "deny" for r in log)


def test_permission_matrix_spot_checks(env):
    tid = env.run("acme:operator")
    v, ev, op = env.h("acme:viewer"), env.h("acme:evaluator"), env.h("acme:operator")
    assert env.client.post("/api/runs", json={"request": REQ}, headers=v).status_code == 403
    assert env.client.post(f"/api/traces/{tid}/evaluate", json={}, headers=v).status_code == 403
    assert env.client.post(f"/api/traces/{tid}/evaluate", json={}, headers=ev).status_code == 200
    assert env.client.post(f"/api/traces/{tid}/replay", json={"mode": "reexecute"}, headers=op).status_code == 403
    assert env.client.post(f"/api/traces/{tid}/replay", json={"mode": "recorded"}, headers=ev).status_code == 200
    assert env.client.post(f"/api/traces/{tid}/counterfactual", json={"span_id": "x"}, headers=ev).status_code == 403
    assert env.client.get(f"/api/traces/{tid}/ground-truth", headers=env.h("acme:tenant_admin")).status_code == 403
    assert env.client.get(f"/api/traces/{tid}/ground-truth", headers=env.h("platform")).status_code == 403  # flag off
    assert env.client.get("/api/audit-log", headers=op).status_code == 403
    assert env.client.post("/api/admin/retention", params={"older_than_days": 0, "mode": "delete"},
                           headers=op).status_code == 403
    att = env.client.post(f"/api/traces/{tid}/attribute", json={"method": "graph"}, headers=ev).json()
    assert att["experimental"] is True
    assert env.client.get("/api/calibration/x", headers=env.h("acme:tenant_admin")).status_code == 403


def test_retention_is_tenant_scoped(env):
    a = env.run("acme:operator")
    b = env.run("beta:operator")
    r = env.client.post("/api/admin/retention", params={"older_than_days": 0, "mode": "delete"},
                        headers=env.h("acme:tenant_admin")).json()
    assert r["traces"] == 1
    assert env.ctx.store.get_trace(a) is None and env.ctx.store.get_trace(b) is not None


def test_fault_injection_can_be_disabled(tmp_path):
    e = Env(tmp_path, allow_fault_injection=False)
    try:
        r = e.client.post("/api/runs", json={"request": REQ, "faults": [{"fault_type": "tool_error",
                                                                         "target_agent": "researcher",
                                                                         "target": "search_hotels"}]},
                          headers=e.h("acme:operator"))
        assert r.status_code == 403
        assert e.client.post("/api/benchmarks", json={"split": "dev"}, headers=e.h("acme:operator")).status_code == 403
        assert e.client.post("/api/runs", json={"request": REQ}, headers=e.h("acme:operator")).status_code == 200
    finally:
        e.close()


def test_malicious_input_and_secret_leakage(env):
    secret = "sk-" + "A" * 30
    xss = "<script>alert(1)</script>"
    r = env.client.post("/api/runs", json={"request": f"{REQ} {xss} my key is {secret} and Bearer {'z' * 24}"},
                        headers=env.h("acme:operator"))
    tid = r.json()["trace_id"]
    full = env.client.get(f"/api/traces/{tid}", headers=env.h("acme:viewer"))
    assert full.headers["content-type"].startswith("application/json")  # never rendered as HTML by the API
    assert secret not in full.text and "z" * 24 not in full.text
    audit = json.dumps([dict(x._mapping) for x in env.ctx.store.engine.connect().execute(schema.audit_log.select())],
                       default=str)
    for t in env.tok.values():
        assert t not in audit and t.split("_", 2)[2] not in audit
    deep = '{"kind": "run_task", "payload": ' + '{"a": ' * 3000 + "null" + "}" * 3000 + "}"
    r = env.client.post("/api/v2/work", content=deep,
                        headers=env.h("acme:operator", **{"content-type": "application/json"}))
    assert r.status_code in (400, 413, 422)  # rejected, never a 500
    assert env.client.post("/api/v2/work", content=b"x" * 2_000_000, headers=env.h(
        "acme:operator", **{"content-type": "application/json"})).status_code == 413
    assert env.client.post("/api/admin/tenants", json={"id": "../etc"}, headers=env.h("platform")).status_code == 422


def test_audit_log_is_append_only_and_tenant_scoped(env):
    env.run("acme:operator")
    env.run("beta:operator")
    a = env.client.get("/api/audit-log", headers=env.h("acme:tenant_admin")).json()["items"]
    assert a and all(r["tenant_id"] == "acme" for r in a)
    assert any(r["action"] == "POST /api/runs" and r["actor_id"] == env.pid["acme:operator"] for r in a)
    for m in ("DELETE", "PUT", "PATCH"):
        assert env.client.request(m, "/api/audit-log", headers=env.h("platform")).status_code in (404, 405)
    assert len(env.client.get("/api/audit-log", headers=env.h("platform")).json()["items"]) > len(a)


# ------------------------------------------------------------------------------- OIDC
def _idp():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key, key.public_key()


def _jwt(key, **claims):
    now = int(time.time())
    base = {"iss": "https://idp.test", "aud": "mao", "sub": "acme-viewer", "iat": now, "exp": now + 300}
    base.update(claims)
    return jwt.encode({k: v for k, v in base.items() if v is not None}, key, algorithm="RS256", headers={"kid": "k1"})


def test_oidc_validation(tmp_path):
    priv, pub = _idp()
    e = Env(tmp_path)
    try:
        e.ctx.oidc_verifier = OIDCVerifier(OIDCConfig("https://idp.test", "mao", "https://idp.test/jwks"),
                                           fetch=lambda kid: pub)
        e.ctx.settings = e.ctx.settings.__class__(**{**e.ctx.settings.__dict__, "auth_mode": "oidc"})
        c = TestClient(create_app(e.ctx))
        with c:
            ok = c.get("/api/whoami", headers={"authorization": f"Bearer {_jwt(priv)}"})
            assert ok.status_code == 200 and ok.json()["tenant_id"] == "acme"
            for bad in (_jwt(priv, aud="other"), _jwt(priv, iss="https://evil"), _jwt(priv, exp=int(time.time()) - 600),
                        _jwt(priv, sub="nobody"), _jwt(priv, exp=None)):
                assert c.get("/api/whoami", headers={"authorization": f"Bearer {bad}"}).status_code == 401
            none_alg = jwt.encode({"iss": "https://idp.test", "aud": "mao", "sub": "acme-viewer", "iat": 1,
                                   "exp": int(time.time()) + 60}, key=None, algorithm="none")
            assert c.get("/api/whoami", headers={"authorization": f"Bearer {none_alg}"}).status_code == 401
            other_key, _ = _idp()
            assert c.get("/api/whoami", headers={"authorization": f"Bearer {_jwt(other_key)}"}).status_code == 401
            # a token cannot choose a tenant the user is not bound to
            assert c.get("/api/whoami", headers={"authorization": f"Bearer {_jwt(priv)}",
                                                 "x-mao-tenant": "beta"}).status_code == 401
            # multi-tenant user must select one of its tenants
            e.idn.bind(e.pid["acme:viewer"], "beta", "viewer", None)
            assert c.get("/api/whoami", headers={"authorization": f"Bearer {_jwt(priv)}"}).status_code == 401
            sel = c.get("/api/whoami", headers={"authorization": f"Bearer {_jwt(priv)}", "x-mao-tenant": "beta"})
            assert sel.status_code == 200 and sel.json()["tenant_id"] == "beta"
    finally:
        e.close()


def test_side_effect_keys_are_namespaced_per_tenant(env):
    from agent_observability.tools.executor import ToolExecutor

    a = ToolExecutor(env.ctx.tel, env.ctx.store, tenant_id="acme")
    b = ToolExecutor(env.ctx.tel, env.ctx.store, tenant_id="beta")
    ra = a._send_notification("t", "x", "m1", "same-key")
    rb = b._send_notification("t", "x", "m2", "same-key")  # different message, same raw key: no conflict, no reuse
    assert ra["notification_id"] != rb["notification_id"] and not rb["deduplicated"]
