# Performance Report (v2.0-rc.1)

Measured on the single-host reference profile; full detail in `docs/v1.6/load_and_recovery.md` and
`docs/v1.6/defects_v1.6.md`. Frozen profile and SLO: `configs/v1.6/slo.yaml` (unchanged since before the first
measurement). Mock model provider: no statement about LLM throughput or cost.

| Load (share of frozen target mix of 40 req/s + 5 task/s) | Control-plane P95 | OTLP P95 | Verdict |
|---|---|---|---|
| 25 % | 144–196 ms | 229 ms | within SLO |
| 50 % | 363–506 ms | 617 ms | outside SLO, no shedding |
| 100 % | 7.0–9.9 s | 29.2 s | **FAIL** (20.9 % shed) |
| 20 min soak at 100 % | 12–18 s | 27.7 s | **FAIL** on SLO; stable (0 server 5xx, no restart, no memory growth) |

Five measurement attempts, all kept (attempt 1 invalid: load generator bottleneck). Between attempts 2 and 5 the
following platform defects were found and fixed: D-044, D-045, D-046, D-047, D-048(b). The remaining bottleneck is
worker throughput (≈ 1.2 task/s on 4 slots; synchronous per-span persistence) on Docker Desktop's I/O path.

Recovery: API kill → ready in 20.5 s, DB restart → 1.4 s, worker partition → lease takeover; no lost item.
Backup/restore RTO 171 s; RPO target not met (no WAL archiving). Rollback to v1.5/v1.4 images drilled.

Not measured: Linux host, multi-host, 1 000 in-flight tasks, 168 h soak, real-LLM workloads.
