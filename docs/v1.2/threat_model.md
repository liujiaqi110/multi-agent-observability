# v1.2 threat model — validity threats to the attribution evaluation

| ID | Threat (how a method could look good without generalising) | Evidence in v1.1 | v1.2 control | Residual |
|---|---|---|---|---|
| T-01 | Fact check against a copy of the tool data detects every injected value change with perfect precision | R2-001: `spec.lookup` = tool tables | FactProvider snapshot with independent perturbations (missing / stale / uncertain / conflict / both-wrong); tool data can be naturally stale; B1 kept only as tier "T1-same-source" | reference still derives from the same world definition (synthetic) |
| T-02 | Omission check uses the mock model's own parser as reference | R2-002 | B2/M exclude it; M uses a generic request-mention check (numbers and capitalised tokens preserved), no domain parser | generic check may favour mock phrasing; real-LLM runs reported separately |
| T-03 | Hop-consistency check only fires for injected message corruption | R2-004 | excluded from B2 and M | — |
| T-04 | Scenario recomputation validators share the injector's target fields | R2-004 (code) | v1.2 domains exclude `code`; data/approval/rag validators are in-workflow checks visible in the trace (the system's own checker events), allowed in T0 | — |
| T-05 | Fault mechanisms in eval shared with dev | IR-010 | eval mechanism catalogue authored separately and audited disjoint from dev | operator vocabulary is shared (by necessity) |
| T-06 | Same author writes eval templates and mock parser | R2-007 | eval templates authored by isolated subagent; label "procedurally isolated synthetic benchmark" | same model family; honour-system restrictions |
| T-07 | Expected answers computed with the mock parser (self-certifying) | R2-022 | generator computes expectations from its own structured task spec | — |
| T-08 | Twin/relevance traces in the main DB reveal faulty tasks | R2-019 | twins, single-anomaly runs and interventions in a separate harness DB | — |
| T-09 | Labels via trace attributes / scenario ids / task ids | v1 D-004 | opaque task ids, `scenario_id=dataset:<split>`, audit of every stored trace attribute key | — |
| T-10 | Environment errors counted as false positives although they can be real roots | C1 15.2% | D-R04 root definition; non-fatal class | depends on twin determinism (mock deterministic; real LLM repeated) |
| T-11 | Counterfactual "fix" = removing all injections → resolves by construction | IR-001, R2-003 | component-level repair only; placebo D; oracle O separated; persistent conditions kept | simulator component model defines what "repair" means |
| T-12 | Abstention inflates accuracy | — | Top-1 counts abstentions as misses; coverage floor; coverage-risk curve | — |
| T-13 | Post-hoc tuning on eval | v1.1 v1.1.1 change | freeze tag + prereg hash; any post-freeze change → new version, old results kept | — |
| T-14 | Confidence presented as probability | — | named "ranking confidence"; calibration (ECE, reliability bins) reported separately | — |
| T-15 | Ground truth visible to annotators | R-001 | GT endpoint disabled by default; annotation API strips GT/attribution | — |
| T-16 | Non-determinism of real LLM runtime makes "root" labels noisy | — | repeated clean twins (k=2) on real runtimes; tasks with unstable twins flagged and reported (sensitivity) | — |
