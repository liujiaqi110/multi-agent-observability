"""D-045: with several API processes /metrics must aggregate all of them (prometheus_client multiprocess mode)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SRC = str(Path(__file__).resolve().parents[2] / "src")
CHILD = """
from agent_observability.observability.metrics import PlatformMetrics
m = PlatformMetrics()
for _ in range({n}):
    m.observe_request("GET", "/api/x", 200, 0.01)
"""


def _run(code: str, env: dict) -> str:
    r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_counters_from_separate_processes_are_summed(tmp_path):
    env = {**os.environ, "PYTHONPATH": SRC, "PROMETHEUS_MULTIPROC_DIR": str(tmp_path)}
    _run(CHILD.format(n=3), env)
    _run(CHILD.format(n=4), env)
    out = _run("from agent_observability.observability.metrics import PlatformMetrics\n"
               "print(PlatformMetrics().render().decode())", env)
    line = [ln for ln in out.splitlines() if ln.startswith("mao_http_requests_total{")]
    assert line and line[0].endswith(" 7.0"), line


def test_negative_control_without_multiprocess_dir_only_sees_own_process(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "PROMETHEUS_MULTIPROC_DIR"} | {"PYTHONPATH": SRC}
    out = _run(CHILD.format(n=2) + "print(m.render().decode())", env)
    line = [ln for ln in out.splitlines() if ln.startswith("mao_http_requests_total{")]
    assert line and line[0].endswith(" 2.0"), line
