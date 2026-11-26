# v1.2 research protocol — independent fault-attribution validation

Status: design (P0). Binding details are frozen in `preregistration.md` (hash recorded before the evaluation set is generated).

## 1. Question

Does root-cause attribution on multi-agent traces generalise when the evaluation does **not** share its signals with the fault injector, and does a real re-execution intervention provide causal evidence beyond correlation?

## 2. System under test and benchmark world

* System under test: the existing workflows `data` (sales analytics), `approval` (enterprise procurement), `rag` (company knowledge base) — three business domains; `travel` and `code` are not used for v1.2 tasks.
* `world/` package (new): separates three data sources
  1. **tool backend data** — what tools return (existing deterministic tables), possibly altered at run time by *environment conditions* (stale cache, outages) or *injected faults*;
  2. **independent fact reference** (`FactProvider`, synthetic) — a snapshot generated from the world definition with its own perturbations: missing, stale, uncertain, conflicting second source, wrong together with the tool. Each record carries `source`, `version`, `as_of`, `status ∈ {verified, uncertain, conflict}`. The reference never reads a tool response;
  3. **ground truth** — written only by the harness to the separate GT database.
* Environment conditions (new, unlabelled in traces): transient timeout, rate limit (HTTP 429), database connection reset, upstream 503, latency spike (non-fatal), persistent outage, stale cache (silent, persistent). Surface behaviour equals that of injected faults of the same kind.
* Injected faults: existing injector types (`wrong_fact`, `corrupt_message`, `model_error`, `tool_error`, `timeout`, `duplicate_call`, `invalid_args`) with generic operators; `persistent=true` variants.

## 3. Task categories (generator side)

normal · transient environment fault · persistent environment fault · agent reasoning error · constraint omission · wrong tool data · message semantic anomaly · multi-stage propagation · multiple roots · unidentifiable (information-insufficient). Category is stored only in `faults.jsonl` / GT; never in traces.

## 4. Ground truth semantics (harness side, D-R04)

For each task the harness runs: (a) the task with all conditions, (b) a clean twin (no conditions), (c) one run per anomaly with only that anomaly. All in a **separate** database (twin traces never share the main DB — fixes R2-019).

* `anomaly`: any applied condition (injected or environment) with ≥1 applied span.
* `outcome_affected`: final result (outcome + artifact fingerprint) of (a) ≠ (b).
* `root`: anomaly i whose single-anomaly run (c_i) differs from (b). If (a) ≠ (b) but no single anomaly is sufficient, all anomalies are roots (`joint=true`).
* Task class for scoring: `clean` (no anomaly) · `nonfatal` (anomalies, outcome not affected) · `faulty` (≥1 root). `identifiable=false` is assigned by the generator a priori for designed information-insufficient tasks.

## 5. Attribution contract

`ranked_candidates[]` (span, component, score, cause_class), `confidence` (ranking score in [0,1] — **not a calibrated probability**; calibration reported separately), `supporting_evidence[]`, `conflicting_evidence[]`, `attribution_status ∈ {ATTRIBUTED, CANDIDATE_SET, NON_FATAL_ONLY, NO_FAULT, UNKNOWN}`, `abstention_reason`. Legacy methods are mapped: fault→ATTRIBUTED, no_fault→NO_FAULT, unknown→UNKNOWN.

## 6. Information tiers

* **T0**: trace data only (spans, events, messages, trace row incl. request).
* **T1**: T0 + independent `FactProvider`.
* **T1-same-source** (v1.1 B1 only): T0 + scenario lookup (copy of tool data) + mock parser. Reported separately, never pooled.

## 7. Interventions (D-R05)

Groups per task with a persistent / propagated / multi-root fault: **A** repair the component of the method's top candidate; **B** repair only the downstream symptom component; **C** re-execute without repair; **D** placebo — repair an unrelated component; **O** oracle — repair all GT root components (upper bound, never pooled with deployable methods). Re-executions run in an isolated SQLite DB, same task input, same seed, deterministic mock (or temperature 0 + repeats for real LLM), transient conditions not re-applied, persistent conditions re-applied except at the repaired component. Recovery = result equals the clean twin result.

## 8. Human annotation

Blind annotation API/UI: annotators see request, constraints, spans, messages, tool calls, fact reference, timeline; never GT, attribution output, other annotators. Requires ≥2 real independent annotators; otherwise `HUMAN_ANNOTATION = NOT RUN`.

## 9. Isolation controls

* Generator import audit: generator modules may not import `attribution`, `scenarios.*` mock/parse functions, or read run outputs; checked by a subprocess `sys.modules` audit with planted-leak positive controls.
* Eval request templates and the eval fault-mechanism catalogue are authored by a separate subagent given only a domain brief (no attribution code, no parsers); procedural isolation only.
* Eval set generated only after the freeze tag; dev set used for all tuning.
