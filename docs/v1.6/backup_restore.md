# Backup and Restore (v1.6, single-host reference profile)

## Procedure (verified by `experiments/v1.6/backup_restore_drill.py`)
1. **Quiesce writers for a count-verifiable backup**: `docker compose -p <project> stop worker` (queued items stay in
   PostgreSQL; verified: 3587 queued items survived the stop and resumed). `pg_dump` itself is snapshot-consistent and
   can run online; stopping writers is only needed to compare row counts.
2. **Dump** both databases with the owner role: `pg_dump -U mao -Fc -d mao` and `-d mao_ground_truth`.
3. **Prepare a NEW instance** (never restore over the running one): create the application role and the ground-truth
   database **one statement per call** (D-049):
   `CREATE ROLE mao_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD '<from secret store>'` and
   `CREATE DATABASE mao_ground_truth OWNER mao`.
4. **Restore** with `pg_restore -U mao -d <db> --exit-on-error` for both databases.
5. **Verify** before switching traffic: row counts of the 14 core tables equal the source, RLS policies present
   (13 `mao_*`), the application role sees one tenant's rows with the tenant context set and **none** with an unknown
   tenant, and the application role cannot delete audit rows.
6. Point `MAO_DB_URL` / `MAO_GROUND_TRUTH_DB_URL` at the new instance, start API and workers, check `/api/ready`.

## Measured (2026-11-27, Docker Desktop / WSL2, data after the soak test)
| Item | Value |
|---|---|
| Data | 16 176 traces, 377 719 spans, 337 929 events, 10 288 work items, 19 865 audit rows; dump 57.7 MB |
| dump / restore / verify | 55 s / 98 s / 18 s |
| **RTO (measured, excl. traffic switch)** | **171 s** |
| Row counts equal (14 tables) | yes |
| RLS policies restored | 13 |
| App role: tenant `load` / unknown tenant | 16 173 / 0 rows |
| App role DELETE on audit_log | refused (permission denied) |
| RPO | = interval between dumps. **The 5-minute RPO target is NOT met** by this profile (no WAL archiving / PITR) |

## Drill history (kept, not overwritten)
* Run 1 (`logs/backup_restore_run1_failed.json`): **FAIL** — the drill sent `CREATE ROLE ...; CREATE DATABASE ...` in one
  `psql -c`; `CREATE DATABASE` cannot run in that implicit transaction, nothing was created, and the step's exit code
  was not checked (D-049). Main-database rows were still restored and counts matched, but the GRANT failed, the
  ground-truth database was not restored and the application-role checks could not run.
* Run 2 (`logs/backup_restore.json`): **PASS** with the fixed drill (one statement per call, every step asserted).

## Not covered
Point-in-time recovery, WAL archiving, off-host/encrypted backup storage, backup of secrets (they live in the secret
store, not in the database), restore across PostgreSQL major versions: **NOT RUN**.
