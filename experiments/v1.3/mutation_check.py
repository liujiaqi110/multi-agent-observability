"""Mutation checks for v1.3 regression tests: revert a fix, run the test that guards it, expect FAILURE.

    MAO_TEST_PG_URL=... MAO_TEST_PG_CONTAINER=mao-pg-test python experiments/v1.3/mutation_check.py
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MUTATIONS = [
    ("D-027 schema lock", "src/agent_observability/storage/store.py",
     '    if engine.dialect.name != "postgresql":\n        yield\n        return\n',
     "    if True:  # MUTATION: lock disabled\n        yield\n        return\n",
     "tests/integration/test_v13_pg.py::test_pg_multi_worker_exactly_one_success_and_no_duplicate_side_effects", "pg"),
    ("fencing on worker writes", "src/agent_observability/queue/store.py",
     '        return and_(s.work_items.c.id == item_id, s.work_items.c.fencing_token == token,\n'
     '                    s.work_items.c.status == "running")',
     '        return and_(s.work_items.c.id == item_id)  # MUTATION: no fencing',
     "tests/integration/test_v13_queue.py::test_claim_complete_and_stale_token_rejected", None),
    ("claim CAS on version", "src/agent_observability/queue/store.py",
     "                    s.work_items.c.id == r[\"id\"], s.work_items.c.version == r[\"version\"],\n"
     "                    s.work_items.c.status.in_(CLAIMABLE))).values(",
     "                    s.work_items.c.id == r[\"id\"])).values(  # MUTATION: no CAS",
     "tests/integration/test_v13_queue.py::test_claim_complete_and_stale_token_rejected", None),
    ("side-effect-unknown never retried", "src/agent_observability/queue/worker.py",
     "            if isinstance(exc, SideEffectUnknown):",
     "            if False:  # MUTATION",
     "tests/integration/test_v13_queue.py::test_worker_outcomes", None),
]


def main() -> int:
    bad = 0
    for name, rel, old, new, test, marker in MUTATIONS:
        p = ROOT / rel
        orig = p.read_text(encoding="utf-8")
        assert old in orig, (name, "anchor not found")
        try:
            p.write_text(orig.replace(old, new, 1), encoding="utf-8", newline="\n")
            cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", test]
            if marker:
                cmd += ["-m", marker]
            r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                               env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
            last = (r.stdout.strip().splitlines() or ["?"])[-1]
            ok = r.returncode != 0 and "passed" not in last.split(",")[0] or "failed" in last
            bad += not ok
            print(f"{name}: fix reverted -> {'FAILS (test effective)' if ok else 'STILL PASSES (INEFFECTIVE)'} | {last}")
        finally:
            p.write_text(orig, encoding="utf-8", newline="\n")
    return bad


if __name__ == "__main__":
    sys.exit(main())
