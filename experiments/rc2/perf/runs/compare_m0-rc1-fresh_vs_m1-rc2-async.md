# m0-rc1-fresh vs m1-rc2-async

SLO/load profile sha256 `c489d75ba18bbcbf` (identical in both runs).

| phase | endpoint | m0-rc1-fresh p50/p95/p99 ms | m1-rc2-async p50/p95/p99 ms | m0-rc1-fresh 5xx/429/shed | m1-rc2-async 5xx/429/shed |
|---|---|---|---|---|---|
| warmup | list_traces | 11.3 / 20.7 / 24.2 | 10.7 / 14.8 / 20.4 | 0/0/0 | 0/0/0 |
| warmup | get_work | 15.0 / 21.6 / 25.7 | 11.8 / 16.0 / 23.0 | 0/0/0 | 0/0/0 |
| warmup | enqueue_work | 22.9 / 28.8 / 37.6 | 17.9 / 23.3 / 30.8 | 0/0/0 | 0/0/0 |
| warmup | otlp_batch | 19.4 / 24.5 / 57.1 | 27.6 / 37.5 / 65.9 | 0/0/0 | 0/0/0 |
| step_25 | list_traces | 12.0 / 20.8 / 24.0 | 10.0 / 12.9 / 15.2 | 0/0/0 | 0/0/0 |
| step_25 | get_work | 15.5 / 21.7 / 24.1 | 11.6 / 13.9 / 16.5 | 0/0/0 | 0/0/0 |
| step_25 | enqueue_work | 23.6 / 29.4 / 70.0 | 17.7 / 20.5 / 23.7 | 0/0/0 | 0/0/0 |
| step_25 | otlp_batch | 20.0 / 24.8 / 31.6 | 25.8 / 30.5 / 62.4 | 0/0/0 | 0/0/0 |
| step_50 | list_traces | 13.1 / 23.4 / 29.6 | 10.1 / 12.9 / 15.1 | 0/0/0 | 0/0/0 |
| step_50 | get_work | 16.7 / 23.7 / 32.2 | 11.5 / 14.1 / 15.9 | 0/0/0 | 0/0/0 |
| step_50 | enqueue_work | 26.2 / 36.1 / 39.2 | 17.0 / 20.2 / 30.5 | 0/0/0 | 0/0/0 |
| step_50 | otlp_batch | 21.3 / 28.8 / 33.9 | 26.2 / 30.7 / 33.3 | 0/0/0 | 0/0/0 |
| step_100 | list_traces | 13.9 / 25.5 / 36.6 | 10.5 / 13.3 / 15.9 | 0/0/0 | 0/0/0 |
| step_100 | get_work | 17.2 / 26.4 / 40.1 | 11.6 / 14.1 / 17.7 | 0/0/0 | 0/0/0 |
| step_100 | enqueue_work | 27.6 / 39.8 / 48.9 | 17.0 / 21.9 / 31.9 | 0/0/0 | 0/0/0 |
| step_100 | otlp_batch | 22.1 / 34.0 / 52.5 | 26.9 / 34.4 / 60.8 | 0/0/0 | 0/0/0 |
| step_150 | list_traces | 17.4 / 42.1 / 51.7 | 11.3 / 14.4 / 16.9 | 0/0/0 | 0/0/0 |
| step_150 | get_work | 17.6 / 35.7 / 46.6 | 11.5 / 14.3 / 18.0 | 0/0/0 | 0/0/0 |
| step_150 | enqueue_work | 30.4 / 52.5 / 65.2 | 17.1 / 21.6 / 29.7 | 0/0/0 | 0/0/0 |
| step_150 | otlp_batch | 24.9 / 60.7 / 78.1 | 27.1 / 34.2 / 68.4 | 0/0/0 | 0/0/0 |
| burst_300 | list_traces | 18.1 / 62.0 / 78.0 | 11.9 / 18.9 / 24.1 | 0/0/0 | 0/0/0 |
| burst_300 | get_work | 19.5 / 61.0 / 71.9 | 12.2 / 23.6 / 28.5 | 0/0/0 | 0/0/0 |
| burst_300 | enqueue_work | 38.3 / 74.4 / 91.9 | 18.9 / 26.4 / 36.6 | 0/0/0 | 0/0/0 |
| burst_300 | otlp_batch | 30.8 / 91.2 / 126.7 | 28.6 / 37.6 / 76.4 | 0/0/0 | 0/0/0 |
| recovery_50 | list_traces | 13.7 / 23.6 / 27.8 | 11.8 / 14.3 / 18.8 | 0/0/0 | 0/0/0 |
| recovery_50 | get_work | 16.1 / 23.0 / 26.6 | 11.8 / 13.8 / 17.3 | 0/0/0 | 0/0/0 |
| recovery_50 | enqueue_work | 25.3 / 32.2 / 39.2 | 17.4 / 19.9 / 23.5 | 0/0/0 | 0/0/0 |
| recovery_50 | otlp_batch | 21.1 / 26.6 / 34.0 | 27.0 / 33.0 / 65.1 | 0/0/0 | 0/0/0 |

| metric | m0-rc1-fresh | m1-rc2-async |
|---|---|---|
| verdicts | `{"control_plane_p95_ms": {"values": {"list_traces": 25.523599999814905, "get_work": 26.360299999851122, "enqueue_work": 39.78460000007544}, "target": 200, "status": "PASS"}, "control_plane_5xx_rate": {"value": 0.0, "target": 0.001, "status": "PASS"}, "otlp_p95_ms": {"value": 34.00319999991552, "target": 500, "status": "PASS"}, "trace_completeness": {"otlp": 1.0, "work_completed": 1.0, "target": 0.999, "status": "PASS"}, "overload_no_crash": {"5xx_or_client_error_rate": 0.0, "status": "PASS"}, "recovery_p95_ms": {"values": [23.631500000192318, 22.982000000411063, 32.19910000007076], "status": "PASS"}}` | `{"control_plane_p95_ms": {"values": {"list_traces": 13.255199999548495, "get_work": 14.118799997959286, "enqueue_work": 21.94930000041495}, "target": 200, "status": "PASS"}, "control_plane_5xx_rate": {"value": 0.0, "target": 0.001, "status": "PASS"}, "otlp_p95_ms": {"value": 34.3685000007099, "target": 500, "status": "PASS"}, "trace_completeness": {"otlp": 1.0, "work_completed": 1.0, "target": 0.999, "status": "PASS"}, "overload_no_crash": {"5xx_or_client_error_rate": 0.0, "status": "PASS"}, "recovery_p95_ms": {"values": [14.307299999927636, 13.811299999360926, 19.91709999856539], "status": "PASS"}}` |
| trace completeness (OTLP) | `{"requests_ok": 1800, "spans_accepted": 36000, "spans_stored": 36000, "completeness": 1.0}` | `{"requests_ok": 1800, "spans_accepted": 36000, "spans_stored": 36000, "completeness": 1.0}` |
| work | `{"enqueued": 1800, "final_status": {"succeeded": 1800}, "completed_fraction": 1.0}` | `{"enqueued": 1800, "final_status": {"succeeded": 1800}, "completed_fraction": 1.0}` |
| drain after load (s) | `5.36` | `0.16` |
| pg_stat_statements calls (sum) | `883833` | `566094` |
| pg_stat_statements total ms (sum) | `39465` | `25533` |
| max lock waiters | `0` | `0` |
| active backend seconds by wait | `[["Client:ClientRead|idle in transaction", 127], ["IO:WALSync|active", 106], ["CPU/none:-|active", 67], ["CPU/none:-|idle in transaction", 19], ["LWLock:WALWrite|active", 16], ["Client:ClientRead|active", 6], ["IO:WALWrite|idle in transaction", 1], ["IO:DataFileExtend|active", 1], ["Timeout:VacuumDelay|active", 1], ["LWLock:WALWrite|idle in transaction", 1]]` | `[["Client:ClientRead|idle in transaction", 77], ["CPU/none:-|active", 40], ["CPU/none:-|idle in transaction", 22], ["IO:WALSync|active", 17], ["Client:ClientRead|active", 5], ["LWLock:WALWrite|active", 4]]` |
| resources | `{"worker-1": {"cpu_pct_mean": 19.4, "cpu_pct_max": 37.9, "mem_mib_max": 52.0}, "worker-2": {"cpu_pct_mean": 19.8, "cpu_pct_max": 36.9, "mem_mib_max": 52.3}, "api-1": {"cpu_pct_mean": 35.6, "cpu_pct_max": 164.2, "mem_mib_max": 319.9}, "db-1": {"cpu_pct_mean": 44.8, "cpu_pct_max": 108.8, "mem_mib_max": 241.2}}` | `{"worker-1": {"cpu_pct_mean": 8.5, "cpu_pct_max": 17.4, "mem_mib_max": 58.7}, "worker-2": {"cpu_pct_mean": 9.5, "cpu_pct_max": 18.4, "mem_mib_max": 59.0}, "api-1": {"cpu_pct_mean": 31.5, "cpu_pct_max": 104.9, "mem_mib_max": 367.9}, "db-1": {"cpu_pct_mean": 25.2, "cpu_pct_max": 92.2, "mem_mib_max": 248.3}}` |
| image / commit | `"mao:rc1-app 14ce53fc"` | `"mao:rc2-async 8e9726aa"` |
