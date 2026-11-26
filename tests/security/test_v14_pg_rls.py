"""PostgreSQL row-level security as defence in depth (isolated test instance, pg marker).

Run: MAO_TEST_PG_URL=postgresql+psycopg://mao:<pw>@127.0.0.1:55432/mao_test pytest -m pg tests/security/test_v14_pg_rls.py
The URL must be the OWNER (superuser) role; the test creates the non-superuser role ``mao_app`` like
deploy/init-app-role.sh and verifies what that role can see/do.
"""

from __future__ import annotations

import os
import secrets
import time

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError

from agent_observability.security.context import tenant_scope
from agent_observability.storage.store import Store

pytestmark = pytest.mark.pg
URL = os.environ.get("MAO_TEST_PG_URL", "")


@pytest.fixture()
def pg_app():
    if not URL.startswith("postgresql"):
        pytest.skip("MAO_TEST_PG_URL not set")
    owner = create_engine(URL)
    with owner.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
        c.execute(text("DROP ROLE IF EXISTS mao_app"))
    pw = secrets.token_hex(12)
    db = make_url(URL).database
    with owner.begin() as c:
        c.execute(text(f"CREATE ROLE mao_app LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '{pw}'"))
        c.execute(text("GRANT USAGE ON SCHEMA public TO mao_app"))
        c.execute(text("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO mao_app"))
        c.execute(text("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO mao_app"))
    st_owner = Store(URL)  # migrations 1..5 as owner (RLS policies, audit grants)
    now = time.time_ns()
    with tenant_scope("*"):
        for tid, tenant in (("a" * 32, "acme"), ("b" * 32, "beta")):
            st_owner.create_trace({"trace_id": tid, "task_id": "t", "session_id": "s", "run_id": "r", "scenario_id": "x",
                                   "status": "completed", "start_ns": now, "config_version": "v", "tenant_id": tenant})
            st_owner.insert_span({"span_id": tid[:16], "trace_id": tid, "name": "n", "started_at": "x", "start_ns": now,
                                  "status": "ok"})
    app_url = make_url(URL).set(username="mao_app", password=pw).render_as_string(hide_password=False)
    st_app = Store(app_url, auto_migrate=False)
    yield st_owner, st_app, app_url, db
    st_app.engine.dispose()
    st_owner.engine.dispose()
    owner.dispose()


def test_rls_scopes_rows_per_tenant_for_the_app_role(pg_app):
    _, st, app_url, _ = pg_app
    with tenant_scope("acme"):
        assert [t["tenant_id"] for t in st.list_traces()] == ["acme"]  # no tenant filter in the query itself
        assert st.get_trace("b" * 32) is None
        assert st.get_spans("b" * 32) == []  # child table policy via EXISTS on traces
        assert st.count_traces() == 1
    with tenant_scope("*"):
        assert st.count_traces() == 2


def test_rls_fails_closed_without_context_and_blocks_cross_tenant_writes(pg_app):
    _, st, app_url, _ = pg_app
    raw = create_engine(app_url)  # no listener -> mao.tenant_id unset
    with raw.connect() as c:
        assert c.execute(text("SELECT count(*) FROM traces")).scalar_one() == 0
    raw.dispose()
    with tenant_scope("acme"), pytest.raises(ProgrammingError, match="row-level security"):
        st.create_trace({"trace_id": "c" * 32, "task_id": "t", "session_id": "s", "run_id": "r", "scenario_id": "x",
                         "status": "completed", "start_ns": 1, "config_version": "v", "tenant_id": "beta"})


def test_app_role_cannot_rewrite_audit_rows(pg_app):
    _, st, app_url, _ = pg_app
    from agent_observability.security.audit import AuditLog

    with tenant_scope("acme"):
        AuditLog(st).write(action="x", result="allow", actor_id="u", actor_kind="user", tenant_id="acme")
        assert len(AuditLog(st).query("acme")) == 1
        with pytest.raises(ProgrammingError, match="permission denied"):
            with st.engine.begin() as c:
                c.execute(text("UPDATE audit_log SET result='deny'"))
        with pytest.raises(ProgrammingError, match="permission denied"):
            with st.engine.begin() as c:
                c.execute(text("DELETE FROM audit_log"))
    with tenant_scope("beta"):
        assert AuditLog(st).query(None) == []  # other tenant's audit rows are invisible


def test_otlp_into_invisible_foreign_trace_is_rejected_not_an_error(pg_app):
    """D-035: under RLS the foreign trace is invisible, so the explicit check cannot see it; the PK conflict must be
    reported as a rejection (no error response that would reveal existence)."""
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

    from agent_observability.telemetry.otlp import ingest_otlp

    _, st, _, _ = pg_app
    req = ExportTraceServiceRequest()
    sp = req.resource_spans.add().scope_spans.add().spans.add()
    sp.trace_id, sp.span_id, sp.name = bytes.fromhex("a" * 32), bytes.fromhex("e" * 16), "x"
    sp.start_time_unix_nano, sp.end_time_unix_nano = 1, 2
    collide = ExportTraceServiceRequest()
    sp2 = collide.resource_spans.add().scope_spans.add().spans.add()
    sp2.trace_id, sp2.span_id, sp2.name = bytes.fromhex("f" * 32), bytes.fromhex("a" * 16), "x"  # acme's span id
    sp2.start_time_unix_nano, sp2.end_time_unix_nano = 1, 2
    with tenant_scope("beta"):
        assert ingest_otlp(st, req.SerializeToString(), tenant_id="beta")["rejected"] == 1
        assert ingest_otlp(st, collide.SerializeToString(), tenant_id="beta")["rejected"] == 1
    with tenant_scope("*"):
        assert [s["span_id"] for s in st.get_spans("a" * 32)] == ["a" * 16]  # nothing injected
