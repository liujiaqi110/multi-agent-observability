# v1.3 migrations, upgrade and rollback

* Ledger table `schema_migrations(version, name, checksum, applied_at)`; migrations in
  `src/agent_observability/storage/migrations.py`: 1 baseline v1.1, 2 blind annotation (v1.2), 3 work queue +
  `checkpoints.schema_version` (v1.3). All are additive ("expand").
* `mao db migrate` / `mao db status`. Concurrent runs are serialised by a PostgreSQL advisory lock (D-027).
* Production: `MAO_AUTO_MIGRATE=0`; the `migrate` compose service runs first; `/api/ready` returns 503 while the
  database is behind HEAD; the worker refuses to start.
* Failure behaviour (measured): on PostgreSQL a failing migration leaves no table, no column and no ledger row
  (`test_pg_migration_failure_rolls_back_completely`). On SQLite (development only) pysqlite auto-commits DDL: the
  ledger is not written but partial DDL can remain (`test_migrations_ledger_and_failed_migration_rolls_back`).
* Upgrade from v1.1 data: the existing `multi-agent-observability` Docker volume and SQLite files are upgraded in
  place by migrations 1–3 (additive). v1.1 jobs still `queued/running` are moved into `work_items`
  (`idempotency_key = legacy-job:<id>`, legacy row marked `migrated`); `GET /api/jobs/<legacy id>` resolves to the
  new item. Verified by `tests/integration/test_v11.py::test_jobs_survive_restart` (behaviour intentionally changed).
* **Rollback**: down-migrations are not provided. Code rollback to v1.2 works on a v1.3 schema (older code ignores
  the added tables/columns — additive only). For a data rollback restore the pre-upgrade backup
  (`pg_dump` before `mao db migrate`; backup/restore drill is a v1.6 item, NOT RUN in v1.3).
