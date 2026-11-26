# ADR-002: Durable work queue on PostgreSQL (v1.3)

Status: accepted (2026-11-26). Supersedes the v1.1 in-process `jobs` loop for new work.

## Context (verified in BASELINE_AUDIT)
v1.1 runs jobs in a coroutine inside the API process (`claim_next_job` CAS on status, `recover_jobs` at start-up).
No lease, heartbeat or fencing: a crashed or paused process leaves `running` rows until the next API start, and a
late worker can overwrite a result. API and worker cannot scale independently.

## Decision
* **Queue = PostgreSQL table `work_items`** (authoritative state) + `work_item_events` (audited transitions).
  Claim = `SELECT … FOR UPDATE SKIP LOCKED` (PostgreSQL) followed by a version-checked UPDATE that increments the
  **fencing token**; SQLite keeps the same code path without row locks (CAS on `version`) and is **dev-only**.
* **Lease + heartbeat**: a claim grants `lease_s`; the worker heartbeats with its token; a reaper moves expired
  leases to `retry_wait` (or `dead_letter` after `max_attempts`). Every write by a worker is conditioned on
  `(id, fencing_token, status='running')` — a stale worker's completion is rejected (`StaleWorker`).
* **Delivery semantics: at-least-once** delivery + idempotent consumers. Exactly-once is not claimed. Handlers
  that perform external side effects use idempotency keys with request-conflict detection (v1.1 store); a handler
  that cannot determine the outcome of a side effect raises `SideEffectUnknown` → `dead_letter` with
  `error_code=side_effect_unknown`; it is never retried automatically (manual requeue is an audited action).
* **Retry**: classified errors (`RetryableError`, timeouts) → `retry_wait` with exponential backoff and full jitter
  (`base · 2^(attempt−1)` capped, plus uniform jitter); permanent errors → `failed`; exhausted retries →
  `dead_letter`.
* **Cancellation / deadline**: queued items are cancelled immediately; running items get `cancel_requested`, seen by
  the worker on the next heartbeat, which cancels the handler and acknowledges (`cancelled`). `deadline_ns` past →
  `timed_out` (reaper), and the running worker's later writes are rejected.
* **Backpressure / fairness**: enqueue rejects when a tenant's non-terminal items exceed `max_depth`
  (`queue_full`); claim takes the best priority, then among the oldest candidates the tenant with the fewest running
  items.
* **Processes**: `mao worker` is a separate process (N per host, horizontally scalable); the API may still run an
  in-process worker for development (`MAO_INPROCESS_WORKER=1`, default in dev, `0` in the production profile).
  Graceful shutdown: stop claiming, drain in-flight items up to `grace_s`, then release leases (`retry_wait`).
* **Migrations**: versioned ledger `schema_migrations`; production instances do not auto-migrate (`mao db migrate`
  as a separate step; readiness fails if the database is not at head).

## Alternatives rejected
* Redis/RQ/Celery: adds a second stateful system; not needed at the target load (see capacity model); PostgreSQL
  is already the authoritative store and gives transactional enqueue with trace writes.
* Advisory locks only: no durable lease ownership/history.
* Writing our own scheduler beyond this: out of scope.

## Consequences
Throughput is bounded by PostgreSQL row-lock throughput; measured in `docs/v1.3/load_and_recovery.md`. Polling
adds up to `poll_s` latency (LISTEN/NOTIFY not used; can be added later).
