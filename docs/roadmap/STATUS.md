# STATUS (live breakpoint)

Last update: 2026-11-30 (+08:00)，rc.3 收尾。**交接断点：`docs/roadmap/HANDOVER.md` 第 5.000 节。** 标签：rc.1 = bce6473、rc.2 = 5c7ee0a（均未移动）、**rc.3 = 本轮最终提交**。门禁（GATE_MATRIX rc.3）：G-ENG PASS（本地）/ G-SEC INCONCLUSIVE / G-OPS FAIL / G-ALG FAIL / G-PILOT NOT RUN；以 Release Candidate 交付（`docs/rc2/RELEASE_REPORT_RC3.md`）。本轮：kind 部署 + Prometheus + Alertmanager 全部验收项 PASS（`docs/rc2/KUBERNETES_REPORT.md`，r7 为最后一次）；修复 D-077–D-081；最终回归 304/2、PG 16、变异 6/6 + 7/7；D-076 未复现、未归因。按用户指令：不再启动 Kubernetes 验证，不再修改业务代码；168 h 浸泡与第三方审查暂缓。

| Version | Branch / tag | Gate | Report |
|---|---|---|---|
| v1.1 baseline | tag `v1.1` = 627f68c | — | BASELINE_AUDIT.md |
| v1.2 | `feature/v1.2-independent-validation`, tag `v1.2-research` = fccdf98 | G-ALG **FAIL**; human annotation NOT RUN; DeepSeek full run BLOCKED | docs/v1.2/RELEASE_REPORT.md |
| v1.3 | `feature/v1.3-production-runtime` | engineering drills PASS | docs/v1.3/ |
| v1.4 | `feature/v1.4-security-governance` | original G-SEC PASS **retracted** (R3-001/002, fixed in 076fd87) | docs/v1.4/release_report.md |
| v1.5 | `feature/v1.5-integration-gateway` | real-framework E2E PASS | docs/v1.5/ |
| v1.6 | `feature/v1.6-sre-deployment` | G-OPS **FAIL** | docs/v1.6/release_report.md |
| v2.0 | `feature/v2.0-production-release`, local tag `v2.0-rc.1` | G-ENG PASS (local) · G-SEC INCONCLUSIVE · G-OPS FAIL · G-ALG FAIL · G-PILOT NOT RUN | docs/v2.0/GATE_MATRIX.md |
| v2.0-rc.2 | same branch, in progress（安全专项完成；ADR-003 异步核心完成；P0 背压与配额完成；P1 专项验证与 M1 完成；PITR/K8s/告警/CI 复刻/浸泡未完成） | gates re-evaluated at the end of rc.2（未更新） | docs/roadmap/HANDOVER.md |

No branch or tag has been pushed. Worktree for v1.3–v2.0: `E:\AI\mao-v13`; v1.2 work: `E:\AI\multi-agent-observability`.

## Next steps that need the user
1. Authorise (or not) a push of the branches/tags and a remote CI run.
2. Provide a target host (Linux) for capacity measurement and a 168 h soak; WAL archiving setup.
3. Budget for third-party security review / CVE scanning, paid-LLM evaluation, and real annotators.
4. A real pilot tenant (owner, data agreement, success criteria) for G-PILOT.

## Engineering follow-ups (no authorisation needed)
Asynchronous/batched native span persistence with an explicit durability contract (capacity); async handlers that
still call the synchronous store; pure-ASGI middleware; shared rate limiter; R3-010.
