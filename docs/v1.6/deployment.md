# v1.6 deployment, upgrade and rollback

## Profiles
| Profile | Artefact | Status |
|---|---|---|
| Single-host private deployment | `docker-compose.prod.yml` (migrate job → API + N workers, PostgreSQL, non-superuser app role, loopback port) | exercised (smoke, security E2E, load, drills) — **not HA** |
| Kubernetes | `deploy/helm/mao` (API Deployment with readiness/liveness, rolling update maxUnavailable 0, PDB, worker Deployment with grace > drain, pre-install/upgrade migration Job, NetworkPolicy, secrets by reference, non-root) | **TEMPLATE — NOT RUN** (no cluster, `helm lint` not installed) |
| External managed PostgreSQL HA / replication | operator responsibility | NOT RUN |

## Upgrade (expand/contract)
1. Take a backup (`pg_dump -Fc` of `mao` and `mao_ground_truth`, see backup_restore.md).
2. Run the new image's `mao db migrate` (additive migrations only in this release line; ledger + advisory lock).
3. Roll API and workers (stateless; workers drain on SIGTERM within `--grace`, leases released).
4. Watch `/api/ready`, `mao_http_requests_total{status_class="5xx"}`, queue age.

## Rollback
* **Code**: redeploy the previous image tag. All migrations up to v1.6 are additive, so older code runs against the
  newer schema (it ignores added tables/columns). **Drilled** (`experiments/v1.6/rollback_drill.py`,
  `logs/rollback_drill.json`): the v1.5 (e8d912f) and v1.4 (03ae1ed) images served readiness, token auth, trace
  queries and enqueue against schema head 6, and current workers executed what the old API enqueued.
  **Security:** never roll back below 076fd87 — older images contain the critical R3-001/R3-002 privilege escalations.
* **Data**: restore the pre-upgrade dump into a NEW instance, verify (counts, RLS policies, app-role reads), then
  switch the connection strings. Never restore over the running database.

## Image
Non-root user `mao`; `.dockerignore` excludes `.env`, SQLite files, dumps and experiment runs; SBOM via
`cyclonedx-py` (`experiments/v1.4/scans/sbom.cdx.json`, dev venv); container image vulnerability scan NOT RUN.
Reproducibility: dependencies are version-ranged in `pyproject.toml` (no lock file for Python yet: residual risk);
the frontend uses `pnpm-lock.yaml`.
