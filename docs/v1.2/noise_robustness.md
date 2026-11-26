# v1.2 noise robustness (mock eval3, run `bm3-20261126T191133-d5a633`; Ollama results in statistics_v1.2.md)

Semantics (D-R04): an environment anomaly is a **root** when it alone changes the final result (e.g. fatal 503
burst, outage, stale cache feeding the answer); it is **non-fatal** when the result equals the clean twin (e.g. a
retried 429). Misattribution = claiming a root cause (ATTRIBUTED/CANDIDATE_SET) on a non-fatal task.

| Method | non-fatal misattribution (n=526) | clean FPR (n=243) | env-root Top-1 (n=91) | non-fatal anomaly localised |
|---|---|---|---|---|
| B0 v1.0 graph | 0.504 | 0.000 | 0.846 | 0.268 |
| B2 v1.1 without same-source | 0.473 | 0.000 | 0.901 | 0.409 |
| B4 earliest-error | 0.466 | 0.000 | 0.912 | 0.203 |
| M robust T0 | 0.236 | **0.103** | 0.901 | 0.101 |
| M robust T1 | 0.238 | **0.103** | 0.923 | 0.291 |
| M T1 without recovery handling (ablation) | 0.504 | 0.103 | 0.923 | 0.660 |

* Recovery handling halves non-fatal misattribution (H3 supported: paired diff +0.266, CI [+0.197, +0.334], Holm
  p < 1e-4, no Top-1 cost). It does **not** reach the pre-registered ≤ 5 % target → FAIL.
* On the 112 recovered-transient tasks: B0 claims a fault on 87; M claims on 12, reports NON_FATAL_ONLY on 49,
  abstains (UNKNOWN) on 41 and NO_FAULT on 10.
* Clean FPR of M = 10.3 % > 5 % → FAIL. All 25 clean false positives come from the generic request-mention coverage
  check failing on possessive forms ("Keyboard's", "Works's") in the independently written eval3 templates —
  defect **D-026** (tokenisation), not seen on dev3. Not fixed in the frozen version.
* Injected vs natural confusion (M T1, rows = origin:true class of the root): environment errors → 83/83 predicted
  environment_error; environment stale data → mostly UNKNOWN; injected data errors / messages / omissions → largely
  UNKNOWN or NO_FAULT. **No injected tool error became a root** (all were recovered by retries), so the
  "identical surface, different origin" confusion could not be measured on faulty tasks in this benchmark.
* By design the method cannot tell an injected 503 from a natural 503 — origin is not observable; it reports the class
  `environment_error` for both.
