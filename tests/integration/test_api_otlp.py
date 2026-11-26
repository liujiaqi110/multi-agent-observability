"""API over real persisted data + OTLP export round trip through a live HTTP server."""

from __future__ import annotations

import socket
import threading
import time

import pytest
import uvicorn
from fastapi.testclient import TestClient

from agent_observability.api.app import create_app
from agent_observability.config import Settings
from agent_observability.context import build_context
from agent_observability.providers import MockProvider
from agent_observability.runtime.contracts import TaskInput
from agent_observability.runtime.runner import RunOptions, run_task
from tests.conftest import NORMAL_REQUEST


@pytest.fixture()
def client(ctx):
    with TestClient(create_app(ctx)) as c:
        yield c


def test_empty_platform_has_no_demo_data(client):
    r = client.get("/api/traces")
    assert r.status_code == 200 and r.json()["items"] == []
    assert client.get("/api/traces/doesnotexist").status_code == 404


def test_run_query_topology_eval_attr_replay(client):
    r = client.post("/api/runs", json={"split": "dev", "sample_id": "dev-022", "provider": "mock"})
    assert r.status_code == 200, r.text
    tid = r.json()["trace_id"]
    assert r.json()["faults_injected"] == 1
    t = client.get(f"/api/traces/{tid}").json()
    assert t["validation"]["valid"] and t["spans"] and t["events"] and t["messages"]
    assert t["trace"]["scenario_id"] == "dataset:dev"  # no fault label in the trace
    topo = client.get(f"/api/traces/{tid}/topology").json()
    edges = {(e["source"], e["target"]) for e in topo["message_edges"]}
    assert ("researcher", "budget") in edges and ("reviewer", "supervisor") in edges
    ev = client.post(f"/api/traces/{tid}/evaluate", json={"judge": True, "judge_provider": "mock"}).json()
    metrics = {x["metric"]: x for x in ev["results"]}
    assert metrics["plan_quality_judge"]["judge"]["parse_status"] == "ok"
    assert metrics["plan_quality_judge"]["judge"]["mock"] is True
    att = client.post(f"/api/traces/{tid}/attribute", json={"method": "graph"}).json()
    assert client.get(f"/api/traces/{tid}/ground-truth").status_code == 403  # R-001 default
    gt = client.app.state.ctx.gt_store.get(tid)
    assert att["candidates"][0]["span_id"] in gt[0]["injected_span_ids"]
    rep = client.post(f"/api/traces/{tid}/replay", json={"mode": "recorded"}).json()
    assert rep["outputs_equal"] is True
    assert client.get(f"/api/traces/{tid}/replay/events").json()["steps"]
    assert len(client.get(f"/api/traces/{tid}/replays").json()) == 1
    # replays hidden from the default list
    items = client.get("/api/traces").json()["items"]
    assert [i["trace_id"] for i in items] == [tid]
    stats = client.get("/api/stats").json()
    assert any(a["agent_id"] == "researcher" for a in stats["per_agent"])


def test_annotation_and_calibration(client):
    tid = client.post("/api/runs", json={"request": NORMAL_REQUEST}).json()["trace_id"]
    client.post(f"/api/traces/{tid}/evaluate", json={})
    cal = client.get("/api/calibration/task_success").json()
    assert cal["status"].startswith("NOT RUN")
    assert client.post(f"/api/traces/{tid}/annotations", json={"metric": "completeness", "label": "pass",
                                                               "annotator": "tester"}).status_code == 200
    rep = client.get("/api/calibration/completeness").json()
    assert rep["n_paired"] == 1


def test_custom_faults_and_validation_errors(client):
    r = client.post("/api/runs", json={"request": NORMAL_REQUEST, "faults": [
        {"fault_type": "timeout", "target_agent": "researcher", "target": "search_hotels"}]})
    assert r.status_code == 200 and r.json()["outcome"] == "plan"
    assert client.post("/api/runs", json={}).status_code == 400
    assert client.post("/api/runs", json={"request": "x", "provider": "nope"}).status_code == 400
    bad = client.post("/api/runs", json={"request": "x", "faults": [{"fault_type": "meteor", "target_agent": "a",
                                                                       "target": "b"}]})
    assert bad.status_code == 422


def test_benchmark_job_and_gate(client):
    job = client.post("/api/benchmarks", json={"split": "dev", "seeds": [1], "limit": 24}).json()
    for _ in range(600):
        j = client.get(f"/api/jobs/{job['job_id']}").json()
        if j["status"] not in ("queued", "running"):
            break
        time.sleep(0.1)
    assert j["status"] == "done", j
    run_id = j["result"]["run_id"]
    run = client.get(f"/api/benchmarks/{run_id}").json()
    assert run["summary"]["n_records"] == 24
    g = client.get("/api/gate", params={"baseline": run_id, "candidate": run_id}).json()
    assert g["passed"] and g["claims"] == []


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_otlp_export_round_trip(tmp_path):
    """Spans exported via the real OTLPSpanExporter arrive intact in a second platform instance."""
    receiver = build_context(Settings(db_url=f"sqlite:///{(tmp_path / 'recv.db').as_posix()}",
                                      ground_truth_db_url=f"sqlite:///{(tmp_path / 'gt2.db').as_posix()}"))
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(receiver), host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    sender = build_context(Settings(db_url=f"sqlite:///{(tmp_path / 'send.db').as_posix()}",
                                    ground_truth_db_url=f"sqlite:///{(tmp_path / 'gt1.db').as_posix()}",
                                    otlp_endpoint=f"http://127.0.0.1:{port}/v1/traces"))
    try:
        res = await run_task(sender.tel, sender.store, TaskInput(task_id="otlp", request=NORMAL_REQUEST),
                             RunOptions(provider=MockProvider()))
        assert sender.tel.flush(10_000)
        local = {s["span_id"]: s for s in sender.store.get_spans(res.trace_id)}
        remote = {s["span_id"]: s for s in receiver.store.get_spans(res.trace_id)}
        assert set(remote) == set(local)
        for sid, s in local.items():
            r = remote[sid]
            for k in ("parent_span_id", "agent_id", "operation", "span_kind", "status", "error_type", "call_key",
                      "input", "output", "depends_on", "start_ns", "end_ns"):
                assert r[k] == s[k], (k, s["name"])
            assert [lk["span_id"] for lk in r["links"]] == [lk["span_id"] for lk in s["links"]]
        assert [e["event_id"] for e in receiver.store.get_events(res.trace_id)] == \
               [e["event_id"] for e in sender.store.get_events(res.trace_id)]
        # duplicate export is detected, not double-stored
        sender.tel.shutdown()
    finally:
        server.should_exit = True
        th.join(timeout=5)
