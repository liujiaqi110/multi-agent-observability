"""v1.6 operational artefacts: alert rules reference real metrics and existing runbook anchors; /metrics has no
high-cardinality labels and is permission-gated; deployment YAMLs parse."""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from agent_observability.api.app import create_app
from agent_observability.config import Settings
from agent_observability.context import build_context
from agent_observability.security.identity import IdentityStore

ROOT = Path(__file__).resolve().parents[2]


def _defined_metrics() -> set[str]:
    src = (ROOT / "src/agent_observability/observability/metrics.py").read_text(encoding="utf-8")
    names = set(re.findall(r'(?:Counter|Gauge|Histogram)\(\s*"([a-z_]+)"', src))
    return names | {n + suf for n in names for suf in ("_bucket", "_count", "_sum")}


def test_alert_rules_are_complete_and_consistent():
    rules = yaml.safe_load((ROOT / "deploy/monitoring/alert_rules.yml").read_text(encoding="utf-8"))
    runbook = (ROOT / "docs/v1.6/runbooks.md").read_text(encoding="utf-8")
    anchors = {re.sub(r"[^a-z0-9-]", "", h.strip().lower().replace(" ", "-")) for h in re.findall(r"^## (.+)$", runbook, re.M)}
    metrics = _defined_metrics()
    n = 0
    for g in rules["groups"]:
        for r in g["rules"]:
            n += 1
            assert {"alert", "expr", "for", "labels", "annotations"} <= set(r), r
            assert r["labels"]["severity"] in ("page", "ticket") and r["labels"]["owner"]
            anchor = r["annotations"]["runbook"].split("#")[1]
            assert anchor in anchors, (r["alert"], anchor)
            used = set(re.findall(r"\b(mao_[a-z_]+)", r["expr"]))
            if not used:  # D-080: Prometheus' own scrape-health series, restricted to the platform's job
                assert re.fullmatch(r'(up\{job="mao-api"\} == 0|absent\(up\{job="mao-api"\}\) == 1)', r["expr"]), (
                    r["alert"], r["expr"])  # D-081: also "no target at all"
                continue
            assert used <= metrics, (r["alert"], used - metrics)
            assert not re.search(r"tenant|trace_id|user|token", r["expr"])
    assert n >= 8


def test_metrics_endpoint_is_gated_and_low_cardinality(tmp_path):
    ctx = build_context(Settings(db_url=f"sqlite:///{(tmp_path / 'm.db').as_posix()}",
                                 ground_truth_db_url=f"sqlite:///{(tmp_path / 'g.db').as_posix()}", auth_mode="token",
                                 inprocess_worker=False))
    idn = IdentityStore(ctx.store)
    idn.create_tenant("acme")
    admin = idn.create_principal("user", "root", issuer="i", subject="root")
    idn.bind(admin["id"], "*", "platform_admin", None)
    op = idn.create_principal("service_account", "op", home_tenant_id="acme")
    idn.bind(op["id"], "acme", "operator", None)
    ta, to = idn.issue_token(admin["id"], "*")[0], idn.issue_token(op["id"], "acme")[0]
    with TestClient(create_app(ctx)) as c:
        ids = []
        for _ in range(5):
            r = c.post("/api/runs", json={"request": "Plan a 2-day trip from Shanghai to Kyoto for 1 traveler with a "
                                                     "total budget of 2000 USD."}, headers={"authorization": f"Bearer {to}"})
            ids.append(r.json()["trace_id"])
            c.get(f"/api/traces/{ids[-1]}", headers={"authorization": f"Bearer {to}"})
        assert c.get("/metrics").status_code == 401
        assert c.get("/metrics", headers={"authorization": f"Bearer {to}"}).status_code == 403
        m = c.get("/metrics", headers={"authorization": f"Bearer {ta}"})
        assert m.status_code == 200
        text = m.text
    assert 'route="/api/traces/{trace_id}"' in text  # route TEMPLATE, not the concrete path
    for tid in ids:
        assert tid not in text
    assert "acme" not in text and op["id"] not in text
    assert "mao_queue_items" in text and "mao_db_up 1.0" in text


def test_deployment_yaml_parses():
    for p in ("deploy/helm/mao/Chart.yaml", "deploy/helm/mao/values.yaml", ".github/workflows/ci.yml",
              "docker-compose.prod.yml", "configs/v1.6/slo.yaml"):
        assert yaml.safe_load((ROOT / p).read_text(encoding="utf-8")) is not None, p
