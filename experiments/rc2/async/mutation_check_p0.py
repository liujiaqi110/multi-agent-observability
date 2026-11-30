"""rc.2 P0 mutation check: each mutation removes one quota/backpressure mechanism; the P0 tests must fail.

Safety (D-063/D-071, see experiments/mutation_guard.py): shared exclusive lock, byte-exact reads/writes, atomic restore
verified by sha256, UTF-8 decoding of test output, and results written to a NEW file (--out, default temp dir).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PY = sys.executable
TEST = "tests/unit/test_rc2_quotas.py"
LOCK = ROOT / "experiments/.mutation.lock"  # the same lock as every other mutation check (D-063)

sys.path.insert(0, str(ROOT / "experiments"))
from mutation_guard import (  # noqa: E402  D-063/D-071
    atomic_write,
    exclusive_run,
    new_output_path,
    read_exact,
    restore_and_verify,
    run_tests,
    write_new,
)

MUTATIONS = [
    ("orchestrator admit removed", [
        ("src/agent_observability/runtime/orchestrator.py", "            await self.tel.admit()\n", ""),
        ("src/agent_observability/runtime/llm.py", "        await self.tel.admit()  #", "        pass  #"),
    ], "test_orchestrator_admit_bounds_the_writer_buffer"),
    ("SDK span limit removed", [
        ("src/agent_observability/telemetry/core.py",
         "if len(self._trace_spans.get(tid, ())) >= self.max_spans_per_trace:", "if False:"),
    ], "test_span_limit_in_the_sdk or test_span_limit_fails_the_run_explicitly"),
    ("OTLP span limit removed", [
        ("src/agent_observability/telemetry/ingest_tx.py", "if have.get(tid, 0) >= max_spans_per_trace:", "if False:"),
    ], "test_span_limit_on_otlp_ingest"),
    ("API in-flight check removed", [
        ("src/agent_observability/api/inflight.py", "if self.inflight >= self.limit:", "if False:"),
    ], "test_inflight_limit_returns_503_and_recovers"),
    ("evaluate job tenant check removed", [
        ("src/agent_observability/queue/handlers.py",
         'if not t or (t.get("tenant_id") or "default") != item.tenant_key:', "if not t:"),
    ], "test_evaluate_job_refuses_a_foreign_trace"),
    ("model concurrency quota removed", [
        ("src/agent_observability/providers/limits.py", "        async with s:", "        if True:"),
    ], "test_model_concurrency_quota_caps_calls_per_model"),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", help="new evidence file (must not exist); default: a unique file in the temp directory")
    a = ap.parse_args()
    out_path = new_output_path(a.out, "mutation_p0")  # D-071: never overwrite committed evidence
    results = []
    with exclusive_run(LOCK):
        for name, edits, select in MUTATIONS:
            originals: dict[str, str] = {}
            try:
                for rel, old, new in edits:
                    p = ROOT / rel
                    originals.setdefault(rel, read_exact(p))  # bytes-exact: CRLF/LF preserved (D-071)
                    cur = read_exact(p)
                    assert cur.count(old) >= 1, f"{name}: pattern not found in {rel}"
                    atomic_write(p, cur.replace(old, new))
                rc, out = run_tests([PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", TEST, "-k", select],
                                    cwd=ROOT, env={**os.environ, "PYTHONPATH": "src"}, timeout=600)
                killed = rc is None or rc == 1  # timeout (a hang) or failing tests; rc 5 = nothing collected
                results.append({"mutation": name, "tests": select, "killed": killed, "returncode": rc,
                                "tail": out.strip().splitlines()[-1:]})
            finally:
                for rel, data in originals.items():
                    restore_and_verify(ROOT / rel, data)  # aborts loudly if the bytes differ
    out = {"killed": sum(r["killed"] for r in results), "total": len(results), "results": results,
           "restored_files_verified": True, "note": "restore verified byte-for-byte (sha256) against the "
                                                    "pre-mutation bytes"}
    write_new(out_path, json.dumps(out, indent=2))
    print(json.dumps({k: out[k] for k in ("killed", "total")}), "->", out_path)
    for r in results:
        print(("KILLED  " if r["killed"] else "SURVIVED") + "  " + r["mutation"])
    return 0 if out["killed"] == out["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
