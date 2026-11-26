"""v1.4 mutation checks: revert a security control, run the guarding test, expect FAILURE.

    [MAO_TEST_PG_URL=...] python experiments/v1.4/mutation_check.py
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
T = "tests/security/test_v14_security.py::"
MUTATIONS = [
    ("trace tenant ownership (IDOR)", "src/agent_observability/api/app.py",
     '        if not t or not p.owns(t.get("tenant_id")):\n            raise HTTPException(404, "trace not found")',
     '        if not t:  # MUTATION\n            raise HTTPException(404, "trace not found")',
     T + "test_cross_tenant_object_access_is_404_everywhere", None),
    ("list tenant filter", "src/agent_observability/api/app.py",
     '        return None if p.tenant_id == "*" else p.tenant_id\n',
     '        return None  # MUTATION\n',
     T + "test_lists_and_aggregates_are_tenant_scoped", None),
    ("OTLP cross-tenant rejection", "src/agent_observability/telemetry/otlp.py",
     '        if existing is not None and existing.get("tenant_id", "default") != tenant_id:',
     '        if False:  # MUTATION',
     T + "test_otlp_is_bound_to_the_token_tenant_and_rejects_cross_tenant_injection", None),
    ("token revocation check", "src/agent_observability/security/identity.py",
     '        if row["revoked_at"] or (row["expires_ns"] and row["expires_ns"] <= time.time_ns()):',
     '        if False:  # MUTATION',
     T + "test_token_lifecycle_revocation_expiry_scope_rotation", None),
    ("no-escalation grant rule", "src/agent_observability/security/rbac.py",
     "    return ROLES[role] <= granter.permissions",
     "    return True  # MUTATION",
     T + "test_no_role_escalation", None),
    ("queue key namespacing", "src/agent_observability/queue/store.py",
     '            idempotency_key = f"{tenant_key}/{idempotency_key}"',
     '            idempotency_key = idempotency_key  # MUTATION',
     T + "test_work_queue_isolation_and_key_namespacing", None),
    ("RLS context listener", "src/agent_observability/security/context.py",
     '    if engine.dialect.name != "postgresql" or id(engine) in _INSTALLED:',
     '    if True:  # MUTATION',
     "tests/security/test_v14_pg_rls.py::test_rls_scopes_rows_per_tenant_for_the_app_role", "pg"),
]


def main() -> int:
    bad = 0
    for name, rel, old, new, test, marker in MUTATIONS:
        if marker == "pg" and not os.environ.get("MAO_TEST_PG_URL"):
            print(f"{name}: NOT RUN (MAO_TEST_PG_URL not set)")
            continue
        p = ROOT / rel
        orig = p.read_text(encoding="utf-8")
        assert old in orig, (name, "anchor not found")
        try:
            p.write_text(orig.replace(old, new, 1), encoding="utf-8", newline="\n")
            cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", test] + (["-m", marker] if marker else [])
            r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                               env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
            last = (r.stdout.strip().splitlines() or ["?"])[-1]
            ok = "failed" in last or "error" in last
            bad += not ok
            print(f"{name}: control removed -> {'FAILS (test effective)' if ok else 'STILL PASSES (INEFFECTIVE)'} | {last}")
        finally:
            p.write_text(orig, encoding="utf-8", newline="\n")
    return bad


if __name__ == "__main__":
    raise SystemExit(main())
