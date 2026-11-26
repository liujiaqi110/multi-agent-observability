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


@pytest.fixture()
def server(tmp_path):
    if not (PROJECT_ROOT / "frontend" / "dist" / "index.html").exists():
        pytest.skip("frontend not built")
    ctx = build_context(Settings(db_url=f"sqlite:///{(tmp_path / 'ui.db').as_posix()}",
                                 ground_truth_db_url=f"sqlite:///{(tmp_path / 'gt.db').as_posix()}", api_token=TOKEN))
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
    yield f"http://127.0.0.1:{port}"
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
