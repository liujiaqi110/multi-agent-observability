# v1.2 review resolution

Review type: **internal review by the development agent** (no independent human reviewer, no third party). An
isolated reviewer subagent audit is scheduled after v1.6 across v1.2–v1.6 (results in docs/v2.0/SECURITY_REVIEW.md
and that report's resolution table). Nothing below is presented as an independent review.

## v1.1 open items re-checked
| v1.1 item | v1.2 handling | Status |
|---|---|---|
| R2-001/002/004 same-source signals | excluded from B2/M; synthetic independent FactProvider; tiers reported separately | addressed (T1 added no Top-1) |
| R2-003 persistent faults never tested | persistent conditions + A/B/C/D/O real re-execution | addressed (H4 supported) |
| R2-007 same author wrote templates and parser | eval templates by an isolated subagent; label "procedurally isolated" | partially (same model family) |
| R2-012 clarification-only clean strata | clarification templates in eval3 incl. independent ones | addressed |
| R2-019 twin traces next to evaluated traces | separate harness DB | fixed |
| R2-022 mock self-certified expectations | expectations from the task spec, verified 0/243 mismatch on clean tasks | fixed |
| R-001 ground truth exposed | disabled by default, platform-only in v1.4 | fixed |
| C1 15.2 % "false positives" from noise | redefined via non-fatal vs root (D-R04) | addressed |

## Findings during v1.2
| ID | Severity | Finding | Handling |
|---|---|---|---|
| V12-01 | high | harness re-executions shared side-effect state; LLM re-runs hit `IdempotencyConflict` (found in the Ollama dev smoke) | fixed before freeze (side effects reset per harness run) + test |
| V12-02 | medium | `EnvironmentConditions` lacked `before_send` when used alone | fixed before freeze + test |
| D-026 | high (method) | generic coverage tokeniser keeps possessive suffixes → all clean FPs on eval3 (mock); real LLM normalisation → 31.3 % clean FPR on Ollama (M-T1; 33.7 % M-T0) | **not fixed in the frozen v1.2**; a fix + new held-out set would be a new version (v1.2.1) |
| V12-03 | medium | audit: 7 shared policy categories; one hard-coded mechanism shared dev/eval | reported; not regenerated (pre-registration) |
| V12-04 | high (design) | benchmark produced 129 faulty-identifiable tasks (expected ≈ 290), 0 multi-root, 2 faulty unidentifiable | reported; H1 under-powered; multi-root and unidentifiable evaluation NOT RUN in effect |
| D-031 | medium (tooling) | heredoc patch wrote a backspace into a test regex (vacuous) | fixed + repo hygiene test (v1.4 branch) |
| V12-05 | low | `robust` uses `ScenarioSpec.extraction_purposes` (a declaration, not a parser) | documented in the threat model |

## Mutation / effectiveness evidence
v1.2 audit positive controls (10 tests) detect each planted leak. The v1.1 mutation checks (IR-004/011/017, R2-014)
were **NOT re-run** in v1.2 (their script lived in a scratch directory); their regression tests still pass in the
full suite. Mutation checks for later fixes are in `experiments/v1.3/`, `v1.4/`, `v1.5/`.
