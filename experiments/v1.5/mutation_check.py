"""v1.5 mutation checks: remove a control, run the guarding test, expect FAILURE."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ING = "tests/integration/test_v15_ingest_sdk.py::"
G = "tests/integration/test_v15_gateway.py::"
MUTATIONS = [
    ("D-036 event sequence assignment", "src/agent_observability/storage/store.py",
     '                    if any(not e.get("sequence") for e in evs):', '                    if False:  # MUTATION',
     ING + "test_external_events_redaction_and_message_edges", None),
    ("D-037 ingest redaction", "src/agent_observability/telemetry/otlp.py",
     '                row[k] = safe_payload(row[k])', '                row[k] = row[k]  # MUTATION',
     ING + "test_external_events_redaction_and_message_edges", None),
    ("gzip decompression bound", "src/agent_observability/api/app.py",
     "                body = d.decompress(body, OTLP_MAX_BYTES + 1)  # bounded: no decompression bomb",
     "                body = d.decompress(body)  # MUTATION", ING + "test_gzip_bomb_is_rejected_without_materialising_it", None),
    ("OTLP rate limit", "src/agent_observability/api/app.py",
     "        wait = otlp_limiter.take(p.token_id or p.id)", "        wait = 0  # MUTATION",
     ING + "test_gzip_bomb_encodings_and_rate_limit", None),
    ("boundary-safe fallback", "src/agent_observability/gateway/core.py",
     "        bad = [f for f in fallbacks or [] if routes[f].boundary != bnd]", "        bad = []  # MUTATION",
     G + "test_fallback_only_within_the_same_data_boundary", None),
    ("atomic budget condition", "src/agent_observability/gateway/core.py",
     "                (b.limit_tokens.is_(None)) | (b.spent_tokens + b.reserved_tokens + est_tokens <= b.limit_tokens),",
     "                True,  # MUTATION", "tests/integration/test_v15_pg_budget.py", "pg"),
    ("D-038 gate undecided -> INCONCLUSIVE", "src/agent_observability/benchmark/gate.py",
     '        if not keys or (g["role"] in ("target", "non_target") and coverage < min_cov):',
     '        if not keys:  # MUTATION', G + "test_gate_undecided_target_metric_is_inconclusive_not_pass", None),
    ("handoff receiver set at span end", "sdk/python/mao_sdk/integrations/openai_agents.py",
     '                s.set_attribute("mao.receiver_agent_id", to)', '                pass  # MUTATION',
     "experiments/v1.5/framework_e2e.py", "real"),
]


def main() -> int:
    bad = 0
    for name, rel, old, new, test, marker in MUTATIONS:
        if marker == "pg" and not os.environ.get("MAO_TEST_PG_URL"):
            print(f"{name}: NOT RUN (MAO_TEST_PG_URL not set)")
            continue
        if marker == "real":
            print(f"{name}: NOT RUN by this script (covered only by the real-model E2E run)")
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
