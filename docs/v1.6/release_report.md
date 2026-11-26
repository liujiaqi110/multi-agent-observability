# v1.6 Release Report — SRE, Performance & Deployment

Branch `feature/v1.6-sre-deployment`. Single-host reference profile (docker compose, PostgreSQL 16, Docker Desktop /
WSL2 on a Windows 11 workstation, mock model provider). Every number below comes from a file under
`experiments/v1.6/logs/`; nothing was re-run until it passed — failed and invalid attempts are kept.

## Gate decision: **G-OPS = FAIL** (v1.6 is not production-ready for the frozen target load)

| G-OPS item (AGENTS.md §9) | Evidence | Status |
|---|---|---|
| SLO / load profile frozen before measuring | `configs/v1.6/slo.yaml`, sha256 in every result file, unchanged | PASS |
| Control-plane P95 ≤ 200 ms at target load | attempt 5: 7.0–9.9 s at 100 %; ≤ 200 ms only at 25 % | **FAIL** |
| Error rate at target load ≤ 0.1 % | 20.9 % shed (0 server 5xx) | **FAIL** |
| Trace completeness ≥ 99.9 % | OTLP 100 %; work 77.7 % inside the drain window (no item lost) | **FAIL** (capacity) |
| 1 000 in-flight tasks | not reached (worker throughput ≈ 1.2 task/s) | **FAIL** |
| Soak 168 h | 20 min run (FAIL on SLO, stable: 0 5xx, no restart, no memory growth); 168 h | **NOT RUN** |
| Recovery drills (API kill, DB restart, worker partition) | no loss, no double *result*; at-least-once re-execution after lease takeover documented | PASS |
| Backup / restore, RTO ≤ 60 min | RTO 171 s (run 2; run 1 FAIL kept) | PASS |
| RPO ≤ 5 min | logical dumps only, no WAL archiving | **FAIL** (not met by this profile) |
| Rollback | v1.5 and v1.4 images against the current schema: ready, auth, query, enqueue, mixed-version execution | PASS (see caveat) |
| Monitoring: metrics, bounded labels, alert rules, runbooks | `/metrics` (multi-process aggregated, D-045), `deploy/monitoring/alert_rules.yml`, `docs/v1.6/runbooks.md`; every alert-rule metric exported (test) | PASS (definitions) |
| Alert evaluation / notification routing | no Prometheus/Alertmanager in this environment | **NOT RUN** |
| CI actually executed | remote GitHub Actions **NOT RUN** (no push authorised); local Linux replica of lint+test+image job: 253 passed / 2 skipped, image checks pass | PARTIAL |
| Kubernetes / Helm | template only, `helm lint` not available | **NOT RUN** |

**Rollback caveat:** rolling back to any commit before 076fd87 (all of v1.4 and v1.5 as tagged) re-introduces the
critical privilege escalations R3-001/R3-002. The minimum safe rollback target is 076fd87.

## Defects found and fixed in v1.6 (D-042 … D-053)
See `defects_v1.6.md`. Highlights: blocking DB I/O on the event loop (D-046), PostgreSQL connection exhaustion with
30 s pool waits (D-047), per-span OTLP transactions (D-048/b), unchecked drill steps (D-049), orphaned attempt traces
(D-050), dev tooling in the production image (D-051), platform-dependent payload-depth protection and input echo in
422 responses (D-052), cancel racing heartbeats (D-053). Each has a regression test; D-046/D-050/D-052/D-053 were
verified with a mutation (fix reverted → test fails).

## Measured capacity of this profile
25 % of the target mix (≈ 10 req/s, 1.25 task/s) within all latency SLOs; 50 % at P95 0.36–0.62 s; saturation above
that. The limiting factor is worker throughput (synchronous per-span persistence on the worker event loop) and the
Docker Desktop I/O path (≈ 1.6 ms per DB round trip, ≈ 4 ms per fsync). A Linux host was not measured.

## Tests
Windows 253 passed / 2 skipped; Linux replica 253 passed / 2 skipped (langgraph not installed in the test image,
Jaeger not running); PostgreSQL suite 10 passed; ruff clean on `src tests experiments sdk`.

## What this release does not claim
Production readiness at the frozen target load, a 168 h soak, HA / multi-host operation, executed remote CI, alert
delivery, Kubernetes deployment, real-LLM throughput or cost.
