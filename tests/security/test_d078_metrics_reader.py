"""D-078: least privilege for metric scrapers. Before, only platform_admin had metrics:read, so Prometheus needed a full
platform-admin token. A metrics_reader token reads /metrics and NOTHING else; only a platform admin can create one;
it cannot be bound in a tenant; tenant admins cannot grant it."""

from __future__ import annotations

import pytest

from agent_observability.security.identity import IdentityError
from agent_observability.security.rbac import TENANT_ROLES, Principal, can_grant
from tests.security.test_v14_security import Env


@pytest.fixture()
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.close()


def _metrics_token(env) -> dict[str, str]:
    pr = env.idn.create_principal("service_account", "prometheus")
    env.idn.bind(pr["id"], "*", "metrics_reader", created_by="test")
    raw, _ = env.idn.issue_token(pr["id"], "*", scopes=["metrics:read"])
    return {"authorization": f"Bearer {raw}"}


def test_metrics_reader_reads_metrics_and_nothing_else(env):
    h = _metrics_token(env)
    assert env.client.get("/metrics", headers=h).status_code == 200
    assert env.client.get("/metrics").status_code == 401  # never anonymous
    trace = env.run("acme:operator")
    for method, path, body in (("GET", "/api/traces", None), ("GET", f"/api/traces/{trace}", None),
                               ("POST", "/api/v2/work", {"kind": "run_task", "payload": {}}),
                               ("POST", "/api/admin/tenants", {"id": "evil"}),
                               ("GET", "/api/tenants/acme/tokens", None), ("GET", "/api/audit", None)):
        r = env.client.request(method, path, json=body, headers=h)
        assert r.status_code in (403, 404), (method, path, r.status_code)


def test_metrics_reader_is_platform_only_and_not_grantable_by_tenant_admins():
    assert "metrics_reader" not in TENANT_ROLES
    tadmin = Principal("u", "user", "acme", {"tenant_admin"})
    assert not can_grant(tadmin, "metrics_reader", "acme")
    assert not can_grant(tadmin, "metrics_reader", "*")
    padmin = Principal("p", "user", "*", {"platform_admin"})
    assert can_grant(padmin, "metrics_reader", "*")
    assert not can_grant(padmin, "metrics_reader", "acme")


def test_metrics_reader_cannot_be_bound_inside_a_tenant(env):
    pr = env.idn.create_principal("service_account", "p2")
    with pytest.raises(IdentityError):
        env.idn.bind(pr["id"], "acme", "metrics_reader", created_by="test")


def test_metrics_reader_is_not_a_platform_admin():
    p = Principal("p", "service_account", "*", {"metrics_reader"}, scopes={"metrics:read"})
    assert not p.is_platform_admin and not p.owns("acme") and p.permissions == {"metrics:read"}
