# v2.0 Gate Matrix

Each gate is reported separately; no averaging (AGENTS.md §10). Verdicts: PASS, FAIL, INCONCLUSIVE (evidence
insufficient), NOT RUN (could not be executed). Evidence paths are relative to the repository root.

| Gate | Verdict | Decisive evidence | What blocks a PASS |
|---|---|---|---|
| **G-ENG** engineering release | **PASS** (local evidence) | full suite Windows 253 passed / 2 skipped and Linux replica 253 / 2 (`experiments/v1.6/logs/full_suite_d054.txt`, `ci_replica_linux_run4.txt`); PG suite 12 passed; clean bring-up from empty volumes, production profile 28/28 (`experiments/v2.0/logs/bringup_20261127T073714.json`) and staging profile 29/29 (`bringup_20261127T073945.json`); migration ledger; rollback drill PASS | remote CI not executed (counted under G-OPS) |
| **G-SEC** security | **INCONCLUSIVE** | isolation negatives in unit, PG-RLS and real-stack tests (0 successful cross-tenant reads/writes); isolated review R3: 2 critical + 1 high + 6 medium found and fixed, mutation 7/7; D-052/D-054 found by later checks and fixed; bandit (medium/high) clean, secret scan 0 findings (`experiments/v2.0/logs/security_scans.txt`, `secret_scan_host.txt`) | third-party review, dependency CVE audit (pip-audit) and image CVE scan **NOT RUN**; only an isolated agent review (not independent, not human); one low finding open (R3-010) |
| **G-OPS** operations | **FAIL** | `docs/v1.6/release_report.md`: SLO met only at 25 % of the frozen target load; RPO 5 min not met; soak 20 min instead of 168 h | target-load capacity, WAL archiving/PITR, 168 h soak, remote CI, alert delivery, Kubernetes — FAIL or NOT RUN |
| **G-ALG** algorithm | **FAIL** | `docs/v1.2/RELEASE_REPORT.md`: H1/H2 not supported, clean FPR 10.3 % / 31.3 %, blind human annotation NOT RUN | a new held-out benchmark and real annotators; attribution stays experimental and read-only (it never blocks or triggers anything) |
| **G-PILOT** real pilot | **NOT RUN** | `docs/v2.0/PILOT_REPORT.md` | no authorised real business integration, real users or real traffic |

## Consequence
G-OPS FAIL, G-SEC INCONCLUSIVE, G-ALG FAIL, G-PILOT NOT RUN → **no production-ready claim, no `v2.0` tag.** The
release is tagged locally as **`v2.0-rc.1`** (release candidate). Nothing is pushed or published.

## Scope the evidence supports
A single-host, privately deployed AgentOps platform for **evaluation and staging use** at ≈ 25 % of the frozen target
load (≈ 10 req/s mixed, ≈ 1.25 task/s on the reference workstation), with multi-tenant isolation verified on
PostgreSQL RLS, token/OIDC authentication, audit, OTLP ingest from LangGraph and OpenAI Agents SDK, rule evaluation,
sandbox replay and backup/restore/rollback procedures that were actually drilled.
