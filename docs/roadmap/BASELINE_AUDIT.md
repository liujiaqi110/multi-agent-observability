# Baseline audit (v1.1 → v1.2 start)

Date: 2026-11-26. Auditor: development agent (not an independent review).

## Repository state (verified by command)

| Item | Claimed | Verified | Command |
|---|---|---|---|
| v1.1 commit | `627f68c` | `git rev-parse 'v1.1^{commit}'` = `627f68c02fe8…` (annotated tag object `90264ef`) | bash `git rev-parse` |
| v1.1-freeze | `ba05b39` | `ba05b393…` | same |
| v1.0 | `b0e6f66` | `b0e6f666…` | same |
| Working tree | clean | clean except untracked `AGENTS (2).md` (user file, not modified; copied to `docs/roadmap/AGENTS_v1.2-v2.0.md`, sha256 `6f2e6d70…9855` identical) | `git status --short` |
| Branch | — | `feature/v1.2-independent-validation` created from `627f68c` | `git switch -c` |
| Remote | not pushed | no remote push performed | — |
| Python | 3.12 | 3.12.10 (.venv) | `python --version` |

Note: a first `git rev-parse v1.1^{commit}` under Windows PowerShell returned a different SHA because PowerShell mangles `^{}`; re-run under bash gave the correct value. Lesson recorded in DECISIONS.md (D-R01).

## Test baseline (re-run, not copied from reports)

| Suite | Result | Log |
|---|---|---|
| `pytest -q` (offline default, excludes `real_model`, `browser`) | **149 passed, 3 deselected**, exit 0, 69.7 s | `experiments/v1.2/logs/baseline_pytest.txt` |
| `ruff check src tests experiments` | All checks passed, exit 0 | `experiments/v1.2/logs/baseline_ruff.txt` |
| Linux container suite, browser E2E, Ollama, DeepSeek, Jaeger, Docker | **NOT RUN in this audit** (historical records only, `docs/reports/engineering_validation_v1.1.md`) | — |

## Claims re-checked against code

| Historical claim | Finding | Status |
|---|---|---|
| D-025 audit regex backspace fixed | no `\x08` in any `.py` under `src/ tests/ experiments/` (only compiled `.pyc`, irrelevant); `audit_v2.py:115` uses `\b` correctly | VERIFIED |
| Mutation-verified regression tests (IR-004/011/017, R2-014) | test file present; mutation script exists in scratchpad only (not in repo) → re-run deferred to v1.2 P6 and script moved into repo | partially verified |
| Ground truth isolated from attributors | true for attribution modules (import test), **but** `/api/traces/{id}/ground-truth` serves labels to any authenticated caller and the UI shows them → incompatible with blind annotation | **RISK R-001**, fix in v1.2 P4 |
| Same-source signals (fact_check = tool data, coverage = mock parser, hop = injection-coupled) | confirmed in `attribution/semantic.py` (`spec.lookup`, `spec.coverage` → `scenarios/*.parse_*`) | VERIFIED (limitation) |
| Code validators also same-source (R2-004) | `scenarios/code.py` validators recompute with the same test generator | VERIFIED (limitation) |
| Twin traces with the same task id in the same DB (R2-019) | confirmed in `runner_v2.py` | open; v1.2 runner stores twins/relevance runs in a separate DB |
| Single static API token, no tenants/RBAC | confirmed (`api/app.py` middleware) | gap for v1.4 |
| Job queue = in-process worker on a DB table, no lease/heartbeat/fencing | confirmed (`claim_next_job`, `recover_jobs`) | gap for v1.3 |
| No metrics endpoint, no backup/restore drill, no remote CI | confirmed | gap for v1.6 |

## Governance conflicts between AGENTS.md and AGENTS (2).md

| Topic | AGENTS.md | AGENTS (2).md | Rule applied (stricter) |
|---|---|---|---|
| Paid APIs | "禁止…调用付费 API" | small smoke + cost estimate; hundreds of paid calls need budget authorization | DeepSeek: smoke tests ≤ ~60 calls per smoke; full-scale DeepSeek runtime / LLM-attribution evaluations **BLOCKED (budget not authorized)**; local Ollama used for full-scale real-LLM runs |
| Scope | P0 → v1.0 | v1.2 → v2.0 | AGENTS (2).md governs new work; AGENTS.md rules still apply where stricter |
