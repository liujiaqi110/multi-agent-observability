# Decisions log

| ID | Date | Decision | Reason | Alternatives rejected |
|---|---|---|---|---|
| D-R01 | 2026-11-26 | Git revision expressions with `^{}` are run under bash, not PowerShell | PowerShell rewrote `v1.1^{commit}` and returned a wrong SHA | — |
| D-R02 | 2026-11-26 | Stricter rule wins between AGENTS.md and AGENTS (2).md; DeepSeek limited to smoke tests (≤ ~60 calls each); full real-LLM evaluation uses local Ollama `qwen2.5:7b` | no explicit paid budget authorization | running hundreds of DeepSeek calls |
| D-R03 | 2026-11-26 | v1.2 reuses the existing data/approval/rag workflows as the *system under test* but adds a separate `world/` package (fact provider, environment conditions) and a new generator that does not import attribution code or mock parsers | minimal change; the attributor must be tested on the existing runtime; isolation is enforced by an import audit with planted-leak tests | rewriting workflows |
| D-R04 | 2026-11-26 | Root cause (benchmark definition) = an anomaly whose presence alone changes the final result relative to a clean twin run; anomalies that do not change the result are "non-fatal" | operational definition that separates anomalies, non-fatal recovery and root cause without using the attributor | "every injected fault is a root cause" (v1.1) |
| D-R05 | 2026-11-26 | Interventions are full re-executions in an isolated SQLite database with component-level repair (conditions attached to the repaired component removed, all other persistent conditions kept, transient conditions not re-applied) | real re-execution, no trace editing, no side effects in the main DB | recording-based counterfactual (v1.1), which assumed all faults transient |
