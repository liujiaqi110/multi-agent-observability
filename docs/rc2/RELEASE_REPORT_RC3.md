# v2.0-rc.3 发布报告（Release Candidate，2026-11-30）

**性质：发布候选（RC），不是生产就绪版本。** 五大门禁：G-ENG **PASS**（本地证据）· G-SEC **INCONCLUSIVE** · G-OPS **FAIL** · G-ALG **FAIL** · G-PILOT **NOT RUN**（`docs/v2.0/GATE_MATRIX.md` rc.3 一节）。

## 标签

| 标签 | 提交 | 说明 |
|---|---|---|
| `v2.0-rc.1` | `bce6473` | 历史，未移动 |
| `v2.0-rc.2` | `5c7ee0a` | 异步并发改造 + P0–P3 验证；其 Helm 部署有 D-077（不可用） |
| `v2.0-rc.3` | 本报告所在提交 | rc.2 + 首次真实 Kubernetes 验证中发现的 D-077–D-081 修复 |

## rc.2 → rc.3 的主要内容

* **异步并发架构（ADR-003）**：异步 API / OTLP 热路径、异步数据库驱动、trace 写入解耦与批量提交、编排器背压、单 trace span 上限、API 在途上限、模型并发配额（进程内 + 可选的 PostgreSQL 全局配额）、评测作业化。
* **验证**：P1 11 项异步并发专项全部 PASS（`docs/rc2/ASYNC_CONCURRENCY_REPORT.md`）；同环境 M0/M1 冻结负载全部 SLO PASS，延迟与 rc.1 持平；容器内扩容 1→4 worker 为 3.94×（`docs/rc2/P2_PERF_FOLLOWUP.md`）；WAL 归档 + PITR 演练 PASS，RPO 14.5 s、RTO 19.2 s（`docs/rc2/DR_REPORT.md`）；迁移检查 PASS；kind 部署、监控与告警全部验收项 PASS（`docs/rc2/KUBERNETES_REPORT.md`）。
* **缺陷**：D-065–D-081 已修复（D-076 除外），每项都有回归测试或证据（`docs/rc2/DEFECTS_RC2.md`）。其中对安全和运维影响较大的：
  * D-072：数据库断连时丢失模型响应；
  * D-073：OTLP P50 回退；
  * D-075：全局配额下不同模型互相阻塞；
  * D-077：Helm 部署不可用；
  * D-078：抓取指标需要平台管理员令牌；
  * D-080 / D-081：数据库宕机时告警失效。

## 最终回归（rc.3 代码）

| 项 | 结果 | 证据 |
|---|---|---|
| 全量测试（Windows） | 304 通过 / 2 跳过 | `experiments/rc2/release/full_suite_rc3.txt` |
| PostgreSQL 套件 | 16 通过 | `pg_suite_rc3.txt` |
| 变异检查 | P0 6/6、R3 7/7 | `mutation_p0_rc3.json`、`mutation_check_r3_rc3.txt` |
| 代码检查（ruff）、Helm lint | 通过 | — |
| 依赖与镜像漏洞 | pip-audit 0、Trivy 0（产品镜像）；rc.2 重扫之后运行时依赖没有变化 | `experiments/rc2/security/` |

## 已知问题与风险（必须随本 RC 一起阅读）

1. **不是生产就绪版本**：168 小时浸泡、第三方安全审查、远端 CI、真实外部告警渠道、异地 WAL 归档、多节点 / 高可用、真实试点，均为 NOT RUN。
2. **D-076（未解决）**：实验性归因有一次偶发测试失败，60 次复现均未再现，根因未知；归因是只读的，不影响平台功能。
3. **部署注意事项（Kubernetes）**：
   * 要让 Prometheus 抓取指标，需要设置 `networkPolicy.metricsFromNamespaceLabel`，并用 `mao admin issue-metrics-token` 签发只读令牌；
   * 建议同时在 Secret 中配置 `metrics-token-sha256`，否则数据库宕机时只能依靠 `MaoApiScrapeFailing` 告警；
   * 应抓取 `<release>-api-metrics` 这个 Service。
4. **测试基础设施镜像**（kindest/node、prometheus、alertmanager 的固定旧版本）有已知 CVE，只用于本机验证，生产环境请使用打过补丁的版本（`experiments/rc2/k8s/images/IMAGES.md`）。
5. **验证环境**：单台 Windows 工作站，Docker 数据盘位于 USB 移动硬盘，本轮出现过 3 次因硬盘掉线导致 Docker 只读；所有结论都来自硬盘恢复后的有效运行。
6. 性能更正：此前“rc.2 控制面 P95 减半”的结论已撤回，同环境复测显示与 rc.1 持平（P2_PERF_FOLLOWUP 第 5 节）。
7. 算法（G-ALG）仍为实验性、只读，不会触发任何生产决策。

## 发布范围

本地标签 `v2.0-rc.3`。公开发布（推送 GitHub）需要用户逐项确认远端仓库、分支、标签和可见性后才能执行，不包含任何密钥或凭证文件。
