"""Browser-automation E2E: real Chromium (Playwright) drives the built UI against a live server
with API-token auth enabled. Run with:  pytest -m browser tests/e2e/test_ui_browser.py
Requires the frontend build (frontend/dist) and a Chromium binary (MAO_CHROMIUM or the
Playwright cache)."""

from __future__ import annotations

import glob
import os
import socket
import threading
import time

import pytest
import uvicorn

from agent_observability.api.app import create_app
from agent_observability.config import PROJECT_ROOT, Settings
from agent_observability.context import build_context

pytestmark = pytest.mark.browser
TOKEN = "ui-test-token"


def _chromium() -> str | None:
    if os.environ.get("MAO_CHROMIUM"):
        return os.environ["MAO_CHROMIUM"]
    roots = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""), r"E:\AI\.cache\ms-playwright",
             os.path.expanduser("~/.cache/ms-playwright")]
    for r in roots:
        hits = sorted(glob.glob(os.path.join(r, "chromium-*", "chrome-*", "chrome*")))
        hits = [h for h in hits if os.path.basename(h) in ("chrome.exe", "chrome")]
        if hits:
            return hits[-1]
    return None


def _serve(tmp_path, expose_gt: bool):
    if not (PROJECT_ROOT / "frontend" / "dist" / "index.html").exists():
        pytest.skip("frontend not built")
    ctx = build_context(Settings(db_url=f"sqlite:///{(tmp_path / 'ui.db').as_posix()}",
                                 ground_truth_db_url=f"sqlite:///{(tmp_path / 'gt.db').as_posix()}", api_token=TOKEN,
                                 expose_ground_truth=expose_gt))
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
    return ctx, f"http://127.0.0.1:{port}", srv, th


@pytest.fixture()
def server(tmp_path):
    # isolated evaluation instance: ground truth explicitly exposed for the comparison view
    _, url, srv, th = _serve(tmp_path, True)
    yield url
    srv.should_exit = True
    th.join(timeout=10)


@pytest.fixture()
def blind_server(tmp_path):
    ctx, url, srv, th = _serve(tmp_path, False)
    yield ctx, url
    srv.should_exit = True
    th.join(timeout=10)


def test_ui_end_to_end(server):
    sync_api = pytest.importorskip("playwright.sync_api")
    exe = _chromium()
    if not exe:
        pytest.skip("no Chromium binary available")
    errors: list[str] = []
    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=exe)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "401" not in m.text else None)
        page.goto(server + "/")
        # auth: without a token the API refuses; entering it in the header unlocks the UI
        page.get_by_label("API token").fill(TOKEN)
        page.reload()
        page.wait_for_selector("text=Launch a multi-agent run")
        page.locator("select").nth(2).select_option("dev-022")
        page.get_by_role("button", name="Run", exact=True).click()
        page.wait_for_url("**/#/trace/*", timeout=30_000)
        page.wait_for_selector("text=integrity: valid")
        # topology from recorded messages
        page.wait_for_selector(".react-flow__node")
        assert page.locator(".react-flow__node").count() >= 5
        # timeline
        page.get_by_role("button", name="timeline").click()
        page.wait_for_selector("canvas")
        # evaluation
        page.get_by_role("button", name="evaluation").click()
        page.get_by_role("button", name="Run evaluation").click()
        page.wait_for_selector("td:has-text('task_success')")
        # attribution + ground truth comparison
        page.get_by_role("button", name="attribution").click()
        page.get_by_role("button", name="Run attribution (graph + baselines)").click()
        page.wait_for_selector("h4:has-text('graph')")
        page.get_by_role("button", name="Reveal injected ground truth").click()
        page.wait_for_selector("text=Ground truth (1 fault(s))")
        assert page.locator("tr.hit").count() >= 1  # the graph method's top row is the injected span
        # replay
        page.get_by_role("button", name="replay").click()
        page.get_by_role("button", name="Run recorded replay").click()
        page.wait_for_selector("td:has-text('recorded')")
        # other pages render
        for nav in ("Benchmarks & Gate", "Cost / Latency", "Data Audit", "Runs & Traces"):
            page.get_by_text(nav, exact=True).click()
            page.wait_for_timeout(400)
        page.wait_for_selector("text=Traces")
        browser.close()
    assert not errors, errors


def test_blind_annotation_ui(blind_server):
    import asyncio

    from agent_observability.fault_injection.injector import FaultInjector, FaultSpec
    from agent_observability.providers import MockProvider
    from agent_observability.runtime.contracts import TaskInput
    from agent_observability.runtime.runner import RunOptions, run_task
    from agent_observability.storage.store import BlindAnnotationStore

    sync_api = pytest.importorskip("playwright.sync_api")
    exe = _chromium()
    if not exe:
        pytest.skip("no Chromium binary available")
    ctx, url = blind_server
    inj = FaultInjector([FaultSpec("UIFAULT-1", "tool_error", "loader", "load_rows", persistent=True)], seed=1,
                        gt_store=ctx.gt_store)
    task = TaskInput(task_id="t-ui", scenario_id="dataset:test", workflow="data",
                     request="Total revenue for Aurora Lamp, North region, Q1 please.")
    r = asyncio.run(run_task(ctx.tel, ctx.store, task, RunOptions(provider=MockProvider(), seed=1, interceptor=inj)))
    BlindAnnotationStore(ctx.store).create_items("ui-batch", [r.trace_id])
    errors: list[str] = []
    seen: list[str] = []
    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=exe)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("response", lambda resp: seen.append(resp.url))
        page.goto(url + "/")
        page.get_by_label("API token").fill(TOKEN)
        page.goto(url + "/#/annotate")
        page.reload()
        page.get_by_label("annotator id").fill("ui-annotator")
        page.get_by_role("button", name="Load my queue").click()
        page.wait_for_selector("text=1 item(s) pending")
        body = page.inner_text("main")
        assert "UIFAULT-1" not in body and "tool_error" not in body and r.trace_id not in body
        root = next(s["span_id"] for s in ctx.store.get_spans(r.trace_id) if s["status"] == "error" and
                    s["span_kind"] == "tool")
        page.get_by_label(f"root {root}").check()
        page.get_by_label("label status").select_option("environment")
        page.get_by_label("rationale").fill("every load attempt returned 503")
        page.get_by_role("button", name="Submit label").click()
        page.wait_for_selector("text=Nothing left to annotate.")
        browser.close()
    assert not errors, errors
    assert not any("ground-truth" in u or "/attribut" in u or "/evaluations" in u for u in seen), seen
    labs = BlindAnnotationStore(ctx.store).labels("ui-batch")
    assert len(labs) == 1 and labs[0]["root_span_ids"] == [root] and labs[0]["status"] == "environment"
