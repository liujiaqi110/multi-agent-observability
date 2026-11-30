# v2.0 Gate Matrix

Each gate is reported separately; no averaging (AGENTS.md §10). Verdicts: PASS, FAIL, INCONCLUSIVE (evidence
insufficient), NOT RUN (could not be executed). Evidence paths are relative to the repository root.

| Gate | Verdict | Decisive evidence | What blocks a PASS |
|---|---|---|---|
| **G-ENG** engineering release | **PASS** (local evidence) | full suite Windows 253 passed / 2 skipped and Linux replica 253 / 2 (`experiments/v1.6/logs/full_suite_d054.txt`, `ci_replica_linux_run4.txt`); PG suite 12 passed; clean bring-up from empty volumes, production profile 28/28 (`experiments/v2.0/logs/bringup_20261127T073714.json`) and staging profile 29/29 (`bringup_20261127T073945.json`); migration ledger; rollback drill PASS | remote CI not executed (counted under G-OPS) |
| **G-SEC** security | **INCONCLUSIVE** | isolation negatives in unit, PG-RLS and real-stack tests (0 successful cross-tenant reads/writes); isolated review R3: 2 critical + 1 high + 6 medium found and fixed, mutation 7/7; D-052/D-054 found by later checks and fixed; bandit (medium/high) clean, secret scan 0 findings (`experiments/v2.0/logs/security_scans.txt`, `secret_scan_host.txt`) | third-party review, dependency CVE audit (pip-audit) and image CVE scan **NOT RUN**; only an isolated agent review (not independent, not human); one low finding open (R3-010) |
| **G-OPS** operations | **FAIL** | `docs/v1.6/release_report.md`: SLO met only at 25 % of the frozen target load; RPO 5 min not met; soak 20 min instead of 168 h | target-load capacity, WAL archiving/PITR, 168 h soak, remote CI, alert delivery, Kubernetes — FAIL or NOT RUN |
| **G-ALG** algorithm | **FAIL** | `docs/v1.2/RELEASE_REPORT.md`: H1/H2 not supported, clean FPR 10.3 % / 31.3 %, blind human annotation NOT RUN | a new held-out benchmark and real annotators; attribution stays experimental and read-only (it never blocks or triggers anything) |
| **G-PILOT** real pilot | **NOT RUN** | `docs/v2.0/PILOT_REPORT.md` | no authorised real business integration, real users or real traffic |

## Consequence
G-OPS FAIL, G-SEC INCONCLUSIVE, G-ALG FAIL, G-PILOT NOT RUN → **no production-ready claim, no `v2.0` tag.** The
release is tagged locally as **`v2.0-rc.1`** (release candidate). Nothing is pushed or published.

## Scope the evidence supports
A single-host, privately deployed AgentOps platform for **evaluation and staging use** at ≈ 25 % of the frozen target
load (≈ 10 req/s mixed, ≈ 1.25 task/s on the reference workstation), with multi-tenant isolation verified on
PostgreSQL RLS, token/OIDC authentication, audit, OTLP ingest from LangGraph and OpenAI Agents SDK, rule evaluation,
sandbox replay and backup/restore/rollback procedures that were actually drilled.

---

# rc.2 门禁判定（2026-11-30，提交 `d0393cc` 之后；上方 rc.1 结论保留为历史）

判定规则不变：各门禁单独判定，不平均；没有实际证据的项不判 PASS。冻结目标取自 `configs/v1.6/slo.yaml`（未修改）。

| 门禁 | rc.2 判定 | 决定性证据 | 阻止 PASS 的原因 |
|---|---|---|---|
| **G-ENG** 工程发布 | **PASS（本地证据）** | 全量测试 Windows 294 通过 / 2 跳过（`experiments/rc2/release/full_suite_d075_rerun.txt`；一次偶发失败记为 D-076）；PostgreSQL 套件 16 通过（`pg_suite_d075.txt`）；变异检查 P0 6/6、R3 7/7（`mutation_*_final*`）；迁移检查：空库→head、幂等、rc.1 升级、校验和不变（`experiments/rc2/ci/migration_check_20261130.json`）；本地 CI 复刻中不需要 Docker 的作业全部通过（`experiments/rc2/ci/local-20261130/`）；生产 compose 栈多次从空数据卷启动并通过冻结负载（M0/M1 共 5 次） | 远端 CI 与 Linux CI 复刻本轮 NOT RUN（计入 G-OPS） |
| **G-SEC** 安全 | **INCONCLUSIVE** | 真实 PG/RLS 并发跨租户越权成功 0 次（P1 第 8 项）；依赖改动后重扫：pip-audit 47 个运行时包 0 漏洞（`experiments/rc2/security/pip_audit_runtime_d073.json`），Trivy 镜像 `mao:rc2-d073` 0 漏洞、0 密钥（`trivy_rc2_d073.json`）；独立审查子 Agent 审查了 P1 之后的生产代码改动（1 重要 + 3 次要，均已修复：D-075/D-075b） | **第三方 / 人工安全审查 NOT RUN**；子 Agent 审查与开发 Agent 同模型，不等于独立第三方 |
| **G-OPS** 运维 | **FAIL** | PASS 的部分：100% 冻结负载全部 SLO PASS（同环境 M0 两次、M1 三次，`docs/rc2/P2_PERF_FOLLOWUP.md` 第 5 节）；P1 11 项异步并发专项全部 PASS；WAL 归档 + PITR 单机演练 PASS（RPO 14.5 s、RTO 19.2 s，`docs/rc2/DR_REPORT.md`）；容器内 1→4 worker 扩容 3.94×；浸泡运行器真实栈自检 PASS | **168 h 浸泡 NOT RUN**（只有约 5 分钟的工具自检）；**Kubernetes 部署 NOT RUN**（kind 节点镜像本地没有，需用户同意下载）；**告警投递 NOT RUN**（Prometheus / Alertmanager 镜像本地没有）；**远端 CI NOT RUN**（未授权）；异地 WAL 归档 NOT RUN |
| **G-ALG** 算法 | **FAIL**（不变） | `docs/v1.2/RELEASE_REPORT.md`；本轮按 AGENTS.md §8 未改动算法 | 新的预注册独立实验与真实标注 |
| **G-PILOT** 真实试点 | **NOT RUN**（不变） | `docs/v2.0/PILOT_REPORT.md` | 没有授权的真实业务、用户和流量 |

## rc.2 的结论
* G-OPS FAIL、G-SEC INCONCLUSIVE → **不能声明 production-ready，不能打正式 `v2.0` 标签。**
* rc.2 相对 rc.1 的实质进展：异步并发架构与资源配额（P0/P1）、PITR 演练、真实冻结负载下与 rc.1 持平且全部 SLO PASS；本轮修复 D-065–D-075（D-076 为已知偶发项）。
* 性能收益的更正：同环境下，rc.2 在 100% 冻结负载下的延迟与 rc.1 基本持平。此前“P95 减半”的结论不成立（见 P2_PERF_FOLLOWUP 第 5 节）。
* 本机环境风险：Docker 数据盘与项目仓库都位于 USB 移动硬盘（E:），2026-11-30 曾三次掉线，导致 Docker 只读（HANDOVER 第 5.0 节）。

---

# rc.3 门禁判定（2026-11-30，最终回归后；rc.1 / rc.2 结论保留为历史）

rc.2 打标签之后，首次真实 Kubernetes 部署发现了 D-077–D-081，因此修复后按规则使用新的候选标签 `v2.0-rc.3`，rc.2 不覆盖。

| 门禁 | rc.3 判定 | 决定性证据 | 阻止 PASS 的原因 |
|---|---|---|---|
| **G-ENG** 工程发布 | **PASS（本地证据）** | 全量测试 304 通过 / 2 跳过（`experiments/rc2/release/full_suite_rc3.txt`）；PG 套件 16 通过；变异检查 P0 6/6、R3 7/7；迁移检查 PASS；Helm chart **首次真实部署**于 kind：安装、滚动更新、回滚、drain 全部 PASS（`docs/rc2/KUBERNETES_REPORT.md`） | 远端 CI NOT RUN |
| **G-SEC** 安全 | **INCONCLUSIVE** | 真实集群内多租户隔离 PASS（Service + 令牌 + RLS）；NetworkPolicy 实际生效；最小权限的指标角色（D-078）；产品镜像 pip-audit 0、Trivy 0（rc.2 重扫后运行时依赖无变化）；独立审查子 Agent（D-075） | 第三方 / 人工安全审查 NOT RUN（用户暂缓）；测试基础设施镜像的 CVE 不计入产品，但生产需使用打过补丁的版本 |
| **G-OPS** 运维 | **FAIL** | 已 PASS：100% 冻结负载 SLO、P1 11 项异步并发专项、PITR（单机）、容器内扩容 3.94×、kind 部署全部验收项、Prometheus 采集、告警触发 / 投递 / 去重 / 恢复（`MaoDatabaseDown` 端到端） | **168 h 浸泡 NOT RUN**（用户暂缓，不在移动硬盘上执行）；远端 CI NOT RUN；真实外部告警渠道 NOT RUN；异地 WAL 归档 NOT RUN；多节点 / 高可用 NOT RUN |
| **G-ALG** 算法 | **FAIL**（不变） | 本轮未修改算法 | 新的预注册独立实验与真实标注 |
| **G-PILOT** 真实试点 | **NOT RUN**（不变） | — | 没有授权的真实业务、用户和流量 |

## rc.3 结论
* **以 Release Candidate 形式交付**（用户已明确：不要求全部生产门禁通过）。不能声明 production-ready，不打正式 `v2.0` 标签。
* 相对 rc.2 的修复：Helm 部署从“不可用”变为“已在 kind 中实测可用”（D-077），监控与告警从“数据库宕机时失效”变为“端到端实测有效”（D-080 / D-081），抓取改为最小权限（D-078 / D-079）。
* 未解决：D-076（偶发测试失败，未复现、未归因）；其余缺陷均已修复。
