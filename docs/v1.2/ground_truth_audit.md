# v1.2 ground-truth audit (mock eval3 run `bm3-20261126T191133-d5a633`)

Ground truth is produced by the harness (main run + clean twin + one single-anomaly run per applied anomaly, all
twins in a separate harness DB); definitions in `research_protocol.md` §4.

| Check | Result |
|---|---|
| Clean tasks whose final outcome differs from the generator's independently computed expectation | **0 / 243** (no label/expectation error found on clean tasks; expectations are computed from the task spec, not from the mock parser) |
| Twin instability (result differs between repeated clean runs) | 0 (mock is deterministic; twin_repeats = 1) |
| Planned faults that never triggered (category ≠ normal, GT class clean) | 111 (e.g. stale cache on a record without a previous version, outage on a tool the path never reached) — reported as clean, not excluded |
| Tasks whose outcome changed with no anomaly applied (`unstable`) | 0 |
| Joint roots (no single anomaly sufficient) | 0 |
| Tasks with ≥ 2 roots | **0** — the generator's multi_root category produced at most one *sufficient* anomaly per task; **multi-root attribution was therefore not evaluated** in v1.2 |
| Designed-unidentifiable tasks that became faulty | 2 of 56 (t-5071d0abc156, t-82d8e0d82d68; the rest non-fatal) — too few to test the unidentifiable part of H5 (corrected after review R3-016; an earlier draft said 0) |
| Ground truth visible to attributors | no (import audit; GT in a separate DB; GT endpoint disabled by default) |

Known GT limitations: "root" = sufficient-cause relative to the clean twin under the simulator's semantics (transient
faults are not re-applied on re-execution; persistent ones are); the definition may differ from a human
operator's judgement (HUMAN_ANNOTATION NOT RUN). Data issues found by the audit (shared policy categories, one shared
mechanism) are listed in `benchmark_independence_audit.md`.
