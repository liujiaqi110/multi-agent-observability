"""v1.5 OTLP ingress hardening (gzip, bomb, encodings, rate limit, external events/messages, redaction) and the
mao-sdk contract against a live HTTP server (real OTLP/HTTP export)."""

from __future__ import annotations

import gzip
import socket
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from agent_observability.api.app import create_app
from agent_observability.config import Settings
from agent_observability.context import build_context
from agent_observability.security.identity import IdentityStore

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk" / "python"))
PB = {"content-type": "application/x-protobuf"}


def _ctx(tmp_path, **kw):
    return build_context(Settings(db_url=f"sqlite:///{(tmp_path / 'i.db').as_posix()}",
                                  ground_truth_db_url=f"sqlite:///{(tmp_path / 'g.db').as_posix()}", auth_mode="token",
                                  inprocess_worker=False, **kw))


def _tenant_token(ctx, tenant="acme", role="service_account"):
    idn = IdentityStore(ctx.store)
    if idn.tenant(tenant) is None:
        idn.create_tenant(tenant)
    sa = idn.create_principal("service_account", f"{tenant}-sa", home_tenant_id=tenant)
    idn.bind(sa["id"], tenant, role, None)
    return idn.issue_token(sa["id"], tenant)[0]


def _req(spans):
    req = ExportTraceServiceRequest()
    ss = req.resource_spans.add().scope_spans.add()
    for sp in spans:
        s = ss.spans.add()
        s.trace_id, s.span_id, s.name = bytes.fromhex(sp["trace"]), bytes.fromhex(sp["span"]), sp.get("name", "x")
        s.start_time_unix_nano, s.end_time_unix_nano = sp.get("start", 1_000), sp.get("end", 2_000)
        if sp.get("parent"):
            s.parent_span_id = bytes.fromhex(sp["parent"])
        for k, v in (sp.get("attrs") or {}).items():
            kv = s.attributes.add()
            kv.key = k
            kv.value.string_value = str(v)
        for ev in sp.get("events", []):
            e = s.events.add()
            e.name, e.time_unix_nano = ev, sp.get("start", 1_000) + 10
    return req.SerializeToString()


def test_gzip_bomb_encodings_and_rate_limit(tmp_path):
    ctx = _ctx(tmp_path, otlp_rate_per_s=0.5, otlp_burst=4)
    tok = _tenant_token(ctx)
    h = {"authorization": f"Bearer {tok}", **PB}
    with TestClient(create_app(ctx)) as c:
        body = _req([{"trace": "a" * 32, "span": "b" * 16}])
        r = c.post("/v1/traces", content=gzip.compress(body), headers={**h, "content-encoding": "gzip"})
        assert r.status_code == 200 and r.headers["x-mao-ingested"] == "1"
        bomb = gzip.compress(b"\x00" * (6 * 1024 * 1024))  # ~6 KB compressed, 6 MB decompressed
        assert len(bomb) < 100_000
        assert c.post("/v1/traces", content=bomb, headers={**h, "content-encoding": "gzip"}).status_code == 413
        assert c.post("/v1/traces", content=b"not gzip", headers={**h, "content-encoding": "gzip"}).status_code == 400
        r = c.post("/v1/traces", content=body, headers={**h, "content-encoding": "br"})
        assert r.status_code in (415, 429)
        statuses = [c.post("/v1/traces", content=body, headers=h).status_code for _ in range(3)]
        assert 429 in statuses
        r429 = c.post("/v1/traces", content=body, headers=h)
        assert r429.status_code == 429 and int(r429.headers["retry-after"]) >= 1
        assert c.post("/v1/traces", content=b"{}", headers={"authorization": f"Bearer {tok}",
                                                            "content-type": "application/json"}).status_code in (415, 429)


def test_external_events_redaction_and_message_edges(tmp_path):
    ctx = _ctx(tmp_path)
    h = {"authorization": f"Bearer {_tenant_token(ctx)}", **PB}
    tr = "c" * 32
    secret = "sk-" + "Q" * 30
    with TestClient(create_app(ctx)) as c:
        # D-036: several events per span and per trace without platform sequence numbers
        r = c.post("/v1/traces", headers=h, content=_req([
            {"trace": tr, "span": "1" * 16, "events": ["e1", "e2"],
             "attrs": {"mao.span_kind": "agent", "mao.agent_id": "a", "mao.input_json": f'{{"key": "{secret}"}}'}},
            {"trace": tr, "span": "2" * 16, "events": ["e3", "e4"], "parent": "1" * 16}]))
        assert r.headers["x-mao-ingested"] == "2" and r.headers["x-mao-rejected"] == "0"
        evs = ctx.store.get_events(tr)
        assert sorted(e["event_type"] for e in evs) == ["e1", "e2", "e3", "e4"]
        assert len({e["sequence"] for e in evs}) == 4
        # D-037: external payloads are redacted on ingest
        assert secret not in str(ctx.store.get_spans(tr))
        # explicit message edge, receive delivered BEFORE send (out of order)
        c.post("/v1/traces", headers=h, content=_req([{"trace": tr, "span": "4" * 16, "attrs": {
            "mao.span_kind": "message.receive", "mao.agent_id": "b", "mao.message_id": "m-1"}}]))
        c.post("/v1/traces", headers=h, content=_req([{"trace": tr, "span": "3" * 16, "attrs": {
            "mao.span_kind": "message.send", "mao.agent_id": "a", "mao.message_id": "m-1",
            "mao.receiver_agent_id": "b", "mao.message_type": "handoff"}}]))
        msgs = ctx.store.get_messages(tr)
        assert len(msgs) == 1 and msgs[0]["sender_agent_id"] == "a" and msgs[0]["receiver_agent_id"] == "b"
        assert msgs[0]["receive_span_id"] == "4" * 16
        topo = c.get(f"/api/traces/{tr}/topology", headers=h).json()
        assert [(e["source"], e["target"]) for e in topo["message_edges"]] == [("a", "b")]


@pytest.fixture()
def live(tmp_path):
    ctx = _ctx(tmp_path)
    tok = _tenant_token(ctx)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(create_app(ctx), host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield ctx, f"http://127.0.0.1:{port}", tok
    srv.should_exit = True
    th.join(timeout=10)


def test_sdk_contract_over_real_otlp_http(live):
    import mao_sdk
    from opentelemetry.sdk.trace import TracerProvider

    ctx, url, tok = live
    tp = mao_sdk.configure(url, tok, service="sdk-test", provider=TracerProvider(), schedule_delay_ms=50)
    with mao_sdk.run("ext-task-1"):
        with mao_sdk.agent("planner", "plan", input={"q": "hi", "api_key": "sk-" + "Z" * 30}) as a:
            with mao_sdk.llm("planner", "plan", model="m1") as s:
                s.set_usage("m1", 12, 3)
                s.set_output({"text": "ok"})
            with mao_sdk.send("planner", "executor", "task", {"step": 1}) as m:
                pass
            a.set_output({"done": True})
        with mao_sdk.agent("executor", "execute"), mao_sdk.receive("executor", m):
            pass
        with pytest.raises(ValueError), mao_sdk.tool("executor", "db_query"):
            raise ValueError("boom")
    mao_sdk.shutdown()
    st = mao_sdk.stats()
    assert st["exported"] >= 7 and st["failed_spans"] == 0
    traces = ctx.store.list_traces(tenant_id="acme")
    assert len(traces) == 1
    spans = ctx.store.get_spans(traces[0]["trace_id"])
    kinds = sorted(s["span_kind"] for s in spans)
    assert kinds == sorted(["run", "agent", "llm", "message.send", "agent", "message.receive", "tool"])
    llm = next(s for s in spans if s["span_kind"] == "llm")
    assert llm["input_tokens"] == 12 and llm["model"] == "m1"
    tool = next(s for s in spans if s["span_kind"] == "tool")
    assert tool["status"] == "error" and tool["error_type"] == "ValueError"
    assert "Z" * 30 not in str(spans)  # redacted client-side (and again server-side)
    msgs = ctx.store.get_messages(traces[0]["trace_id"])
    assert len(msgs) == 1 and msgs[0]["receive_span_id"] is not None
    tp.shutdown()


def test_sdk_never_blocks_the_application_when_the_platform_is_down():
    import mao_sdk
    from opentelemetry.sdk.trace import TracerProvider

    tp = mao_sdk.configure("http://127.0.0.1:9", "mao_x_y", provider=TracerProvider(), export_timeout_s=1.0,
                           schedule_delay_ms=20, max_queue_size=64)
    t0 = time.perf_counter()
    for i in range(500):  # far more than the queue holds
        with mao_sdk.tool("a", f"t{i}"):
            pass
    emit_s = time.perf_counter() - t0
    t1 = time.perf_counter()
    mao_sdk.shutdown()
    shutdown_s = time.perf_counter() - t1
    st = mao_sdk.stats()
    assert emit_s < 2.0  # the application thread is not blocked by exports
    assert shutdown_s < 15  # bounded by the export timeout (batch processor flush + OTLP exporter retries)
    assert st["exported"] == 0 and st["failed_spans"] > 0
    tp.shutdown()


def test_gzip_bomb_is_rejected_without_materialising_it(tmp_path):
    """The decompression is bounded: a 500 MB bomb must not be expanded in memory (tracemalloc peak)."""
    import tracemalloc
    import zlib

    ctx = _ctx(tmp_path)
    h = {"authorization": f"Bearer {_tenant_token(ctx)}", **PB, "content-encoding": "gzip"}
    co = zlib.compressobj(9, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
    chunk = b"\x00" * (1024 * 1024)
    bomb = b"".join(co.compress(chunk) for _ in range(500)) + co.flush()
    assert len(bomb) < 2_000_000
    with TestClient(create_app(ctx)) as c:
        tracemalloc.start()
        r = c.post("/v1/traces", content=bomb, headers=h)
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    assert r.status_code == 413
    assert peak < 60 * 1024 * 1024, f"peak {peak / 1e6:.0f} MB"
