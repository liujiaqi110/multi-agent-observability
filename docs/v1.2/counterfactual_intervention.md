# v1.2 counterfactual intervention (real isolated re-execution)

Method (D-R05, `benchmark/v3/runner.py`): full re-execution in a separate harness SQLite DB with the same task input
and seed (mock: deterministic), side-effect state reset before every run (found with Ollama: reused idempotency
keys made LLM re-runs conflict); transient conditions are not re-applied, persistent ones are, except at the
**repaired component**. Groups: **A** repair the component of M-T1's top candidate; **B** repair the downstream
symptom component (last-error's top component, ≠ A); **C** no repair; **D** placebo (random component that is neither
a root nor A/B); **O** oracle repair of all GT roots (upper bound only). Recovery = result equal to the clean twin.
Nothing edits stored traces.

## Mock eval3 (faulty tasks)
| Subset | n | A | B | C | D | O | mean reruns | mean cost |
|---|---|---|---|---|---|---|---|---|
| persistent root | 69 | 58/67 (0.87; 2 tasks without candidate) | 0/69 | 0/69 | 0/69 | 69/69 | 7.5 | 1.1 s |
| transient roots only | 62 | 49/49 | 62/62 | 62/62 | 62/62 | 62/62 | 7.0 | 0.95 s |

* H4 (persistent roots): A − C = +0.841, CI [+0.745, +0.925]; A − B = +0.841 (same CI); A − D = +0.841; Holm p < 1e-4
  → **SUPPORTED**. Repairing the downstream symptom or an unrelated component never recovered a persistent fault.
* Transient-only tasks recover under every group, including no repair and placebo: **recovery is non-specific there
  and proves nothing about the root** — exactly why H4 is restricted to persistent roots.
* The oracle O recovers 100 % by construction (it removes the GT root conditions): a sanity check of the harness, not
  evidence for any method.
* Counterfactual re-ranking (M-T1+cf: re-execute with each of M's top-3 components repaired, rank recovering ones
  first) — exploratory; see statistics_v1.2.md (no pre-registered claim).
* Validity limits: "repair a component" is a simulator operation (removing the conditions attached to it); real
  repairs are costly and not side-effect-free; multi-root combinations were implemented (pair repair) but the
  benchmark contained no task with ≥ 2 sufficient roots.
