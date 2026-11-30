# MAO · 多智能体可观测性与评测平台

[English](README.en.md) · **当前版本：`v2.0-rc.3`（Release Candidate，发布候选）——不是生产就绪版本。**

MAO 是一个可自托管的 AgentOps 平台，覆盖多智能体执行的全过程：
* 跨 Agent 的分布式追踪（OpenTelemetry / OTLP）与通信拓扑；
* 结果与轨迹评测、故障注入、实验性根因归因、三种回放模式；
* 多租户安全与持久化任务队列。

技术栈：FastAPI + React + PostgreSQL，提供 Docker Compose 与 Helm chart 部署方式。

## 发布状态（请先阅读）

| 门禁 | 结论 | 含义 |
|---|---|---|
| G-ENG 工程 | **PASS（本地证据）** | 功能、迁移、回归、部署、回滚有实证；远端 CI 结果见本次 Release 说明 |
| G-SEC 安全 | **INCONCLUSIVE** | 自动化扫描与负向测试通过；**没有第三方或人工安全审查** |
| G-OPS 运维 | **FAIL** | 168 小时浸泡、外部告警渠道、异地 WAL 归档、多节点高可用均**未执行** |
| G-ALG 算法 | **FAIL** | 归因算法未通过独立预注册实验，仅为实验性、只读功能 |
| G-PILOT 试点 | **NOT RUN** | 没有真实业务、真实用户和真实流量 |

* 已知问题 **D-076**：实验性归因有一次偶发测试失败，60 次复现均未再现，**原因尚未明确**（不影响平台功能）。
* 完整门禁与证据见 [`docs/v2.0/GATE_MATRIX.md`](docs/v2.0/GATE_MATRIX.md)；发布报告见 [`docs/rc2/RELEASE_REPORT_RC3.md`](docs/rc2/RELEASE_REPORT_RC3.md)。

## 经过实测的技术成果

所有数字都来自仓库中保存的原始产物，测量环境为单台 Windows 工作站 + Docker Desktop。

| 方面 | 结果 | 证据 |
|---|---|---|
| 自动化测试 | **304 项通过，2 项跳过**；PostgreSQL 测试 **16 项通过**；变异检查 6/6、7/7 | `experiments/rc2/release/full_suite_rc3.txt`、`pg_suite_rc3.txt` |
| 全链路异步并发 | 异步 API / OTLP 接入、异步 PostgreSQL 驱动与连接池、trace 写入与执行解耦、有界背压、在途上限、模型并发配额；11 项异步并发专项全部 PASS | [`docs/rc2/ASYNC_CONCURRENCY_REPORT.md`](docs/rc2/ASYNC_CONCURRENCY_REPORT.md) |
| 1000 个在途任务 | 1000 个任务全部进入终态，1000 条 trace 完整，每个任务只执行一次；同时执行的任务数上限为 32（区分排队与执行） | 同上，第 4 项 |
| 横向扩容 | 容器内 1 → 4 个 worker，积压任务吞吐 **约 3.94 倍**（3.72 → 14.72 个/秒） | [`docs/rc2/P2_PERF_FOLLOWUP.md`](docs/rc2/P2_PERF_FOLLOWUP.md) 第 6 节 |
| 冻结负载 SLO | 100% 冻结负载下全部 SLO 通过；与 rc.1 同环境对比，延迟基本持平 | 同上，第 5 节 |
| 分布式追踪 | OpenTelemetry SDK 与 OTLP/HTTP 接入，提供 LangGraph、OpenAI Agents SDK 适配；冻结负载下 span 完整率 100%（36000/36000） | `tests/integration/test_v15_*` |
| 多租户安全 | PostgreSQL 行级安全（RLS）、RBAC、令牌与 OIDC 认证、审计日志；并发跨租户越权成功 0 次；Kubernetes 集群内隔离测试通过 | [`docs/rc2/KUBERNETES_REPORT.md`](docs/rc2/KUBERNETES_REPORT.md) |
| WAL / PITR 容灾 | 实测 **RPO 14.5 秒、RTO 19.2 秒**；时间点恢复结果与快照完全一致。**限制：归档与数据库位于同一台机器、同一块磁盘，演练只覆盖容器与数据卷丢失，不覆盖整机丢失** | [`docs/rc2/DR_REPORT.md`](docs/rc2/DR_REPORT.md) |
| Kubernetes | 在 kind 上用 Helm 实际部署；滚动更新期间 585 次探测 0 失败；worker 2 → 4 个约 2 倍提速；强杀 Pod 后自动恢复；worker 优雅退出（drain）；回滚；非 root、只读根文件系统、NetworkPolicy 实际生效 | 同上 |
| 监控与告警 | Prometheus 抓取（最小权限令牌）+ Alertmanager：数据库宕机告警的**触发、投递、去重与恢复**端到端实测通过 | 同上 |

## 架构

```mermaid
flowchart LR
  subgraph Clients["客户端"]
    SDK["Agent / SDK<br/>OpenTelemetry"]
    UI["React UI"]
    PROM["Prometheus"]
  end
  subgraph API["API（FastAPI，异步）"]
    MW["鉴权 · RBAC · 在途上限 · 请求体限制"]
    OTLP["OTLP 接入<br/>（span 上限、去重）"]
    CTRL["任务 / trace / 评测接口"]
    MET["/metrics<br/>（metrics_reader）"]
  end
  subgraph Workers["Worker（多进程，有界并发）"]
    ORCH["编排器<br/>（DAG、背压、重试、超时）"]
    TW["TraceWriter<br/>（按租户批量提交）"]
    QUOTA["模型并发配额<br/>（进程 / 全局）"]
  end
  PG[("PostgreSQL<br/>RLS · 持久队列 · 租约与 fencing")]
  AM["Alertmanager"]
  SDK -->|OTLP/HTTP| OTLP
  UI --> CTRL
  PROM -->|抓取| MET
  PROM --> AM
  MW --> OTLP & CTRL & MET
  OTLP --> PG
  CTRL -->|入队| PG
  PG -->|领取 / 租约| ORCH
  ORCH --> TW --> PG
  ORCH --> QUOTA
```

设计决策见 [`docs/architecture/adr-003-async-concurrency.md`](docs/architecture/adr-003-async-concurrency.md)。

## 快速开始

```bash
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python -m pytest -q tests/                            # 不需要 PostgreSQL 的测试
python -m agent_observability serve                   # 开发模式：http://127.0.0.1:8000
```

* 生产 profile（Docker Compose + PostgreSQL）：`docker-compose.prod.yml`，运维手册见 `docs/v1.6/runbooks.md`。
* Kubernetes：`deploy/helm/mao`。启用监控前，请阅读 `docs/rc2/KUBERNETES_REPORT.md` 和 `values.yaml` 中关于 `networkPolicy.metricsFromNamespaceLabel`、`metrics-token-sha256`、`<release>-api-metrics` 的说明；指标令牌通过 `mao admin issue-metrics-token` 签发。

## 文档索引

* rc.3 发布报告：[`docs/rc2/RELEASE_REPORT_RC3.md`](docs/rc2/RELEASE_REPORT_RC3.md)
* 门禁矩阵（含 rc.1 / rc.2 历史结论）：[`docs/v2.0/GATE_MATRIX.md`](docs/v2.0/GATE_MATRIX.md)
* 缺陷记录 D-065–D-081：[`docs/rc2/DEFECTS_RC2.md`](docs/rc2/DEFECTS_RC2.md)
* 安全扫描：[`docs/rc2/SECURITY_SCAN_REPORT.md`](docs/rc2/SECURITY_SCAN_REPORT.md)；发布前审核：`experiments/rc2/release/prepublish/PREPUBLISH_CHECK.md`
* 历史版本（v1.x）报告：`docs/reports/`、`docs/v1.*`（其中部分结论已被后续版本更正）

## 许可证

本仓库**目前没有附带开源许可证**。在作者添加许可证之前，代码保留全部权利，仅供查看。
