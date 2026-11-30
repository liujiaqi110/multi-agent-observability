"""D-080: /metrics must stay scrapeable while the database is down, otherwise MaoDatabaseDown (mao_db_up == 0) can
never fire. With MAO_METRICS_TOKEN_SHA256 set, the scraper token is checked in memory (constant time) and grants
metrics:read on /metrics ONLY; every other path still requires a database-backed token."""

from __future__ import annotations

import hashlib
import secrets

import pytest

from agent_observability.security import identity as I
from tests.security.test_v14_security import Env

TOKEN = "mao_scrape_" + secrets.token_urlsafe(24)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("MAO_METRICS_TOKEN_SHA256", hashlib.sha256(TOKEN.encode()).hexdigest())
    e = Env(tmp_path)
    yield e
    e.close()


def test_scraper_token_reads_metrics_even_when_token_lookup_db_is_down(env, monkeypatch):
    h = {"authorization": f"Bearer {TOKEN}"}
    assert env.client.get("/metrics", headers=h).status_code == 200

    async def db_down(*a, **k):
        raise ConnectionError("database unreachable")

    monkeypatch.setattr(I.IdentityStore, "aauthenticate_token", db_down)
    r = env.client.get("/metrics", headers=h)
    assert r.status_code == 200 and "mao_db_up" in r.text  # still scrapeable: the DB-down alert can fire


def test_scraper_token_grants_nothing_but_metrics(env):
    h = {"authorization": f"Bearer {TOKEN}"}
    for method, path in (("GET", "/api/traces"), ("GET", "/api/whoami"), ("POST", "/api/admin/tenants"),
                         ("GET", "/api/audit")):
        assert env.client.request(method, path, headers=h, json={}).status_code == 401, path


def test_wrong_or_missing_scraper_token_is_rejected(env):
    assert env.client.get("/metrics", headers={"authorization": "Bearer nope"}).status_code == 401
    assert env.client.get("/metrics").status_code == 401


def test_malformed_hash_refuses_to_start(tmp_path, monkeypatch):
    monkeypatch.setenv("MAO_METRICS_TOKEN_SHA256", "abc")
    with pytest.raises(RuntimeError):
        Env(tmp_path)
