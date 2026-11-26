# v1.3 load baseline and recovery drills (measured)

Environment: Windows 11, AMD Ryzen 9 7945HX (32 threads), 31 GB RAM; Docker Desktop 29.5.2 (WSL2 VM: 32 vCPU,
15.2 GB); PostgreSQL 16-alpine in an **isolated test container** (`mao-pg-test`, tmpfs data, port 127.0.0.1:55432)
and the production reference stack under project `mao-prodtest` (port 18001). Client→PostgreSQL round trip measured
**≈ 5.8 ms** (Docker Desktop port forwarding); a commit costs ≈ 16 ms. Numbers are bound by this latency and are
**not** a Linux production benchmark. Concurrently running on the host: the v1.2 Ollama evaluation (GPU) and the
user's other containers (24). CPU/RAM of the stack were not sampled (NOT MEASURED).

Raw data: `experiments/v1.3/logs/pg_*.json`, `prod_smoke.json`; command:
`MAO_TEST_PG_URL=… MAO_TEST_PG_CONTAINER=mao-pg-test pytest -m pg tests/integration/test_v13_pg.py` → **5 passed**.

| Drill | Result | Evidence |
|---|---|---|
| 4 worker processes × 4 concurrency, 300 items (20 ms handler) | 300/300 succeeded, 300 claims, 300 side-effect rows (0 duplicates), spread 73/78/70/79; 20.3 s incl. process start (14.8 items/s) | `pg_multi_worker.json` |
| Concurrent start of 6 workers on an empty DB | first run: 3/4 workers crashed (`pg_type_typname_nsp_index` race) → **D-027**, fixed with an advisory lock; after fix 0 errors | mutation check: lock removed → test fails |
| `kill -9` of the worker holding an item | lease expired, new worker took over after 8.9 s (lease 2 s + reaper period), token 1 → 2; zombie write with old token rejected (`StaleWorker`); graceful stop of the rescuer released the lease (`retry_wait`, exit 0) | `pg_kill9.json` |
| DB outage: `docker pause` of PostgreSQL for 6 s (> lease) during 80 items, 2 workers | 80/80 succeeded, 80 side-effect rows (0 duplicates), workers survived | `pg_db_outage.json` |
| Backlog 1 000 items, 4 workers × 8 | enqueue (single serial client) 24.4/s ≈ 41 ms each; drain 1 000 in 29.7 s = 33.6 items/s incl. start-up; queue wait p50/p95/p99 = 41.7/52.7/53.6 s (dominated by the 41 s enqueue phase of a pre-loaded backlog) | `pg_backlog.json` |
| Failed migration on PostgreSQL | full rollback (no table, no column, no ledger row) | test |
| Production stack smoke (2 workers, mock provider) | /api/ready 200 (after D-028 fix), 401 without token, 413 for 2 MB body, ground truth 403, duplicate enqueue de-duplicated; `docker kill` of one worker during 20 tasks → 20/20 succeeded, 1 lease takeover, 20 valid traces | `prod_smoke.json` |
| Container probe | before fix the API container never became healthy: `/api/ready` required a token → **D-028**, probes now unauthenticated with coarse output only | `prod_compose_up*.txt` |
| Linux SIGTERM drain (`docker stop -t 30`, 40 s item, `--grace 25`) | stopped after 28 s, exit 0, item released to `retry_wait` with attempts 0 | log in this report's run (see release report) |
| Unsafe production config (`MAO_EXPOSE_GROUND_TRUTH=1`) | API container exits 1 with "unsafe production configuration" | `prod_refuse_unsafe.txt` |

Performance fixes made after the first measurement (same drills re-run): worker DB calls moved off the event loop
(`asyncio.to_thread`), enqueue merged into one transaction, reaper restricted to expired/overdue rows, test polling
replaced by one aggregate query. Drain throughput 15.4 → 33.6 items/s.

Mutation checks (`experiments/v1.3/mutation_check.py`, `logs/mutation_check.txt`): schema lock, fencing on worker
writes, side_effect_unknown routing → tests FAIL when reverted (effective). **Claim CAS on `version` → tests still
pass**: PostgreSQL `SKIP LOCKED` and SQLite snapshot isolation already prevent double claims, so the CAS is
defence in depth that no behavioural test distinguishes (recorded as residual, not as verified).

Not run in v1.3: API process restart under load (API is stateless w.r.t. the queue; not separately drilled), disk
pressure, network partition, 1 000 in-flight tasks with a real LLM provider, long soak (v1.6).
