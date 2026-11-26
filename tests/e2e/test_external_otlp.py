"""External OTLP compatibility: export a real multi-agent run to a third-party OTLP backend
(Jaeger all-in-one, Apache-2.0) and read it back through that backend's own query API.

Run:  docker run -d --name mao-jaeger -p 127.0.0.1:16686:16686 -p 127.0.0.1:4318:4318 \
        -e COLLECTOR_OTLP_ENABLED=true jaegertracing/all-in-one:1.62.0
      pytest -m docker tests/e2e/test_external_otlp.py
"""

from __future__ import annotations

import os
import time

import httpx
import pytest

from agent_observability.config import Settings
from agent_observability.context import build_context
from agent_observability.providers import MockProvider
from agent_observability.runtime.contracts import TaskInput
from agent_observability.runtime.runner import RunOptions, run_task
from tests.conftest import NORMAL_REQUEST

pytestmark = pytest.mark.docker
JAEGER_QUERY = os.environ.get("MAO_JAEGER_QUERY", "http://127.0.0.1:16686")
JAEGER_OTLP = os.environ.get("MAO_JAEGER_OTLP", "http://127.0.0.1:4318/v1/traces")


async def test_export_to_jaeger(tmp_path):
    try:
        httpx.get(JAEGER_QUERY, timeout=3)
    except httpx.HTTPError:
        pytest.skip("Jaeger not running")
    ctx = build_context(Settings(db_url=f"sqlite:///{(tmp_path / 'a.db').as_posix()}",
                                 ground_truth_db_url=f"sqlite:///{(tmp_path / 'b.db').as_posix()}",
                                 otlp_endpoint=JAEGER_OTLP))
    res = await run_task(ctx.tel, ctx.store, TaskInput(task_id="jaeger", request=NORMAL_REQUEST),
                         RunOptions(provider=MockProvider()))
    assert ctx.tel.flush(15_000)
    local = {s["span_id"]: s for s in ctx.store.get_spans(res.trace_id)}
    data = None
    for _ in range(40):
        r = httpx.get(f"{JAEGER_QUERY}/api/traces/{res.trace_id}", timeout=5)
        if r.status_code == 200 and r.json().get("data"):
            data = r.json()["data"][0]
            if len(data["spans"]) >= len(local):
                break
        time.sleep(0.5)
    assert data, "trace not found in Jaeger"
    remote = {s["spanID"]: s for s in data["spans"]}
    assert set(remote) == set(local)
    for sid, s in local.items():
        rs = remote[sid]
        tags = {t["key"]: t["value"] for t in rs["tags"]}
        assert tags.get("mao.agent_id") == s["agent_id"]
        assert tags.get("mao.operation") == s["operation"]
        parent = next((ref["spanID"] for ref in rs.get("references", []) if ref["refType"] == "CHILD_OF"), None)
        assert parent == s["parent_span_id"]
        if s["span_kind"] == "message.receive":  # span links survive as FOLLOWS_FROM / extra references
            linked = {ref["spanID"] for ref in rs.get("references", [])}
            assert {lk["span_id"] for lk in s["links"]} <= linked
        assert len(rs.get("logs", [])) == sum(1 for e in ctx.store.get_events(res.trace_id) if e["span_id"] == sid)
    services = {p["serviceName"] for p in data["processes"].values()}
    assert services == {"mao-runtime"}
