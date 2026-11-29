"""Mutation checks for rc.2 fixes: revert each fix, run its regression test, expect FAILURE. Same method as
experiments/v1.6/mutation_check_r3.py. Writes nothing; prints one line per mutation (exit code = #ineffective)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MUTATIONS = [
    ("D-056 API docs off in production", "src/agent_observability/api/app.py",
     '    docs = ctx.settings.expose_api_docs  # D-056\n', '    docs = True  # MUTATION\n',
     "tests/security/test_api_docs_exposure.py::test_docs_and_schema_are_not_served_when_disabled"),
    ("D-057 hardening middleware registered", "src/agent_observability/api/app.py",
     "    app.add_middleware(HardeningMiddleware, json_limit=settings.max_request_bytes)  # D-057 (inside the body limit)\n",
     "", "tests/security/test_input_hardening.py"),
    ("D-057 NUL in JSON bodies refused", "src/agent_observability/api/hardening.py",
     '        if b"\\x00" in body or _NUL_ESCAPE.search(body):\n', '        if False:  # MUTATION\n',
     "tests/security/test_input_hardening.py::test_nul_in_query_path_and_json_body_is_a_400"),
]


def main() -> int:
    sys.path.insert(0, str(ROOT / "experiments"))
    from mutation_guard import atomic_write, exclusive_run, restore_and_verify  # D-063

    with exclusive_run():
        return _main(atomic_write, restore_and_verify)


def _main(atomic_write, restore_and_verify) -> int:
    bad = 0
    for name, rel, old, new, test in MUTATIONS:
        p = ROOT / rel
        orig = p.read_text(encoding="utf-8")
        assert old in orig, (name, "anchor not found")
        try:
            atomic_write(p, orig.replace(old, new, 1))
            try:  # rc.2: a mutated test that hangs must not hang the whole check (counted as caught, reported)
                r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", test], cwd=ROOT,
                                   capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
                                   timeout=240)
                last = (r.stdout.strip().splitlines() or ["?"])[-1]
            except subprocess.TimeoutExpired:
                last = "error: test timed out after 240 s (hang)"
            ok = "failed" in last or "error" in last
            bad += not ok
            print(f"{name}: fix reverted -> {'FAILS (test effective)' if ok else 'STILL PASSES (INEFFECTIVE)'} | {last}")
        finally:
            restore_and_verify(p, orig)
    return bad


if __name__ == "__main__":
    raise SystemExit(main())
