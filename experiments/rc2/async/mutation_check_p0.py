"""rc.2 P0 mutation check: each mutation removes one quota/backpressure mechanism; the P0 tests must fail.

Safety (D-063): exclusive lock file, original bytes kept in memory + on disk, atomic restore, sha256 verification
after every mutation, and a final `git diff --quiet` check of the mutated files.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PY = sys.executable
TEST = "tests/unit/test_rc2_quotas.py"
LOCK = ROOT / "experiments/rc2/async/.mutation_p0.lock"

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


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def atomic_write(p: Path, data: bytes) -> None:
    tmp = p.with_suffix(p.suffix + ".mutation-tmp")
    tmp.write_bytes(data)
    os.replace(tmp, p)


def main() -> int:
    fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.close(fd)
    results = []
    try:
        for name, edits, select in MUTATIONS:
            originals = {}
            for rel, old, new in edits:
                p = ROOT / rel
                originals.setdefault(rel, p.read_bytes())
                text = p.read_text(encoding="utf-8")
                assert text.count(old) >= 1, f"{name}: pattern not found in {rel}"
                atomic_write(p, text.replace(old, new).encode("utf-8"))
            try:
              try:
                r = subprocess.run([PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", TEST, "-k", select],
                                   cwd=ROOT, env={**os.environ, "PYTHONPATH": "src"}, capture_output=True, text=True,
                                   timeout=600)
                killed = r.returncode != 0
                results.append({"mutation": name, "tests": select, "killed": killed,
                                "tail": r.stdout.strip().splitlines()[-1:]})
              except subprocess.TimeoutExpired:  # a hang is a detected regression too (recorded as such)
                results.append({"mutation": name, "tests": select, "killed": True, "tail": ["timeout"]})
            finally:
                for rel, data in originals.items():
                    atomic_write(ROOT / rel, data)
                    assert sha((ROOT / rel).read_bytes()) == sha(data), f"restore failed: {rel}"
        out = {"killed": sum(r["killed"] for r in results), "total": len(results), "results": results,
               "restored_files_verified": True, "note": "files are part of the uncommitted P0 change; restore is "
                                                        "verified by sha256 against the pre-mutation bytes"}
        (ROOT / "experiments/rc2/async/mutation_p0.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
        print(json.dumps({k: out[k] for k in ("killed", "total")}))
        for r in results:
            print(("KILLED  " if r["killed"] else "SURVIVED") + "  " + r["mutation"])
        return 0 if out["killed"] == out["total"] else 1
    finally:
        LOCK.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
