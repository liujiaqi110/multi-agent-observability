# v1.4 release report — Enterprise Security & Governance

Branch `feature/v1.4-security-governance` (worktree `E:\AI\mao-v13`), based on v1.3 `a1836ee`. Local only.

## Delivered
* **Identity model**: tenants, projects (+environment), principals (users with OIDC issuer/subject; tenant-bound
  service accounts), role bindings, API tokens (hash-only, scopes, expiry, revocation, rotation, last use), audit log;
  migration 4 (pre-v1.4 data → tenant `default`).
* **RBAC** (`security/rbac.py`, `docs/v1.4/permission_matrix.md`): six roles, default deny, server-side check on every
  route, no-escalation grant rule, scoped tokens.
* **Tenant isolation**: tenant derived from credentials (never from the payload); ownership check on every
  object route (404 for foreign objects); tenant filters on lists, counts, stats, benchmarks, queue, annotations,
  retention, audit; OTLP bound to the token tenant with rejection of foreign trace ids / colliding span ids;
  per-tenant namespacing of queue and side-effect idempotency keys; async worker propagates the item tenant.
* **PostgreSQL RLS** (migration 5) as defence in depth on traces, child tables (EXISTS on traces), benchmark runs,
  annotation items, work items; audit log INSERT/SELECT only; non-superuser application role `mao_app`
  (`deploy/init-app-role.sh`), owner role used only by the migrate job.
* **OIDC** resource-server validation (PyJWT + configured JWKS; RS256/ES256; iss/aud/exp/nbf/iat), tenant from
  bindings, `X-MAO-Tenant` selection among bound tenants only. Browser login flow not implemented (UI uses tokens).
* **Audit**: every mutating request and every denial (actor, tenant, action = route template, object, result,
  status, request id), ground-truth reads and cross-tenant admin reads; `GET /api/audit-log` tenant-scoped.
* **Data governance**: value-based secret redaction (tokens, keys, JWT, private keys, Luhn cards, e-mail),
  `MAO_CAPTURE_PAYLOADS=metadata`, tenant-scoped retention; runbook and policy in `data_governance_and_runbook.md`.
* **Production safety**: production refuses legacy shared token, missing auth mode/OIDC settings, fault injection
  enabled, exposed ground truth; `mao admin bootstrap` prints the first platform-admin token once.
* Attribution endpoints now flag results `experimental` (v1.2 algorithm gate FAIL; read-only).

## Defects found and fixed
| ID | Severity | Finding | Fix | Evidence |
|---|---|---|---|---|
| D-032 | critical | OTLP ingest appended spans to an existing trace of ANY tenant (cross-tenant injection) and span-id collisions silently dropped another tenant's spans | tenant-bound ingest, rejection of foreign traces/colliding spans | OTLP test + mutation |
| D-033 | high | queue and side-effect idempotency keys were global (cross-tenant collision could return another tenant's result) | per-tenant namespaces | tests + mutation |
| D-034 | high | ground-truth, calibration and v1.1 job/legacy endpoints were readable by any token holder | permission-gated (platform scope) | permission tests |
| D-031 | medium (tooling) | heredoc patch again produced a literal backspace in a test regex (vacuous test) | fixed with chr(92); repository hygiene test fails on any control character | `tests/unit/test_repo_hygiene.py` |

## Tests (actual runs)
| Suite | Result |
|---|---|
| Offline full suite (worktree, after the security refactor) | 206 passed, 2 skipped (frontend not built in worktree; Jaeger not running) — re-run before commit |
| `tests/security/test_v14_security.py` | 15 passed |
| PostgreSQL: `test_v13_pg.py` + `test_v14_pg_rls.py` (isolated container) | 8 passed (`experiments/v1.4/logs/pg_suite.txt`) |
| Mutation checks (`experiments/v1.4/mutation_check.py`) | 7/7 controls: test FAILS when the control is removed |
| pip-audit (venv) | 0 known vulnerabilities |
| bandit (src) | 0 high / 0 medium; 42 low reviewed (false positives / intended use) |
| Secret scan (tracked files + full history) | 0 findings; configured DeepSeek key absent |
| SBOM | CycloneDX 1.6, 97 components (`experiments/v1.4/scans/sbom.cdx.json`; dev venv incl. dev deps) |
| Container image scan | NOT RUN (no scanner installed) |
| Production-stack E2E with `mao_app` role | see section below |
| External penetration test / third-party review | NOT RUN |

## Production-stack E2E
Pending at the time this section was first written; filled in from `experiments/v1.4/logs/prod_security_smoke.json`
after the run.
