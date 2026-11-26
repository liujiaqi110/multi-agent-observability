# Load, Soak and Recovery (v1.6)

Profile, load rates, phases and SLO targets: `configs/v1.6/slo.yaml`, frozen before the first measurement
(sha256 recorded in every result file) and **not changed** afterwards. Mock model provider: the numbers say nothing
about real-LLM throughput. Deviation: from attempt 3 on the API runs 4 processes instead of the frozen "1 process"
(see `defects_v1.6.md`).

## Load tests — all results kept
| Attempt | After | File | Result |
|---|---|---|---|
| 1 | — | `logs/load_attempt1_invalid.txt` | **INVALID** (load generator was the bottleneck, D-043) |
| 2 | D-043 | `logs/load_phases_20261127T010329.json` | FAIL — P95 ≈ 30 s, error+shed 95 % at step_100 |
| 3 | D-044 | `logs/load_phases_20261127T020112.json` | FAIL — P95 ≈ 15 s, 56 % |
| 4 | D-045, D-046 | `logs/load_phases_20261127T024108.json` | FAIL — OTLP 18–30 s (connection exhaustion D-047) |
| 5 | D-047, D-048(b) | `logs/load_phases_20261127T035627.json` | **FAIL — final v1.6 measurement**; SLO met at 25 % load only |

Attempt 5 detail and capacity analysis: `defects_v1.6.md`. Supported load on this profile with SLO met: **25 % of the
target profile (≈ 10 req/s mixed, 1.25 task/s)**; 50 %: P95 0.36–0.62 s without shedding; 100 %: saturated.

## Soak (20 min at 100 %; 168 h target NOT RUN)
`logs/load_soak_20261127T043229.json`: SLO **FAIL** (P95 12–18 s, control-plane shed 25.7 %, work completed within the
drain window 30.5 %). Stability: 0 server 5xx, no container restart, memory API 386 → 408 MiB, workers +1–2 MiB, DB
625 → 802 MiB (data growth). The backlog was afterwards cancelled through the API (3184 items) on the isolated
instance before the fault drills.

## Fault drills (`experiments/v1.6/fault_drills.py`, isolated instance `mao-prodtest`)
`logs/fault_drills.json`:

| Drill | Ready again | Items | Final | Notes |
|---|---|---|---|---|
| API container killed (SIGKILL) while enqueuing | 20.5 s after restart (33 s after kill) | 30 | 30 succeeded | no loss |
| PostgreSQL restart with work in flight | 1.4 s | 30 | 30 succeeded | 34 traces: 4 lease takeovers |
| One worker partitioned from the network for 40 s (> 30 s lease) | — | 20 | 20 succeeded | 2 lease takeovers |

Per-item analysis of the extra traces (`logs/fault_drills_trace_analysis.txt`, all 6 items):
`running → lease expired → retry_wait → running (attempt 2) → succeeded`; the item result always references the
attempt-2 trace (fencing: a stale worker cannot overwrite the result). Of the 6 abandoned attempts, 4 left a trace in
`running` forever and 2 ran to completion — i.e. **the work was executed twice**, which is the documented
at-least-once contract (ADR-002; handlers with external effects must use idempotency keys). Observability defect
D-050: abandoned attempts were indistinguishable and never closed → fixed (traces carry `work_attempt` and
`fencing_token`; the reaper marks the running trace of an expired attempt `abandoned`).

## Not run
168 h soak, multi-host / HA failover, disk-full and clock-skew drills, Linux-host reference measurements: **NOT RUN**.
