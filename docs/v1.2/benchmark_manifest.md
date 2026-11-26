# v1.2 benchmark manifest (benchmark v3)

**Label: procedurally isolated SYNTHETIC benchmark.** Tasks, world data, fact reference and fault plans are generated
by code in this repository; the eval request templates were written by an isolated subagent from a brief (same model
family as the developer agent; isolation enforced by instruction only). Not a third-party or production benchmark.

| Split | Tasks | Domains | Generated | Files (sha256 prefix) |
|---|---|---|---|---|
| dev3 | 150 (50/domain) | data, approval, rag | before freeze | `datasets/v3/dev3/manifest.json` |
| eval3 | 900 (300/domain) | data, approval, rag | **after** tag `v1.2-freeze` (commit 9fa0fb2) | samples a33dacc7…, faults d24f8b9d…, references 7064437c… |

* Generator `datasets-v3.0` (`src/agent_observability/benchmark/v3/generator.py`), world `world-v3.0`
  (`world/truth.py`), seeds 31001 / 31002. Entity pools disjoint between dev3 and eval3 except the 7 shared policy
  categories (by design; flagged by the audit).
* Mechanism vocabulary split by a pre-declared hash rule (`benchmark/v3/vocab.py`); one hard-coded mechanism of the
  approval "unidentifiable" recipe occurs in both splits (audit finding; reported, not regenerated).
* Categories (eval3, generator intent): normal 132, env_transient_recovered 112, env_transient_fatal 44,
  env_persistent 68, reasoning 71, omission 60, wrong_tool_data 119, message 76, injected_tool_error 35,
  propagation 61, multi_root 66, unidentifiable 56.
* **Ground-truth classes after execution (mock runtime)**: clean 243, non-fatal 526, faulty 131 (129 designed-
  identifiable). The workflows' own checkers and retries turned most injected silent faults into non-fatal events
  (e.g. wrong_tool_data: 1 faulty; reasoning: 0; omission: 8; designed-unidentifiable: 2 faulty), so the faulty
  population is dominated by environment-error tasks (75 of 129). This was not anticipated by the power analysis
  (which assumed ≈ 290 faulty tasks) and is the main reason H1 is under-powered. Reported as found; the data were not
  changed.
* Reference snapshot: 1 415 records for eval3 entities with modes verified/missing/uncertain/conflict/stale/wrong
  (rates pre-registered in the generator); synthetic.
