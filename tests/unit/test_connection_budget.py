"""D-047: the reference deployment must fit the PostgreSQL connection limit. 4 API processes x 2 engines x (20 + 20)
connections exhausted max_connections=100 under load and requests waited the 30 s pool timeout."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from agent_observability.storage.store import pool_settings

ROOT = Path(__file__).resolve().parents[2]
PG_MAX_CONNECTIONS, PG_RESERVED, ADMIN_HEADROOM = 100, 3, 5


def _default(v) -> int:
    m = re.fullmatch(r"\$\{[A-Z_]+:-(\d+)\}", str(v).strip())
    return int(m.group(1)) if m else int(v)


def _per_process(env: dict) -> int:
    aux = pool_settings(aux=True)
    return _default(env["MAO_DB_POOL_SIZE"]) + _default(env["MAO_DB_MAX_OVERFLOW"]) + aux["pool_size"] + aux["max_overflow"]


def budget(compose: dict) -> int:
    api, worker = compose["services"]["api"], compose["services"]["worker"]
    n_api = _default(api["environment"]["MAO_API_WORKERS"])
    n_worker = int(worker.get("deploy", {}).get("replicas", 1))
    return n_api * _per_process(api["environment"]) + n_worker * _per_process(worker["environment"]) + ADMIN_HEADROOM


def test_reference_compose_fits_postgres_max_connections():
    compose = yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    assert budget(compose) <= PG_MAX_CONNECTIONS - PG_RESERVED, budget(compose)


def test_negative_control_the_d047_configuration_is_rejected():
    compose = yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    for svc in ("api", "worker"):
        compose["services"][svc]["environment"] = {**compose["services"][svc]["environment"],
                                                   "MAO_DB_POOL_SIZE": "20", "MAO_DB_MAX_OVERFLOW": "20"}
    assert budget(compose) > PG_MAX_CONNECTIONS - PG_RESERVED


def test_pool_defaults_are_small_and_bounded(monkeypatch):
    for k in ("MAO_DB_POOL_SIZE", "MAO_DB_MAX_OVERFLOW", "MAO_DB_POOL_TIMEOUT"):
        monkeypatch.delenv(k, raising=False)
    s = pool_settings()
    assert s["pool_size"] + s["max_overflow"] <= 10 and s["pool_timeout"] <= 15


def test_pool_exhaustion_answers_503_with_retry_after(tmp_path, monkeypatch):
    from sqlalchemy.exc import TimeoutError as PoolTimeout

    from agent_observability.security.identity import IdentityStore
    from tests.security.test_v14_security import Env

    env = Env(tmp_path)
    try:
        h = env.h("acme:operator")

        def boom(*a, **k):
            raise PoolTimeout("QueuePool limit reached")

        async def aboom(*a, **k):
            raise PoolTimeout("QueuePool limit reached")

        from agent_observability.storage import store as store_mod

        monkeypatch.setattr(store_mod, "tx_list_traces", boom)  # route path (ADR-003: async route)
        r = env.client.get("/api/traces", headers=h)
        assert r.status_code == 503 and r.headers["retry-after"] == "1"
        monkeypatch.setattr(IdentityStore, "aauthenticate_token", aboom)  # middleware (async authentication) path
        r = env.client.get("/api/traces", headers=h)
        assert r.status_code == 503 and r.json()["error"]["code"] == "overloaded"
    finally:
        env.close()
