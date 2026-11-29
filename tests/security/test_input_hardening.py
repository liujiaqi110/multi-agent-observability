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
