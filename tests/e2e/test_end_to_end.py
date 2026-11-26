"""End-to-end loop over HTTP: launch -> multi-agent execution -> persisted trace -> evaluation ->
attribution -> replay -> UI served. Covers a normal and a faulty scenario."""

from __future__ import annotations

import os

import httpx
import pytest
from fastapi.testclient import TestClient

from agent_observability.api.app import create_app
from agent_observability.config import PROJECT_ROOT

BASE_URL = os.environ.get("MAO_E2E_BASE_URL")  # set to run against a deployed instance (e.g. Docker)


@pytest.fixture()
def http(ctx):
    if BASE_URL:
        tok = os.environ.get("MAO_E2E_TOKEN")
        with httpx.Client(base_url=BASE_URL, timeout=120, headers={"X-API-Key": tok} if tok else {}) as c:
            yield c
    else:
        with TestClient(create_app(ctx)) as c:
            yield c


@pytest.mark.parametrize("sample_id,faulty", [("dev-001", False), ("dev-019", True), ("dev-024", True)])
def test_full_loop(http, ctx, sample_id, faulty):
    r = http.post("/api/runs", json={"split": "dev", "sample_id": sample_id, "provider": "mock", "seed": 1})
    assert r.status_code == 200, r.text
    run = r.json()
    tid = run["trace_id"]
    assert run["outcome"] == "plan"

    t = http.get(f"/api/traces/{tid}").json()
    assert t["validation"]["valid"], t["validation"]["problems"]
    agents = {s["agent_id"] for s in t["spans"] if s["span_kind"] == "agent"}
    assert agents == {"supervisor", "researcher", "budget", "planner", "reviewer"}

    topo = http.get(f"/api/traces/{tid}/topology").json()
    assert len(topo["message_edges"]) >= 5

    ev = http.post(f"/api/traces/{tid}/evaluate", json={}).json()
    verdicts = {x["metric"]: x["verdict"] for x in ev["results"]}
    assert verdicts["task_success"] == "pass"
    assert verdicts["termination"] == "pass"
    if faulty:
        assert verdicts["efficiency"] == "fail"  # recovered, but the trajectory paid for it

    att = http.post(f"/api/traces/{tid}/attribute", json={"method": "graph"}).json()
    r_gt = http.get(f"/api/traces/{tid}/ground-truth")
    if BASE_URL and r_gt.status_code == 403:
        pytest.skip("deployed instance does not expose ground truth (R-001 default); attribution check NOT RUN")
    gt = r_gt.json()["faults"] if BASE_URL else ctx.gt_store.get(tid)
    if not BASE_URL:
        assert r_gt.status_code == 403  # labels are not served by default
    if faulty:
        roots = {sid for g in gt for sid in g["injected_span_ids"]}
        assert att["verdict"] == "fault" and att["candidates"][0]["span_id"] in roots
    else:
        assert gt == [] and att["verdict"] == "no_fault"

    rep = http.post(f"/api/traces/{tid}/replay", json={"mode": "recorded"}).json()
    assert rep["outputs_equal"] and rep["external_side_effects"] == 0
    assert http.get(f"/api/traces/{rep['new_trace_id']}").json()["trace"]["replay_mode"] == "recorded"


def test_ui_is_served(http):
    if not BASE_URL and not (PROJECT_ROOT / "frontend" / "dist" / "index.html").exists():
        pytest.skip("frontend not built (run: cd frontend && pnpm build)")
    r = http.get("/")
    assert r.status_code == 200 and "<div id=\"root\">" in r.text
    assert http.get("/api/unknown-endpoint").status_code == 404
