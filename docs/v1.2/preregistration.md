# v1.2 pre-registration

Status: **FROZEN** at git tag `v1.2-freeze` (written before `datasets/v3/eval3/` exists; eval3 is generated only
after the tag). Hashes of every frozen artefact are in `docs/v1.2/baseline_manifest.json` (written at the freeze
commit) and in the table at the end of this file.

## 1. Methods (frozen) and information tiers

| ID | Method | Tier | Notes |
|---|---|---|---|
| B0 | v1.0 `graph` | T0 | unchanged since v1.0 |
| B1 | v1.1 `semantic_graph` (full) | T1-same-source | reads a copy of the tool data and the mock parser; reported separately, never pooled |
| B2 | v1.1 `semantic_graph` without fact_check / coverage / hop | T0 | the three same-source families removed |
| B3 | LLM attribution, DeepSeek, prompt `llm-attr-v2` | T0 | **smoke only (≤ 20 calls)**; full run BLOCKED (no paid budget) |
| B3o | same prompt on local Ollama `qwen2.5:7b` | T0 | seeded subset of 300 mock eval3 traces |
| B4 / B5 | earliest-error / last-error | T0 | |
| B6 | random: P(fault)=0.32 (dev3 prevalence), uniform ranking | T0 | |
| M-T0 | `robust` without FactProvider | T0 | candidate method, primary comparison with B0 |
| M-T1 | `robust` with the synthetic FactProvider | T1 | different information budget → reported separately |

`robust` hyper-parameters (`configs/v1.2/robust.yaml`): tau_conf 0.5, tau_margin 0.0, ref_strong_score 0.4 —
chosen on dev3 by `experiments/v1.2/tune_dev.py` (objective fixed before tuning: Top-1 − non-fatal misattribution −
clean FPR; log `experiments/v1.2/logs/tune_dev_round1.json`). Dev observation recorded before freezing: on dev3 the
reference evidence did not add a single Top-1 hit and its best setting effectively turns reference-only evidence into
abstentions.

## 2. Data

* eval3: 900 tasks (300 per domain: data, approval, rag), generator `datasets-v3.0`, seed 31002, entity pools
  disjoint from dev3, mechanism half "eval" of the hash-split vocabulary, request templates written by an isolated
  subagent (28 templates; format validated by script only). Cluster unit = request template.
* dev3: 150 tasks, used for all development and tuning. v1.0/v1.1 sets are historical only.
* Benchmark label: **procedurally isolated synthetic benchmark**; reference: **synthetic**.

## 3. Ground truth and populations (D-R04)

Ground truth from the harness (main run, clean twin, one run per applied anomaly; separate harness DB). Primary
population for Top-1 = faulty ∧ designed-identifiable. Real-LLM runtimes: `twin_repeats = 2`; tasks whose twins
disagree are excluded from H2 (sensitivity reported). Tasks with class `unstable` are excluded everywhere and counted.

## 4. Hypotheses (confirmatory family, Holm α = 0.05)

| ID | Statement | Population | Test | Supported iff |
|---|---|---|---|---|
| H1 | M-T0 Top-1 > B0 Top-1 | mock eval3 faulty identifiable | paired cluster bootstrap (10 000, seed 20261126) | Holm p < 0.05 and CI lower > 0 |
| H2 | same on a real LLM runtime | Ollama eval3 subset (240 tasks, subset_seed 1202), faulty identifiable, twin-stable | same | same |
| H3 | noise handling reduces misattribution: misattr(M-T1-no_recovery) − misattr(M-T1) > 0 | mock non-fatal tasks | same | Holm p < 0.05, CI lower > 0, **and** Top-1 non-inferiority on faulty: CI lower of (M-T1 − no_recovery) > −0.05 |
| H4a | recovery(A: repair M-T1 top-1 component) > recovery(C: no repair) | mock faulty tasks with a persistent root | same | Holm p < 0.05, CI lower > 0 |
| H4b | recovery(A) > recovery(B: repair downstream symptom component) | same | same | same |
| H5 | abstention reduces wrong claims: wrong-claim(M-T1-forced) − wrong-claim(M-T1) > 0 | all mock usable tasks | same | Holm p < 0.05, CI lower > 0 **and** Top-1 cost vs forced: CI lower > −0.05 |

DeepSeek runtime: smoke only (3 tasks) — H2 is not tested on DeepSeek (NOT RUN, BLOCKED by budget).
Secondary (not in family): H1b M-T1 vs B0 (tier difference), B2 vs B0 (replication of the v1.1 exploratory
+5.9 pp), D placebo vs A, cf re-ranking (M-T1+cf vs M-T1), per-domain / per-category, B1 same-source tier, B3o.

## 5. Sample size

Dev3 discordance between M-T0 and B0 on faulty identifiable tasks: 8/48 = 0.167 (all in favour of M). Paired
binary power (Connor), α = 0.0125 (worst Holm step for 4+ tests), power 0.8, Δ = 0.10: 165 (p_disc 0.15) – 221
(p_disc 0.20) faulty tasks; design effect for template clustering assumed 1.3 → ≈ 290 faulty tasks. With the dev
faulty share 0.32 this requires ≈ 900 tasks → 300 per domain. Ollama: Δ = 0.15, p_disc 0.2, α 0.0125 → 97 faulty
tasks ≈ 300 tasks; reduced to 240 by the local compute budget (≈ 27 s/task measured on dev3) → H2 is
**under-powered for Δ < 0.15** (stated in advance).

## 6. Exclusion and correction rules

* No task is removed for being hard. Exclusions only: GT class `unstable` (result differs with nothing applied),
  twin-unstable tasks for H2 (primary; all-tasks sensitivity reported), designed-unidentifiable tasks for Top-1
  (reported separately).
* If a label/expectation error is found after evaluation, original results are kept and a sensitivity analysis
  added; data are not regenerated within v1.2.
* Any change of method, threshold, generator or analysis after the freeze creates a new version; the frozen results
  stay reported.

## 7. Promotion gate G-ALG (separate from the engineering gate)

PASS requires all of: H1 supported with Δ ≥ +0.10 and CI lower > 0; H2 supported; M-T1 non-fatal misattribution
≤ 5 %; M-T1 clean FPR ≤ 5 %; M-T1 coverage ≥ 0.60; H3 and H4 supported; no unresolved critical leakage; human
annotation with ≥ 2 real annotators and κ ≥ 0.6. Any measurable criterion failing → FAIL; all measurable met but
human annotation NOT RUN → INCONCLUSIVE. Unless PASS, automatic attribution stays experimental / read-only.

## 8. Budget

DeepSeek: total cap for v1.2 ≈ 60 calls (runtime smoke 3 tasks, ≤ 20 attribution calls). Cost estimate for the
blocked full run: ≈ 3 600 runtime calls (240 tasks × ≈ 5 runs × ≈ 3 calls) + 900 attribution calls (≈ 1.6 k input
tokens each, ≈ 1.5 M tokens); price not asserted. Requires explicit user budget authorization.

## 9. Frozen artefacts

See `baseline_manifest.json` (code hashes per method, configs, harness, templates, analysis script).
