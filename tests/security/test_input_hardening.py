"""D-057 (OWASP ZAP API scan): NUL bytes reached PostgreSQL and came back as 500; security headers were missing."""

from __future__ import annotations

import pytest

from tests.security.test_v14_security import Env


@pytest.fixture()
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.close()


def test_nul_in_query_path_and_json_body_is_a_400(env):
    h = env.h("acme:operator")
    assert env.client.get("/api/traces?status=%00", headers=h).status_code == 400
    assert env.client.get("/api/traces?status=a%00b", headers=h).status_code == 400
    assert env.client.get("/api/traces/ab%00cd", headers=h).status_code == 400
    r = env.client.post("/api/v2/work", content=b'{"kind": "run_task", "payload": {"request": "a\\u0000b"}}',
                        headers={**h, "content-type": "application/json"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_input"
    r = env.client.post("/api/v2/work", content=b'{"kind": "run_task", "payload": {"request": "a\\U0000b"}}',
                        headers={**h, "content-type": "application/json"})
    assert r.status_code == 400  # JSON escapes are case-insensitive


def test_clean_requests_still_work_and_chunked_json_is_replayed(env):
    h = env.h("acme:operator")
    assert env.client.get("/api/traces?status=completed", headers=h).status_code == 200
    ok = env.client.post("/api/v2/work", content=(c for c in [b'{"kind": "run_task", ', b'"payload": {"request": "x"}}']),
                         headers={**h, "content-type": "application/json"})
    assert ok.status_code == 200
    assert env.client.post("/api/v2/work", json={"kind": "run_task", "payload": {"request": "Plan a trip é"}},
                           headers=h).status_code == 200  # non-ASCII is fine, only NUL is refused


def test_security_headers_on_api_responses(env):
    r = env.client.get("/api/whoami", headers=env.h("acme:viewer"))
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cross-origin-resource-policy"] == "same-origin"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cache-control"] == "no-store"
    assert env.client.get("/api/health").headers["x-content-type-options"] == "nosniff"
    assert env.client.get("/api/traces").headers["x-content-type-options"] == "nosniff"  # also on 401


async def test_d061_body_crossing_the_limit_in_its_last_chunk_does_not_hang():
    """D-061 (found by the R3-006 mutation run): the replayed body claimed more_body=True whenever the size limit was
    crossed, so the application waited forever when the crossing chunk was the last one."""
    import asyncio

    from agent_observability.api.hardening import HardeningMiddleware

    received = []

    async def app(scope, receive, send):
        while True:
            msg = await receive()
            received.append(msg.get("body", b""))
            if not msg.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    msgs = [{"type": "http.request", "body": b"{" + b"x" * 30, "more_body": True},
            {"type": "http.request", "body": b"y" * 30 + b"}", "more_body": False}]

    async def receive():
        return msgs.pop(0)

    sent = []

    async def send(m):
        sent.append(m)

    scope = {"type": "http", "method": "POST", "path": "/api/x", "headers": [(b"content-type", b"application/json")],
             "query_string": b""}
    await asyncio.wait_for(HardeningMiddleware(app, json_limit=40)(scope, receive, send), timeout=2)
    assert b"".join(received) == b"{" + b"x" * 30 + b"y" * 30 + b"}" and sent[0]["status"] == 200
