"""Regression tests for the isolated review R3 (docs/v2.0/SECURITY_REVIEW.md). Each test reproduces the
reviewer's exploit and asserts it no longer works."""

from __future__ import annotations

import asyncio
import time

import pytest

from agent_observability.queue.store import QueueStore
from agent_observability.storage import schema
from tests.security.test_v14_security import Env, _idp, _jwt


@pytest.fixture()
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.close()


def _platform_principal(env) -> str:
    rows = env.ctx.store.engine.connect().execute(schema.role_bindings.select().where(
        schema.role_bindings.c.role == "platform_admin")).fetchall()
    return rows[0].principal_id


def test_r3_001_rotating_a_platform_admins_tenant_token_gives_no_platform_rights(env):
    pa = _platform_principal(env)
    _, meta = env.idn.issue_token(pa, "acme")  # a platform admin's token scoped to tenant acme
    ta = env.h("acme:tenant_admin")
    listed = [t["id"] for t in env.client.get("/api/tenants/acme/tokens", headers=ta).json()]
    assert meta["id"] in listed
    r = env.client.post(f"/api/tokens/{meta['id']}/rotate", headers=ta)
    if r.status_code == 200:  # allowed only if it carries no more than the caller's rights
        h = {"authorization": f"Bearer {r.json()['token']}"}
        assert env.client.post("/api/admin/tenants", json={"id": "evil1"}, headers=h).status_code in (401, 403)
        beta_trace = env.run("beta:operator")
        assert env.client.get(f"/api/traces/{beta_trace}", headers=h).status_code in (401, 404)
    else:
        assert r.status_code == 403


def test_r3_002_issuing_a_tenant_token_for_a_platform_admin_gives_only_tenant_roles(env):
    pa = _platform_principal(env)
    ta = env.h("acme:tenant_admin")
    assert env.client.post("/api/tenants/acme/members", json={"principal_id": pa, "role": "viewer"},
                           headers=ta).status_code == 200
    r = env.client.post("/api/tenants/acme/tokens", json={"principal_id": pa}, headers=ta)
    assert r.status_code == 200
    h = {"authorization": f"Bearer {r.json()['token']}"}
    who = env.client.get("/api/whoami", headers=h).json()
    assert who["roles"] == ["viewer"] and who["tenant_id"] == "acme"
    beta_trace = env.run("beta:operator")
    assert env.client.get(f"/api/traces/{beta_trace}", headers=h).status_code == 404
    assert env.client.post("/api/admin/tenants", json={"id": "evil2"}, headers=h).status_code == 403


def test_r3_003_v2_queue_cannot_bypass_fault_injection_switch(tmp_path):
    e = Env(tmp_path, allow_fault_injection=False)
    try:
        r = e.client.post("/api/v2/work", json={"kind": "benchmark", "payload": {"split": "dev"}},
                          headers=e.h("acme:operator"))
        assert r.status_code == 403 and r.json()["error"]["code"] == "fault_injection_disabled"
    finally:
        e.close()


def test_r3_003_benchmark_payload_is_validated(env):
    r = env.client.post("/api/v2/work", json={"kind": "benchmark", "payload": {"split": "../../etc", "provider": "x"}},
                        headers=env.h("acme:operator"))
    assert r.status_code == 422


def test_r3_004_foreign_receive_span_cannot_complete_another_tenants_message(env):
    ct = {"content-type": "application/x-protobuf"}
    tr_a, tr_b = "a1" * 16, "b1" * 16
    from tests.integration.test_v15_ingest_sdk import _req

    env.client.post("/v1/traces", headers=env.h("acme:sa", **ct), content=_req([{"trace": tr_a, "span": "11" * 8, "attrs": {
        "mao.span_kind": "message.send", "mao.agent_id": "a", "mao.message_id": "m-x", "mao.receiver_agent_id": "b"}}]))
    env.client.post("/v1/traces", headers=env.h("beta:sa", **ct), content=_req([{"trace": tr_b, "span": "22" * 8, "attrs": {
        "mao.span_kind": "message.receive", "mao.agent_id": "evil", "mao.message_id": "m-x"}}]))
    msg = env.ctx.store.get_messages(tr_a)[0]
    assert msg["receive_span_id"] is None


def test_r3_005_free_text_span_fields_are_redacted_on_ingest(env):
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
    from opentelemetry.proto.trace.v1.trace_pb2 import Status

    secret = "sk-" + "W" * 30
    req = ExportTraceServiceRequest()
    sp = req.resource_spans.add().scope_spans.add().spans.add()
    sp.trace_id, sp.span_id, sp.name = bytes.fromhex("c1" * 16), bytes.fromhex("33" * 8), f"call with {secret}"
    sp.start_time_unix_nano, sp.end_time_unix_nano = 1, 2
    sp.status.code, sp.status.message = Status.STATUS_CODE_ERROR, f"failed for bob@example.com key {secret}"
    env.client.post("/v1/traces", headers=env.h("acme:sa", **{"content-type": "application/x-protobuf"}),
                    content=req.SerializeToString())
    stored = str(env.ctx.store.get_spans("c1" * 16))
    assert secret not in stored and "bob@example.com" not in stored


def test_r3_006_chunked_bodies_are_bounded(env):
    def gen(n):
        chunk = b"x" * 65536
        for _ in range(n):
            yield chunk

    r = env.client.post("/api/v2/work", content=gen(48), headers=env.h("acme:operator",
                                                                         **{"content-type": "application/json"}))
    assert r.status_code == 413  # 3 MiB chunked, no Content-Length
    r = env.client.post("/v1/traces", content=gen(96), headers=env.h("acme:sa", **{"content-type": "application/x-protobuf"}))
    assert r.status_code == 413  # 6 MiB chunked OTLP
    ok = env.client.post("/api/v2/work", content=(c for c in [b'{"kind": "run_task", ', b'"payload": {"request": "x"}}']),
                         headers=env.h("acme:operator", **{"content-type": "application/json"}))
    assert ok.status_code == 200  # small chunked bodies still work (replayed to the app)


def test_r3_007_cancel_of_an_orphaned_running_item_converges(env):
    qs = QueueStore(env.ctx.store)
    it = qs.enqueue("diag.sleep", {})
    qs.claim("dead-worker", lease_s=0.05)
    assert qs.cancel(it["id"], actor="u") == "cancel_requested"
    time.sleep(0.08)
    assert qs.reap()["cancelled"] == 1
    assert qs.get(it["id"])["status"] == "cancelled"


async def test_r3_009_cancelled_call_releases_reservation_and_probe(env):
    from agent_observability.gateway.core import BudgetLedger, CircuitBreaker, ModelGateway, Route

    class Hang:
        name, model, is_mock = "h", "h", True

        async def complete(self, **kw):
            await asyncio.sleep(10)

    led = BudgetLedger(env.ctx.store)
    led.set_limit("t|*", limit_tokens=100_000)
    t = [0.0]
    br = CircuitBreaker(threshold=1, reset_s=1, clock=lambda: t[0])
    br.failure()
    t[0] = 2  # next allow() -> half-open probe
    gw = ModelGateway({"h": Route("h", Hang(), "local", breaker=br)}, "h", budgets=led, budget_scope="t|*")
    task = asyncio.create_task(gw.complete(purpose="p", system="s", user="u"))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert led.get("t|*")["reserved_tokens"] == 0
    assert br.allow()  # probe released: the route is not wedged open


def test_r3_011_oidc_user_of_a_disabled_tenant_is_refused(tmp_path):
    from fastapi.testclient import TestClient

    from agent_observability.api.app import create_app
    from agent_observability.security.oidc import OIDCConfig, OIDCVerifier

    priv, pub = _idp()
    e = Env(tmp_path)
    try:
        e.ctx.oidc_verifier = OIDCVerifier(OIDCConfig("https://idp.test", "mao", "https://idp.test/jwks"),
                                           fetch=lambda kid: pub)
        e.ctx.settings = e.ctx.settings.__class__(**{**e.ctx.settings.__dict__, "auth_mode": "oidc"})
        e.idn.set_tenant_status("acme", "disabled")
        with TestClient(create_app(e.ctx)) as c:
            assert c.get("/api/whoami", headers={"authorization": f"Bearer {_jwt(priv)}"}).status_code == 401
    finally:
        e.close()


def test_r3_012_global_platform_admin_cross_tenant_reads_are_audited(env):
    tid = env.run("acme:operator")
    assert env.client.get(f"/api/traces/{tid}", headers=env.h("platform")).status_code == 200
    rows = env.ctx.store.engine.connect().execute(schema.audit_log.select()).fetchall()
    assert any(r.action.startswith("GET /api/traces/{trace_id}") and (r.detail or {}).get("cross_tenant") == "acme"
               for r in rows)
    env.client.get("/api/tenants/acme/tokens", headers=env.h("acme:tenant_admin"))
    rows = env.ctx.store.engine.connect().execute(schema.audit_log.select()).fetchall()
    assert any((r.detail or {}).get("credential_listing") == "acme" for r in rows)


def test_r3_013_annotation_batch_items_keep_their_traces_tenant(env):
    a, b = env.run("acme:operator"), env.run("beta:operator")
    ph = env.h("platform")
    assert env.client.post("/api/annotation/batches", json={"batch_id": "x", "trace_ids": [a, b]},
                           headers=ph).status_code == 422
    assert env.client.post("/api/annotation/batches", json={"batch_id": "y", "trace_ids": [a]},
                           headers=ph).status_code == 200
    items = env.ctx.store.engine.connect().execute(schema.annotation_items.select()).fetchall()
    assert {i.tenant_id for i in items} == {"acme"}
