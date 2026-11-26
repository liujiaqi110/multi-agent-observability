# v1.6 incident runbooks (single-host reference profile)

Owner field in alerts = routing key; notification delivery (e-mail/IM/pager) is NOT configured by this project —
no external alert was sent in testing. Dedup/inhibition/resolution are Alertmanager features (Alertmanager config:
not shipped; NOT RUN).

## api-errors
1. `docker compose -p mao-prod logs api --since 15m | grep -E "Traceback|ERROR"`; correlate with `x-request-id`.
2. Check `/api/ready` (DB, migrations, draining). 3. If a deploy just happened: roll back the image tag (see
`docs/v1.6/deployment.md#rollback`). 4. Record the incident in the audit/incident log.

## latency
1. Compare `mao_db_pool_checked_out` with the pool size (5 + overflow 10 per process); saturation → scale API
replicas (stateless) or tune the pool. 2. Check queue depth / worker load. 3. Check PostgreSQL slow queries
(`pg_stat_statements` if enabled).

## queue-backlog
1. `mao queue depth`; 2. `docker compose -p mao-prod up -d --scale worker=N` (workers are stateless, lease-based);
3. If items are stuck `running`, see *workers*.

## dead-letter
1. `GET /api/v2/work?status=dead_letter`; inspect `error_code` and events. 2. `side_effect_unknown`: verify the external
system manually BEFORE any replay. 3. Replay only with `POST /api/v2/work/{id}/requeue` (actor + reason are audited).

## workers
Expired leases mean a worker died or is partitioned; the reaper (in every worker) moves them to `retry_wait`
automatically after the lease. Restart crashed workers; never edit `work_items` by hand.

## database
1. `docker compose -p mao-prod ps db`, `logs db`. 2. Restart: `docker compose -p mao-prod restart db` (measured: API ready
again in seconds, queued work resumes; see load_and_recovery). 3. Data loss / corruption: restore from the latest
dump (`docs/v1.6/backup_restore.md`) into a NEW instance, verify, then switch.

## otlp
Rejections are spans addressed to another tenant's trace or colliding span ids. Identify the credential from the
audit log (`authenticate`/`POST /v1/traces` rows); a misconfigured exporter reusing ids is the usual cause.

## auth
Spike in denials: check the audit log for the source credential/principal; revoke compromised tokens
(`POST /api/tokens/{id}/revoke` or `mao admin revoke-token`).

## trace-completeness
Span persistence failures: check DB errors in the API logs; the in-process span processor counts failures; external
SDKs drop spans when the platform is down (client-side counters in `mao_sdk.stats()`).
