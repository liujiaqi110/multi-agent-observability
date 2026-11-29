# Risk register

Status as of v2.0-rc.1 → rc.2 work (2026-11-29). Earlier statuses are kept in the *History* column (never
overwritten); evidence paths are relative to the repository root.

| ID | Risk | Severity | Owner/version | Mitigation | Status | History |
|---|---|---|---|---|---|---|
| R-001 | Ground-truth endpoint visible to any authenticated user/UI breaks blind annotation and label isolation | high | v1.2 P4 / v1.4 | GT endpoint disabled by default (`MAO_EXPOSE_GROUND_TRUTH`), permission-gated; bring-up checks 403 in production profile | mitigated | open (v1.2) → mitigated (v1.4; re-verified in v2.0 bring-up) |
| R-002 | Benchmark tasks written by the same agent that writes the attributor → not truly independent | high | v1.2 | eval templates by an isolated subagent; labelled "procedurally isolated synthetic" | accepted (residual) | open (v1.2) |
| R-003 | Synthetic FactProvider correlated with tool data by construction | medium | v1.2 | independent perturbations, pre-registered, labelled synthetic | accepted (residual) | open (v1.2) |
| R-004 | Paid DeepSeek budget not authorized | medium | v1.2 | DeepSeek full runs BLOCKED; local Ollama evidence only | blocked (external) | open (v1.2) |
| R-005 | No human annotators → G-ALG cannot PASS | high | v1.2 | HUMAN_ANNOTATION = NOT RUN; tooling delivered | blocked (external) | — |
| R-006 | In-process worker loses/duplicates jobs on crash | high | v1.3 | PostgreSQL queue, lease + heartbeat + fencing, DLQ; fault drills (no loss), D-050, D-053 | mitigated (residual: at-least-once re-execution after takeover, documented) | open (v1.2 register) → mitigated in v1.3, re-verified v1.6 |
| R-007 | Single shared static token, no tenant isolation | critical | v1.4 | tenants/RBAC/hashed tokens/RLS; R3-001/002 privilege escalations fixed in 076fd87 | mitigated (residual R3-010 low) | open → "G-SEC PASS" claimed in v1.4 → **claim retracted** after R3 (critical escalations) → fixed 076fd87 |
| R-008 | No remote CI / push authorization | medium | v1.6 | local Linux CI replica | blocked (external) | — |
| R-009 | No real enterprise pilot | high | v2.0 | PILOT NOT RUN | blocked (external) | — |
| R-010 | 168 h soak and multi-node HA not executable in session time | medium | v1.6 | short soak reported with real duration; 168 h runner with checkpoints (rc.2) | open | blocked (v1.6) |
| R-011 | Context/session limits interrupt long work | medium | all | STATUS.md breakpoint | ongoing | — |
| R-012 | Capacity: SLO met only at ≈ 25 % of the frozen target load | high | v1.6 → rc.2 | profiling-driven optimisation, frozen targets unchanged | open | found v1.6 attempt 5 |
| R-013 | RPO 5 min not achievable with logical dumps only | high | v1.6 → rc.2 | WAL archiving + PITR, measured | open | found v1.6 backup drill |
| R-014 | Dependency / image CVEs unknown (scans not run) | high | rc.2 | pip-audit, pnpm audit, Trivy, Syft SBOM, Gitleaks | open | NOT RUN in rc.1 |
| R-015 | Rolling back below 076fd87 re-introduces critical escalations | high | v1.6 | documented rollback floor; regression + mutation tests | mitigated (procedural) | found v1.6 rollback drill |
| R-016 | Docker Desktop / WSL2 I/O (≈ 1.6 ms round trip, ≈ 4 ms fsync) distorts performance numbers | medium | v1.6 | report profile explicitly; Linux host measurement needs external resource | open | — |
| R-017 | Kubernetes / Helm never executed | medium | v1.6 → rc.2 | local cluster verification | open | template only (v1.6) |
| R-018 | Alert rules never evaluated, no delivery path | medium | v1.6 → rc.2 | local Prometheus + Alertmanager + local webhook receiver | open | NOT RUN (v1.6) |
