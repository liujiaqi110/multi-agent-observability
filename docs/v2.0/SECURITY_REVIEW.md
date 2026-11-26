# Security Review (v1.3 – v1.6 code, isolated review R3)

**Nature of the review.** R3 was performed by a separate agent session with no write access to the repository, given
only the code and the threat models, and asked to find exploitable defects with reproduction scripts. It is an
*isolated* review, **not** an independent third-party review (same model family; AGENTS.md forbids calling it human
or third-party review). Third-party penetration test, container image vulnerability scan and compliance audit:
**NOT RUN**.

## Consequence for earlier gate claims
The v1.4 report claimed **G-SEC PASS (internal review)**. R3-001 and R3-002 are critical privilege escalations
(tenant admin → platform admin) that existed in v1.4. **That claim is retracted**: v1.4 as tagged did not meet
G-SEC. The fixes are in branch `feature/v1.6-sre-deployment`, commit 076fd87.

## Findings and resolution
| ID | Sev. | Finding (short) | Verified by reviewer | Resolution | Evidence |
|---|---|---|---|---|---|
| R3-001 | critical | tenant admin rotates a platform admin's tenant-scoped token → new secret with global roles | yes | roles derived only from bindings in the token's own tenant; rotation of another principal's token requires target perms ⊆ caller perms; tenant `*` tokens not rotatable by others | `test_r3_001_*`, mutation |
| R3-002 | critical | tenant admin adds platform admin as member and issues a token → platform rights | yes | same root cause as R3-001 (global `*` bindings merged into tenant tokens) | `test_r3_002_*`, mutation effective |
| R3-003 | high | `/api/v2/work kind=benchmark` bypasses `allow_fault_injection=False` | yes | API check + `BenchmarkIn` validation; worker re-checks (PermanentError) | `test_r3_003_*` ×2, mutation effective |
| R3-004 | medium | foreign OTLP `message.receive` rewrites another tenant's message by global id | yes | receive scoped to the span's trace | `test_r3_004_*`, mutation effective |
| R3-005 | medium | span name / operation / status message / error type / agent / model / link attrs not redacted | yes | all free-text fields of external spans redacted on ingest | `test_r3_005_*`, mutation effective |
| R3-006 | medium | body limit only checked Content-Length; chunked bodies unbounded | yes | pure ASGI limiter for bodies without Content-Length (`api/bodylimit.py`) | `test_r3_006_*`, mutation effective |
| R3-007 | medium | cancel of a running item whose worker died → item stuck in retry_wait | yes | reaper converts orphaned cancel requests to `cancelled` | `test_r3_007_*`, mutation effective |
| R3-008 | medium | budget can be overspent; docstring claimed it could not | yes | **partially**: docstring corrected, CJK-aware estimate; overspend by one call's estimation error remains (documented; later reservations refused) | code + docs |
| R3-009 | medium | cancelled call leaves reservation and half-open probe stuck | yes | release reservation and abandon probe on non-provider errors / cancellation | `test_r3_009_*`, mutation effective |
| R3-010 | low | per-task control budget resets on each retry (≤ max_attempts × budget) | no | **OPEN** — accepted limitation; documented in LIMITATIONS.md | — |
| R3-011 | low | OIDC path does not refuse users of disabled tenants | yes | disabled-tenant check on OIDC path | `test_r3_011_*` |
| R3-012 | low | audit gaps: platform admin cross-tenant reads, token listings | no | cross-tenant reads by global admins and credential listings audited | `test_r3_012_*` |
| R3-013 | low | annotation batch by platform admin assigns foreign traces to the admin's tenant | yes | batch tenant = the traces' single tenant, mixed → 422 | `test_r3_013_*` |
| R3-014..017 | doc | v1.2 report numbers (Holm p, Ollama FPR, unidentifiable count), missing statistics file, untracked docs | yes | corrected in v1.2 commit fccdf98 | docs/v1.2 |
| R3-018 | low | `report_v12.py` H2 verdict when Ollama run missing | yes | documented, not changed (frozen analysis script) | docs/v1.2/RELEASE_REPORT.md |

Regression suite: `tests/security/test_r3_regressions.py` (12 tests). Mutation check
(`experiments/v1.6/mutation_check_r3.py`, revert each fix and expect the test to fail): **7/7 effective**
(`experiments/v1.6/logs/mutation_check_r3.txt`). Full suite after fixes: 237 passed, 2 skipped (frontend bundle not
built; Jaeger not running) — `experiments/v1.6/logs/full_suite.txt`.

## Open security items (for v2.0 gate)
* R3-010 (low) open.
* Rate limiter is per API process; with `MAO_API_WORKERS > 1` the effective rate limit is `workers × limit`
  (`/metrics` aggregates all processes since D-045).
* No third-party review, no image CVE scan, no real enterprise IdP: NOT RUN.

## Found after R3 (by later checks, not by the reviewer)
| ID | Sev. | Found by | Finding | Resolution | Evidence |
|---|---|---|---|---|---|
| D-051 | low | building the CI replica | production image shipped dev/test tooling (pytest, ruff, bandit, playwright) | runtime-only `app` stage, CI asserts `import pytest` fails | `experiments/v1.6/logs/ci_replica_image_job.txt` |
| D-052 | medium | Linux CI replica | payload-depth protection depended on the JSON parser (3000 levels accepted on Linux); 422 responses echoed the submitted input | explicit depth/size limit; validation errors never echo input | `tests/security/test_payload_shape.py` + mutation |
| D-054 | high (availability) / isolation held | clean production bring-up | replay and benchmarks wrote rows to tenant `default`; PostgreSQL RLS refused them (no cross-tenant write happened — RLS is what caught it), replay answered 500 | rows owned by the source / submitting tenant | `tests/security/test_replay_tenancy_pg.py` (PG RLS, app role) + mutations |

## Scans (v2.0-rc.1)
* bandit (`-ll`, medium/high) on `src`: **0 findings** (`experiments/v2.0/logs/security_scans.txt`, offline container).
* repository secret scan (424 tracked files + history check for the configured API key): **0 findings**
  (`experiments/v2.0/logs/secret_scan_host.txt`).
* `pip-audit` (dependency CVEs) and container image CVE scan: **NOT RUN** (need an online vulnerability database;
  not executed in this environment).

## G-SEC verdict: **INCONCLUSIVE**
No known open critical/high finding and no successful cross-tenant access in any test, but the evidence is an isolated
agent review plus automated checks; third-party review and CVE scans were not run.
