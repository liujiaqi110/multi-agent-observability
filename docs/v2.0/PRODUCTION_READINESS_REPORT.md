# Production Readiness Report — v2.0-rc.1

**Verdict: NOT production-ready for the frozen target profile.** Gate results (GATE_MATRIX.md): G-ENG PASS (local
evidence), G-SEC INCONCLUSIVE, G-OPS FAIL, G-ALG FAIL, G-PILOT NOT RUN. Released as a local release candidate tag
`v2.0-rc.1`; no `v2.0` tag, nothing pushed.

## What is ready and verified
| Capability | Evidence |
|---|---|
| Clean bring-up from empty volumes (compose, migrations, bootstrap admin, all through public API/SDK) | production profile 28/28, staging profile 29/29 (`experiments/v2.0/logs/bringup_*.json`); ready in 71–223 s incl. image build |
| Multi-tenancy: tenants, projects, principals, RBAC, scoped tokens (hash-only), OIDC (test IdP), RLS on PostgreSQL with a non-superuser app role | `docs/v1.4/*`, PG RLS suite, bring-up isolation checks (0 cross-tenant reads/writes) |
| External agent ingest: mao-sdk (OTLP/HTTP, gzip, client redaction), LangGraph and OpenAI Agents SDK integrations | real runs on local Ollama in the bring-up (tenant A LangGraph, tenant B OpenAI Agents) |
| Durable work queue (PostgreSQL SKIP LOCKED, leases, fencing, retries, DLQ, drain, race-free cancel) | v1.3 drills, v1.6 fault drills (no loss), D-053 |
| Evaluation, sandbox (recorded) replay, privileged re-execution, release gate (PASS/FAIL/INCONCLUSIVE) | bring-up checks; D-054 fixed |
| Audit log (append-only for the app role, tenant-scoped, no secrets), value-based redaction, capture mode | bring-up + `tests/security/*` |
| Model gateway (routing, breaker, fallback, atomic budgets) | `docs/v1.5/*` |
| Metrics (bounded labels, multi-process), alert rules, runbooks | `/metrics`, `deploy/monitoring/alert_rules.yml`, `docs/v1.6/runbooks.md` |
| Backup/restore (RTO 171 s), rollback (v1.5/v1.4 images on current schema) | `docs/v1.6/backup_restore.md`, `experiments/v1.6/logs/rollback_drill.json` |
| Runtime-only production image (343 MB, non-root, refuses unsafe production config) | `experiments/v1.6/logs/ci_replica_image_job.txt` |

## What blocks production readiness
1. **Capacity** (G-OPS): SLO met only at ≈ 25 % of the frozen target load; worker throughput and synchronous span
   persistence are the bottleneck. Needs the design change listed in `docs/v1.6/defects_v1.6.md` and measurement on
   the real target host.
2. **Durability** (G-OPS): RPO 5 min requires WAL archiving / PITR (not configured).
3. **Operations evidence** (G-OPS): 168 h soak, remote CI, alert delivery and Kubernetes deployment NOT RUN.
4. **Security assurance** (G-SEC): third-party review, dependency and image CVE scans NOT RUN.
5. **Pilot** (G-PILOT): no real business usage.
6. **Algorithm** (G-ALG): automatic attribution did not meet its pre-registered gate; it is shipped experimental and
   advisory only and does not block a platform release, but must not be presented as validated.

## Recommended use of this release candidate
Internal evaluation or staging deployments on a single host, within the measured capacity, with the documented
limitations (LIMITATIONS.md) accepted by the operator.
