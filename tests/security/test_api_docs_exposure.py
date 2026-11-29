"""D-056: /docs, /redoc and /openapi.json were served without authentication in production (they are outside the
/api, /v1 and /metrics prefixes the security middleware guards), disclosing the whole API surface."""

from __future__ import annotations

from fastapi.testclient import TestClient

from agent_observability.api.app import create_app
from agent_observability.config import Settings
from agent_observability.context import build_context


def _client(tmp_path, **kw):
    ctx = build_context(Settings(db_url=f"sqlite:///{(tmp_path / 'a.db').as_posix()}",
                                 ground_truth_db_url=f"sqlite:///{(tmp_path / 'g.db').as_posix()}",
                                 inprocess_worker=False, **kw))
    return TestClient(create_app(ctx))


def test_docs_and_schema_are_not_served_when_disabled(tmp_path):
    with _client(tmp_path, expose_api_docs=False) as c:
        for path in ("/openapi.json", "/docs", "/redoc"):
            r = c.get(path)
            assert '"openapi"' not in r.text and "swagger-ui" not in r.text.lower() and "redoc" not in r.text.lower(), path


def test_docs_are_available_in_development(tmp_path):
    with _client(tmp_path, expose_api_docs=True) as c:
        assert c.get("/openapi.json").json()["openapi"].startswith("3.")


def test_production_default_is_off(monkeypatch):
    monkeypatch.setenv("MAO_ENV", "production")
    monkeypatch.delenv("MAO_EXPOSE_API_DOCS", raising=False)
    assert Settings.from_env().expose_api_docs is False
    monkeypatch.setenv("MAO_EXPOSE_API_DOCS", "1")
    assert Settings.from_env().expose_api_docs is True
