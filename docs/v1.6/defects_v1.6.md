# v1.6 defects found during measurement (chronological)

| ID | Found by | Defect | Fix | Evidence |
|---|---|---|---|---|
| D-042 | image start on the prod stack | `prometheus-client` imported but not declared in `pyproject.toml` → container crash at start | dependency added; `test_dependencies_declared` checks every third-party import against the declared dependencies (positive control included) | tests/unit/test_dependencies_declared.py |
| D-043 | load attempt 1 | load generator used an unbounded client queue and became the bottleneck → attempt 1 **invalid** (kept as `logs/load_attempt1_invalid.txt`) | in-flight cap (200) with explicit shed accounting; shed requests count as errors in the 5xx/error SLO (conservative, defined before attempt 2) | experiments/v1.6/loadtest.py |
| D-044 | load attempt 2 FAIL analysis | readiness ran the full migration status (≈ 50 ms), token auth used 5 transactions, a single uvicorn process, small PG pool | `ledger_head` readiness, one joined auth query, PG pool 20 + 20 overflow with pre-ping, `MAO_API_WORKERS` (prod compose default 4) | attempt 3 |
| D-045 | review of D-044 | with several API processes `/metrics` showed one process's counters | prometheus_client multiprocess mode (`PROMETHEUS_MULTIPROC_DIR` set by `mao serve`, fresh dir per start; counters summed, DB gauges most-recent, per-process gauges live-sum). Rate limiter stays per process (documented limitation) | tests/unit/test_metrics_multiprocess.py (+ negative control) |
| D-046 | load attempt 3 FAIL analysis (server returned only 200s; client-side latency in seconds) | the async `security` middleware ran token authentication and the audit write — blocking DB I/O — **on the event loop**; the async OTLP handler parsed and wrote spans on the event loop. Each API process therefore served requests one after another | blocking work moved to the thread pool (`run_in_threadpool`, contextvars — and so the RLS tenant — are propagated; PG RLS suite 10/10) | tests/unit/test_event_loop_not_blocked.py; mutation (revert → test fails) |

## Deviation from the frozen profile
`configs/v1.6/slo.yaml` (frozen before measurement, unchanged) describes "1 API container (uvicorn, 1 process)".
Attempts 3 and later run the API with 4 processes (`MAO_API_WORKERS=4`). The SLO targets, load rates and phases are
unchanged; the deployment configuration differs and is reported as such for every attempt.

## Load attempt 4 (after D-046) → D-047, D-048
Attempt 4 (`logs/load_phases_20261127T024108.json`) still FAILED: control plane P95 at 25 % load 271–384 ms,
recovery < 1 s, but OTLP P95 18–30 s from the warm-up on, and real 5xx appeared.

| ID | Found by | Defect | Fix | Evidence |
|---|---|---|---|---|
| D-047 | attempt 4 analysis: `remaining connection slots are reserved` | 4 API processes × 2 engines × (20 + 20) connections + workers ≫ PostgreSQL `max_connections` = 100; requests waited the 30 s pool timeout (= the observed P95) | per-process pools from env (main default 5+5, aux/ground-truth 1+2, `pool_timeout` 10 s), compose sizes API 8+4 and worker 4+2 (budget 83 ≤ 97); pool exhaustion → 503 + `Retry-After` instead of 500 | tests/unit/test_connection_budget.py (budget + negative control + 503 on both paths) |
| D-048 | attempt 4 analysis: one 20-span batch ≈ 1 s, 122 statements, 20 transactions, under a process-wide lock | per-span transaction + per-span trace and span-owner lookups | one transaction per batch (savepoint per span), one trace lookup and one span-owner lookup per batch; per-span outcomes unchanged | tests/unit/test_otlp_batch_ingest.py; PG RLS suite 10/10 |

## Load attempt 5 (after D-047, D-048, D-048b) — final measured result for v1.6
`logs/load_phases_20261127T035627.json`. Verdict per the frozen SLO: **FAIL**.

| phase (load) | list_traces P95 | get_work P95 | enqueue P95 | OTLP P95 | shed |
|---|---|---|---|---|---|
| step_25 (25 %) | 196 ms | 144 ms | 176 ms | 229 ms | 0 |
| step_50 (50 %) | 403 ms | 363 ms | 506 ms | 617 ms | 0 |
| step_100 (100 %) | 9.9 s | 7.0 s | 9.3 s | 29.2 s | 989 of the offered requests |
| recovery_50 | 1.4 s | 1.2 s | 1.5 s | 5.8 s | 0 |

* control-plane P95 ≤ 200 ms: FAIL (met only at 25 % load); 5xx+shed ≤ 0.1 %: FAIL (20.9 % of control-plane requests at step_100, all shed by the in-flight cap; 0 server 5xx, 0 client timeouts. OTLP, not part of this rate, had 227 client timeouts);
  OTLP P95 ≤ 500 ms: FAIL; overload without crash: PASS; recovery: FAIL.
* trace completeness: OTLP 100 %, work **77.7 % within the 600 s drain window: FAIL**. No item was lost: afterwards
  0 failed / 0 dead-lettered, the backlog drained completely (verified by querying `work_items`).
* Capacity finding: the 4 worker slots (2 containers × concurrency 2) execute ≈ 1.2 mock tasks/s against an offered
  5 tasks/s at 100 % load. Native span persistence is synchronous, one transaction per span, on the worker's event
  loop (`StoreSpanProcessor`).

Progress over the attempts (same frozen load and SLO): step_100 control-plane P95 30 s → 15 s → 25 s → 9.9 s;
single 20-span OTLP batch ≈ 1000 ms → 400 ms → 135 ms (idle).

### Not fixed in v1.6 (next optimisation items, require design work)
1. Native span persistence: batch per trace / asynchronous writer with an explicit durability contract (today:
   synchronous per span, which is what makes trace completeness easy to prove).
2. Several async route handlers (evaluate, replay, counterfactual) still call the synchronous store on the event loop.
3. Three `BaseHTTPMiddleware` layers per request (measurable overhead); a pure ASGI rewrite.
4. Docker Desktop (WSL2) adds ≈ 1.6 ms per DB round trip and ≈ 4 ms per fsync; a Linux host would be the real
   reference profile. Not measured.

## Found by the local Linux CI replica (test image on Linux/WSL2, Python 3.12.16)
Remote CI (GitHub Actions) is **NOT RUN** (no push authorised); the replica runs the same lint/test steps in the
`test` image. Runs kept: `logs/ci_replica_linux.txt`, `_full.txt`, `_run2.txt`, `_run3.txt`, `_run4.txt`.

| ID | Found by | Defect | Fix | Evidence |
|---|---|---|---|---|
| D-049 | backup drill run 1 | drill sent `CREATE ROLE; CREATE DATABASE` in one `psql -c` (CREATE DATABASE cannot run in its implicit transaction) and did not check the exit code | one statement per call, every step asserted; run 1 kept as FAIL | backup_restore.md |
| D-050 | fault drills | abandoned attempts after a lease takeover left traces `running` forever and were indistinguishable | `work_attempt` / `fencing_token` trace attributes; reaper marks the expired attempt's running trace `abandoned` | tests/unit/test_abandoned_attempts.py + mutation |
| D-051 | review while building the CI replica | the production image installed `.[dev]` and the test suite (pytest, ruff, bandit, playwright) | `app` stage runtime-only, separate `test` stage; compose pins `target: app`; CI asserts `import pytest` fails in the production image; image 695 → 343 MB | logs/ci_replica_image_job.txt |
| D-052 | Linux replica run 1 | a 3000-level JSON payload was rejected on Windows but **accepted** on Linux (protection relied on the parser's recursion limit); after an explicit limit, FastAPI's default 422 **echoed the input back** and serialising it failed with a 500 | explicit iterative depth (32) / size (20 000) check on work payloads; validation errors return type/loc/msg only, never the input | tests/security/test_payload_shape.py + mutation |
| D-053 | Linux replica run 3 (flaky test) | cancel read the item, then CAS-updated on `version`; a concurrent claim or heartbeat made it fail with "concurrent change" (also the 13 HTTP 409s among 3200 API cancels after the soak) | conditional updates on status (heartbeats do not change it), bounded retry, correct source state in the event | tests/integration/test_cancel_races.py (old code fails 3/3) |

Final state of the replica (run 4 + lint fix): 253 passed, 2 skipped (langgraph not in the test image — CI installs
it separately; Jaeger not running); Windows: 253 passed, 2 skipped; PostgreSQL suite 10 passed; ruff clean on all CI
paths.
