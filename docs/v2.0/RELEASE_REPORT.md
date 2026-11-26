# Release Report — v2.0-rc.1 (local tag, not pushed)

Branch `feature/v2.0-production-release` = v1.6 line + merged v1.2 results. Base: v1.1 (`627f68c`). Roadmap and
constraints: `docs/roadmap/AGENTS_v1.2-v2.0.md`.

## Versions delivered on the way
| Version | Content | Gate / status | Report |
|---|---|---|---|
| v1.2 | independent fault-attribution validation (benchmark v3, pre-registration, interventions, stats) | G-ALG **FAIL**; tag `v1.2-research` | `docs/v1.2/RELEASE_REPORT.md` |
| v1.3 | production runtime: PostgreSQL queue, leases, fencing, DLQ, migrations ledger, prod compose | drills PASS | `docs/v1.3/` |
| v1.4 | security & governance: tenancy, RBAC, tokens, OIDC, RLS, audit, redaction | original G-SEC PASS **retracted** (R3-001/002) | `docs/v1.4/release_report.md` |
| v1.5 | SDK + LangGraph / OpenAI Agents integrations, OTLP hardening, model gateway | real-framework E2E PASS | `docs/v1.5/` |
| v1.6 | SRE: metrics, SLO, load/soak, drills, backup/restore, rollback, CI definition, Helm template | G-OPS **FAIL** | `docs/v1.6/release_report.md` |
| v2.0-rc.1 | clean bring-up E2E, gate matrix, readiness/security/performance/pilot reports | see below | this directory |

## v2.0 gates
G-ENG **PASS** (local) · G-SEC **INCONCLUSIVE** · G-OPS **FAIL** · G-ALG **FAIL** · G-PILOT **NOT RUN**
(`GATE_MATRIX.md`). Hence a release candidate, not `v2.0`.

## Defects found during the v1.6–v2.0 verification (all fixed, with regression tests)
D-042 … D-054 (`docs/v1.6/defects_v1.6.md`, `SECURITY_REVIEW.md`); the clean bring-up itself found D-054 (replay
broken under RLS) — run 1 FAIL is kept (`experiments/v2.0/logs/bringup_prod_run1_FAIL.out`).

## Final test state
Windows 253 passed / 2 skipped; Linux replica 253 / 2; PostgreSQL suite 12 passed; ruff clean; bandit clean;
secret scan clean; clean bring-up 28/28 (production) and 29/29 (staging).

## Not done / not claimed
Push, remote CI, publication, production deployment, pilot, third-party review, CVE scans, 168 h soak, HA, Kubernetes,
human annotation, paid-LLM evaluation (all NOT RUN).
