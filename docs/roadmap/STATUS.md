# STATUS (live breakpoint)

Last update: 2026-11-30 (+08:00)，第二次会话。**交接断点：见 `docs/roadmap/HANDOVER.md` 第 1、5、6 节。** rc.1 = bce6473 未移动，rc.2 标签未创建。本次完成：D-071 修复（变异脚本，P0 6/6、R3 7/7 复测）；D-072 修复（全局模型槽位泄漏、释放失败丢弃响应；代码审查发现，单元回归）；本地 CI 复刻中不需要 Docker 的作业全部通过（`experiments/rc2/ci/local-20261130/`）；浸泡运行器机制修复与测试；kind_verify、多进程过载复测、OTLP 消融脚本已写好。**外部阻塞：Docker Desktop 数据盘 I/O 错误后无法启动**（详见 `docs/rc2/P2_PERF_FOLLOWUP.md` 第 4 节），所有需要 PostgreSQL/Docker 的实验 NOT RUN。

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
