# v1.2 benchmark independence and leakage audit

Tool: `src/agent_observability/benchmark/v3/audit.py`; positive/negative controls:
`tests/unit/test_v12_audit.py` (10 tests: planted label keys, label words, foreign entities incl. the D-025
"Sales"/"sales tax" case, exact and near template duplicates, task crossover, generator importing attribution /
mock parsers / `.coverage(`, attributor calling `.lookup(`, transitive imports with a positive control, trace
attribute markers). Zero findings below are meaningful only together with these passing controls.

| Check | dev3 (with run) | eval3 (data) | Verdict |
|---|---|---|---|
| label keys in samples | 0 | 0 | PASS |
| label words in requests | 0 | 0 | PASS |
| entity partition overlap | — | 7 shared policy categories (`cat-*`) | **finding** (by design: only 7 categories exist; not pre-registered) |
| foreign entity mentions (whole word) | 0 | 0 | PASS |
| template overlap (exact / near ≥ 0.8 Jaccard) | 0 / — | 0 / 1 near (eval3 vs a v2 dev template) | near-duplicate reported |
| task crossover dev3 ↔ eval3 | 0 | 0 | PASS |
| generator isolation (no attribution import, no parser/mock/coverage names) | 0 | 0 | PASS |
| attributor same-source calls (`robust.py`, `contract.py`) | 0 | 0 | PASS |
| attributor transitive imports (no injector/benchmark/world truth/conditions) | 0 | 0 | PASS |
| mechanism overlap dev3 ↔ eval3 | — | 1 (`wrong_fact|budget|get_budget|scale_number|remaining`, hard-coded unidentifiable recipe) | **finding** (affects only designed-unidentifiable tasks, which are excluded from the H1 population) |
| trace attributes / scenario ids in main DB | 0 | 0 (mock run) | PASS |
| twin / single-anomaly / intervention traces in the main DB | 0 (separate harness DB) | 0 | PASS (R2-019 fixed) |

Information-flow notes: the attributor sees only trace rows (+ the synthetic reference for tier T1); the harness,
GT store and generator are never imported by `attribution/robust.py` (subprocess `sys.modules` check). The isolated
subagent did not read code (self-report; not technically enforced).
