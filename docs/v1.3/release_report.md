# v1.3 release report — Production Runtime & Infrastructure

Branch `feature/v1.3-production-runtime` (worktree `E:\AI\mao-v13`), based on v1.2 commit `c45478d`. Local only,
not pushed. Gate decision at the end.

## Delivered (code)
* Durable queue `queue/store.py`: state machine (`docs/v1.3/state_machine.md`), lease + heartbeat + fencing token,
  CAS transitions with audited events, retry with exponential backoff + jitter, DLQ + audited manual requeue,
  cooperative cancel, deadlines, per-tenant backpressure, fairness, idempotent enqueue with request-conflict
  detection, keyset pagination.
* Worker process `mao worker` (`queue/worker.py`): bounded concurrency, DB calls off the event loop, error
  classification (retryable / permanent / budget / side-effect-unknown), graceful drain on SIGTERM / CTRL_BREAK.
* Budgeted provider (atomic per-item charge before each model call) — minimal; full model gateway is v1.5.
* Versioned migrations (`mao db migrate|status`, advisory-locked), checkpoint `schema_version` with refusal of
  unknown versions, legacy v1.1 job migration.
* API: `/api/ready` (readiness separate from `/api/health` liveness, both unauthenticated, coarse output), request
  body limit, `/api/v2/work` (enqueue / list / get with events / cancel / requeue) with stable error codes; legacy
  `/api/benchmarks` + `/api/jobs` served by the durable queue.
* Production configuration validation (refuses SQLite, missing auth, exposed ground truth, auto-migrate,
  in-process worker, known test tokens) and `docker-compose.prod.yml` (migrate job → API + 2 workers, no DB host
  port, required secrets, readiness health check, grace periods).

## Defects found and fixed in this phase
| ID | Severity | Found by | Fix | Regression evidence |
|---|---|---|---|---|
| D-027 | high | PG drill: concurrent worker start crashed 3/4 workers (`pg_type` unique violation) | advisory lock around schema creation and migrations | multi-worker drill; mutation check fails when reverted |
| D-028 | high | prod compose: API container never healthy, `/api/ready` needed a token | probes unauthenticated, coarse fields only | `test_probes_are_unauthenticated_but_data_is_not`; container healthy in 9 s |
| D-029 | medium | measurement: worker blocked the event loop with synchronous DB calls; reaper scanned all active rows | `asyncio.to_thread`, targeted reaper query | drain 15.4 → 33.6 items/s (same drill) |
| D-030 | low | Windows: `terminate()` is a hard kill; worker had no graceful signal on Windows | SIGBREAK handled; drills use CTRL_BREAK | kill-9 drill (graceful release asserted) |

## Tests (actual runs)
| Suite | Command | Result |
|---|---|---|
| Offline full suite (worktree) | `PYTHONPATH=src pytest -q` | see STATUS (run at commit time) |
| Queue semantics (SQLite) | `pytest tests/integration/test_v13_queue.py` | 14 passed |
| PostgreSQL drills | `pytest -m pg tests/integration/test_v13_pg.py` | 5 passed |
| Mutation checks | `experiments/v1.3/mutation_check.py` | 3/4 effective; claim-CAS not distinguishable (residual) |
| Production stack smoke + kill drill | `experiments/v1.3/prod_smoke.py` | all checks as listed in load_and_recovery.md |
| Linux SIGTERM drain | `logs/sigterm_drain.txt` | released after 29 s, exit 0 |
| GitHub Actions | — | NOT RUN (no push authorization) |

## Gate decision (v1.3, engineering)
**PASS for the single-host reference profile with the stated measurement limits**: no silent task loss, no
duplicate side effects, no late-worker overwrite, convergence after worker kill / DB pause / shutdown, all measured on
PostgreSQL. Not claimed: HA (single PostgreSQL, no replication), exactly-once, throughput on Linux hosts, 1 000
in-flight real-LLM tasks, soak (v1.6), multi-tenant isolation (v1.4: `tenant_key` exists but is not yet derived
from identity).

## Residual risks
Claim CAS not covered by a distinguishing test; polling latency up to `poll_s`; reaper runs in every worker (safe
but redundant); `diag.*` handlers must stay disabled in production (env flag); round-trip-bound throughput on this
workstation; DLQ items need an operator (no UI yet).
