# v1.4 permission matrix (source of truth: `src/agent_observability/security/rbac.py`)

Default deny. Effective permissions = union of the principal's roles in the active tenant (∩ token scopes if the
token is scoped). Tenant = the token's tenant (API tokens) or one of the user's bound tenants (OIDC; `X-MAO-Tenant`
selects among bound tenants only). Objects of another tenant answer **404**.

| permission | viewer | evaluator | operator | tenant_admin | service_account | platform_admin |
|---|---|---|---|---|---|---|
| trace:read · benchmark:read · queue:read · dataset:read | ✓ | ✓ | ✓ | ✓ | trace:read, queue:read | ✓ |
| trace:run (runs, enqueue run_task) | | | ✓ | ✓ | ✓ | ✓ |
| ingest:otlp | | | ✓ | ✓ | ✓ | ✓ |
| eval:run · attribution:run (experimental, read-only) | | ✓ | ✓ | ✓ | | ✓ |
| eval:annotate · annotation:label | | ✓ | | ✓ | | ✓ |
| replay:sandbox (event + recorded replay; no live calls, no side effects) | | ✓ | ✓ | ✓ | | ✓ |
| replay:reexecute (live re-execution, counterfactual) | | | | ✓ (audited) | | ✓ |
| benchmark:run · queue:manage | | | ✓ | ✓ | | ✓ |
| annotation:manage · token:manage · member:manage · audit:read · retention:manage · leakage_audit:read | | | | ✓ | | ✓ |
| groundtruth:read (also needs `MAO_EXPOSE_GROUND_TRUTH=1`) | | | | | | ✓ |
| tenant:manage (tenants, platform calibration aggregate) | | | | | | ✓ |

Grant rules: a granter needs `member:manage` in the tenant and can only grant a role whose permissions are a subset
of its own effective permissions; `platform_admin` only by a platform admin; service accounts are never bound
outside their home tenant. Token issuance: the target's permissions and the requested scopes must be ⊆ the
issuer's. Fault injection (`/api/runs` with faults, `/api/benchmarks`) is refused when
`MAO_ALLOW_FAULT_INJECTION=0` (production default).

Legacy modes (development only): no credentials configured → `dev_anonymous` platform admin; `MAO_API_TOKEN` →
`legacy_static` platform admin. Both are refused in `MAO_ENV=production`.
