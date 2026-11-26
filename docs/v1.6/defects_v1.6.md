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
