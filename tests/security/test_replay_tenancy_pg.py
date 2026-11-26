"""D-054: replay and benchmarks wrote their traces to tenant 'default'. On SQLite nothing noticed; on the production
stack PostgreSQL RLS refused the rows and replay answered 500. These tests run the real code paths under the
NON-superuser app role with RLS active.

Run: MAO_TEST_PG_URL=postgresql+psycopg://mao:<pw>@127.0.0.1:55432/mao_test pytest -m pg tests/security/test_replay_tenancy_pg.py
"""

from __future__ import annotations

import pytest

from agent_observability.benchmark.gate import gates_hash
from agent_observability.benchmark.runner import run_benchmark
from agent_observability.config import Settings
from agent_observability.context import build_context
from agent_observability.providers import make_provider
from agent_observability.replay import engine as replay
from agent_observability.runtime.contracts import TaskInput
from agent_observability.runtime.runner import RunOptions, run_task
from agent_observability.security.context import tenant_scope
from tests.security.test_v14_pg_rls import pg_app  # noqa: F401  (fixture)

pytestmark = pytest.mark.pg
REQ = "Plan a 3-day trip from Shanghai to Kyoto for 2 travelers with a total budget of 3000 USD. Interests: food."


@pytest.fixture()
def app_ctx(pg_app, tmp_path):  # noqa: F811
    _, _, app_url, _ = pg_app
    ctx = build_context(Settings(db_url=app_url, ground_truth_db_url=f"sqlite:///{(tmp_path / 'gt.db').as_posix()}",
                                 auto_migrate=False, inprocess_worker=False, auth_mode="token"))
    yield ctx
    ctx.store.engine.dispose()


async def test_replays_belong_to_the_source_tenant_under_rls(app_ctx):
    ctx = app_ctx
    with tenant_scope("acme"):
        src = await run_task(ctx.tel, ctx.store, TaskInput(task_id="d054", scenario_id="t", request=REQ),
                             RunOptions(provider=make_provider(ctx.settings, "mock"), tenant_id="acme"))
        rec = await replay.recorded_replay(ctx.tel, ctx.store, src.trace_id)
        rex = await replay.reexecute(ctx.tel, ctx.store, src.trace_id, make_provider(ctx.settings, "mock"), None)
        for new in (rec["new_trace_id"], rex["new_trace_id"]):
            t = ctx.store.get_trace(new)
            assert t is not None and t["tenant_id"] == "acme" and t["status"] != "error"
    with tenant_scope("beta"):
        assert ctx.store.get_trace(rec["new_trace_id"]) is None  # still isolated


async def test_benchmark_runs_and_traces_belong_to_the_submitting_tenant_under_rls(app_ctx):
    ctx = app_ctx
    with tenant_scope("acme"):
        row = await run_benchmark(ctx.store, ctx.gt_store, ctx.tel, split="dev",
                                  provider=make_provider(ctx.settings, "mock"), seeds=[1], name="d054", limit=2,
                                  gates_hash=gates_hash(), tenant_id="acme")
        got = ctx.store.get_benchmark_run(row["id"])
        assert got is not None and got["tenant_id"] == "acme"
        assert all(ctx.store.get_trace(s["trace_id"])["tenant_id"] == "acme" for s in got["samples"])
