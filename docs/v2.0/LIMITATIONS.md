# Known Limitations (v2.0 release candidate)

This list is part of the release; a deployment decision must take it into account. Items marked **NOT RUN** were not
executed at all and must not be read as passed.

## Algorithm (G-ALG = FAIL, v1.2)
* Automatic root-cause attribution did not meet the pre-registered gate (H1/H2 not supported, clean FPR 10.3 % mock /
  31.3 % local LLM, non-fatal misattribution 23.8 %). It is shipped **experimental, read-only, advisory**: it never
  triggers an action and the UI labels it as such.
* Blind human annotation: **NOT RUN** (no independent annotators). Same-model sessions are not counted as human review.
* DeepSeek full evaluation: **NOT RUN (BLOCKED: no paid budget)**; only a ≤ 60-call smoke.
* The benchmark under-represented multi-root and unidentifiable faults (0 and 2 tasks): no claim about them.

## Security
* Isolated agent review only; third-party penetration test, image CVE scan, compliance audit: **NOT RUN**.
* R3-010 (low): a task's control budget resets on each retry (total ≤ max_attempts × budget).
* R3-008 (medium, partial): a model call may overspend its budget by that call's estimation error; later
  reservations are then refused.
* OIDC verified only against a local test IdP; browser login flow (authorization code + PKCE) not implemented — users
  bring a bearer JWT. Real enterprise IdP integration: **NOT RUN**.
* Audit log is append-only at the application level, not tamper-proof against the database owner.
* Rate limiting is in-memory per API process (D-045): effective limit = `MAO_API_WORKERS × limit`; no shared limiter
  across replicas.

## Operations
* Reference profile is single host (docker compose). Helm chart is a template: `helm lint`/install **NOT RUN**
  (no Kubernetes cluster). No HA PostgreSQL, no automated failover.
* Remote CI (GitHub Actions definition exists): **NOT RUN** (no push authorised).
* Alert rules exist; Prometheus/Alertmanager evaluation and notification routing: **NOT RUN** (not in this
  environment). Only the presence of the referenced metric series is checked.
* Soak duration far below the 168 h target in AGENTS.md (actual duration in PERFORMANCE_REPORT.md).
* Load tests use the mock provider: numbers say nothing about real-LLM throughput or cost.
* Backup/restore drill is logical (`pg_dump`/`pg_restore`) on a single host; PITR/WAL archiving not configured.

## Integration
* SDK: Python only (`mao-sdk 0.1.0`); verified integrations LangGraph and OpenAI Agents SDK on local Ollama only.
* No real business pilot: **PILOT NOT RUN** (G-PILOT cannot pass without a real user and real workload).

## Added for v2.0-rc.1
* **At-least-once execution**: after a lease takeover the abandoned attempt may still run to completion (seen in the
  fault drills: 2 of 6). Results are fenced (one authoritative result), but handlers with external side effects must
  use idempotency keys. Abandoned attempts are marked (`work_attempt`, status `abandoned`, D-050).
* **Rollback floor**: never roll back below commit 076fd87 — older images contain the critical R3-001/R3-002
  privilege escalations.
* **Capacity**: SLO met at ≈ 25 % of the frozen target load only (PERFORMANCE_REPORT.md).
* **Release gate on small benchmarks** returns INCONCLUSIVE (6-task staging bring-up) — by design, not a pass.
* Dependency / image CVE scans NOT RUN; remote CI NOT RUN (local Linux replica only).
