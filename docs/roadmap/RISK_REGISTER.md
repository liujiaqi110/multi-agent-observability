# Risk register

| ID | Risk | Severity | Owner/version | Mitigation | Status |
|---|---|---|---|---|---|
| R-001 | Ground-truth endpoint visible to any authenticated user/UI breaks blind annotation and label isolation | high | v1.2 P4 / v1.4 | GT endpoint disabled by default (`MAO_EXPOSE_GROUND_TRUTH`), permission-gated in v1.4; annotation endpoints never return GT/attribution | open |
| R-002 | Benchmark tasks written by the same agent that writes the attributor → not truly independent | high | v1.2 | eval templates + mechanism catalogue authored by an isolated subagent with an information-restricted brief; label "procedurally isolated synthetic benchmark" | accepted (cannot be eliminated) |
| R-003 | Synthetic FactProvider correlated with tool data by construction | medium | v1.2 | reference generated from world truth with independent perturbations (missing/stale/conflict/both-wrong/uncertain); parameters pre-registered; labelled synthetic | open |
| R-004 | Paid DeepSeek budget not authorized → real-LLM evidence only from local Ollama (7B) + small DeepSeek smoke | medium | v1.2 | report DeepSeek full runs as BLOCKED; never mix with mock | open |
| R-005 | No human annotators → no human agreement, G-ALG cannot reach PASS | high | v1.2 | HUMAN_ANNOTATION = NOT RUN; annotation tooling delivered and tested | blocked (external) |
| R-006 | Single-process in-app worker loses/duplicates jobs on crash | high | v1.3 | lease + heartbeat + fencing token queue on PostgreSQL | open |
| R-007 | Single shared static token, no tenant isolation | critical (for production) | v1.4 | tenants/RBAC/hashed tokens/RLS | open |
| R-008 | No remote CI / push authorization | medium | v1.6 | local container replica, GitHub Actions status NOT RUN | blocked (external) |
| R-009 | No real enterprise pilot | high (for G-PILOT) | v2.0 | staging sample app; PILOT NOT RUN | blocked (external) |
| R-010 | 168 h soak and multi-node HA not executable on this workstation in session time | medium | v1.6 | short soak with actual duration reported; Helm template marked untested | blocked (time/infrastructure) |
| R-011 | Context/session limits interrupt long work | medium | all | STATUS.md breakpoint + resume commands kept current | ongoing |
