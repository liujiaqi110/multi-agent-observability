"""Mutation checks for the R3 review fixes: revert the fix, run its regression test, expect FAILURE."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
T = "tests/security/test_r3_regressions.py::"
MUTATIONS = [
    ("R3-001/002 token roles only from the token's tenant", "src/agent_observability/security/identity.py",
     '        roles = {b[1] for b in binds if b[0] == row["tenant_id"]}',  # rc.2: shared sync/async decision
     '        roles = {b[1] for b in binds if b[0] in (row["tenant_id"], "*")}  # MUTATION',
     T + "test_r3_002_issuing_a_tenant_token_for_a_platform_admin_gives_only_tenant_roles"),
    ("R3-003 v2 benchmark fault-injection switch", "src/agent_observability/api/app.py",
     "            if not settings.allow_fault_injection:\n                return JSONResponse({\"error\": {\"code\": \"fault_injection_disabled\",",
     "            if False:  # MUTATION\n                return JSONResponse({\"error\": {\"code\": \"fault_injection_disabled\",",
     T + "test_r3_003_v2_queue_cannot_bypass_fault_injection_switch"),
    # rc.2 (ADR-003): the OTLP receipt path moved to telemetry/otlp.py tx_record_messages
    ("R3-004 message receive scoped to the trace", "src/agent_observability/telemetry/otlp.py",
     """        elif row["span_kind"] == "message.receive":
            yield ("none", update(sch.messages).where(and_(sch.messages.c.message_id == mid,
                                                           sch.messages.c.trace_id == row["trace_id"]))""",
     """        elif row["span_kind"] == "message.receive":
            yield ("none", update(sch.messages).where(sch.messages.c.message_id == mid)  # MUTATION""",
     T + "test_r3_004_foreign_receive_span_cannot_complete_another_tenants_message"),
    ("R3-005 free-text redaction on ingest", "src/agent_observability/telemetry/otlp.py",
     '                row[k] = redact(row[k])[:512]', '                row[k] = row[k]  # MUTATION',
     T + "test_r3_005_free_text_span_fields_are_redacted_on_ingest"),
    ("R3-006 chunked body limit", "src/agent_observability/api/bodylimit.py",
     "            if total > limit:", "            if False:  # MUTATION", T + "test_r3_006_chunked_bodies_are_bounded"),
    ("R3-007 reaper converges orphaned cancels", "src/agent_observability/queue/store.py",
     '            elif r["cancel_requested"] and (r["status"] != "running" or (r["lease_expires_ns"] or 0) <= t):',
     '            elif False:  # MUTATION', T + "test_r3_007_cancel_of_an_orphaned_running_item_converges"),
    ("R3-009 release reservation on cancellation", "src/agent_observability/gateway/core.py",
     "                    route.breaker.abandon_probe()\n                    if self.budgets:\n                        self.budgets.release(rid)\n                    raise",
     "                    raise  # MUTATION", T + "test_r3_009_cancelled_call_releases_reservation_and_probe"),
]


def main() -> int:
    sys.path.insert(0, str(ROOT / "experiments"))
    from mutation_guard import (  # D-063/D-071
        atomic_write,
        exclusive_run,
        read_exact,
        restore_and_verify,
        run_tests,
    )

    with exclusive_run():
        return _main(atomic_write, restore_and_verify, read_exact, run_tests)


def _main(atomic_write, restore_and_verify, read_exact, run_tests) -> int:
    bad = 0
    for name, rel, old, new, test in MUTATIONS:
        p = ROOT / rel
        orig = read_exact(p)  # D-071: no newline translation
        assert old in orig, (name, "anchor not found")
        try:
            atomic_write(p, orig.replace(old, new, 1))
            # rc.2: a mutated test that hangs must not hang the whole check (counted as caught, reported);
            # D-071: output decoded as UTF-8 whatever the console code page
            _, out = run_tests([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", test], cwd=ROOT,
                               env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, timeout=240)
            last = ([ln for ln in out.strip().splitlines() if ln.strip()] or ["?"])[-1]
            ok = "failed" in last or "error" in last
            bad += not ok
            print(f"{name}: fix reverted -> {'FAILS (test effective)' if ok else 'STILL PASSES (INEFFECTIVE)'} | {last}")
        finally:
            restore_and_verify(p, orig)
    return bad


if __name__ == "__main__":
    raise SystemExit(main())
