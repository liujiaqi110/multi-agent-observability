# v1.3 work-item state machine and failure semantics

Code: `src/agent_observability/queue/store.py` (`TRANSITIONS`), worker `queue/worker.py`. Every transition is one
conditional UPDATE plus a `work_item_events` row in the same transaction.

| from \ to | running | retry_wait | succeeded | failed | dead_letter | cancelled | timed_out | queued |
|---|---|---|---|---|---|---|---|---|
| queued | claim | — | — | — | — | cancel | reaper (deadline) | — |
| retry_wait | claim (after `run_after`) | — | — | — | — | cancel | reaper (deadline) | — |
| running | — | retryable error · lease expired (reaper) · graceful release | worker (fenced) | permanent error · budget · deadline (worker) | retries exhausted · side_effect_unknown · lease expired on last attempt | worker ack of `cancel_requested` | reaper (deadline) | — |
| dead_letter | — | — | — | — | — | — | — | manual requeue (actor + reason required, audited) |
| succeeded / failed / cancelled / timed_out | terminal — no transition (a late worker write is rejected: `StaleWorker`) |

## Guarantees and non-guarantees

* **At-least-once execution**, not exactly-once: a handler can run again after a lease expiry (e.g. worker killed
  after the side effect, before `complete`). Side effects must be idempotent (keys + request-conflict detection);
  verified: no duplicate side-effect rows in the PostgreSQL drills (`test_v13_pg.py`).
* **No overwrite of a finished item**: worker writes require `(id, fencing_token, status='running')`.
* **Cancellation** of a running item is cooperative: effective at the next heartbeat (≤ `heartbeat_s`).
* **Deadline** is enforced twice: the worker cancels its handler; the reaper marks `timed_out` even if the worker is
  gone.
* **Unknown side-effect outcome** (`SideEffectUnknown`) → `dead_letter`, never retried automatically.
* **Graceful shutdown**: SIGTERM (Linux) / CTRL_BREAK (Windows console) → stop claiming → wait `grace_s` → release
  leases (`retry_wait`, attempt not consumed). Container `stop_grace_period` must exceed `--grace`.
* **Backpressure**: `queue_full` (HTTP 429) when a tenant has ≥ `max_depth` active items. **Fairness**: among equal
  priorities, the tenant with the fewest running items is served first (only within the oldest `scan` candidates).
* **Error codes** (stable): `stale_worker`, `queue_full`, `idempotency_key_conflict`, `invalid_transition`,
  `budget_exhausted`, `side_effect_unknown`, `deadline_exceeded`, `lease_expired_max_attempts`,
  `unhandled_exception:<Type>`, `request_too_large`, `unknown_kind`, `not_found`.
