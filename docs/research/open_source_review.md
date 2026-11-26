# P0 开源调研：多智能体可观测与评测

调研日期：2026-11-26（UTC+8）。方法：通过 GitHub REST API 获取元数据，`git ls-remote` / `git clone --depth 1 --filter=blob:none` 获取 HEAD commit 与文件树，并按需读取关键源码文件。**未部署运行**这些项目（避免下载大量镜像、不注册任何云服务），因此“部署条件”来自仓库内 Dockerfile/compose/文档，属于**静态核实**，非运行验证。

复现命令（在任意空目录）：

```bash
git clone --depth 1 --filter=blob:none --no-checkout https://github.com/langfuse/langfuse
git -C langfuse ls-tree -r --name-only HEAD | grep trace-graph-view
git -C langfuse show HEAD:web/src/features/trace-graph-view/README.md
```

## 1. 汇总表

| 项目 | 仓库 | HEAD commit（调研时） | 许可证（读 LICENSE 文件核实） | 最近 push | 形态 |
|---|---|---|---|---|---|
| Langfuse | https://github.com/langfuse/langfuse | `df64daee50d447d27e6aec7a7b9c253c0b4c5fe5` | MIT（`ee/`、`web/src/ee/`、`worker/src/ee/`、`packages/shared/src/server/ee/` 目录除外，另有商业许可） | 2026-11-25 | SDK + 后端 + 前端 + 评测 |
| Arize Phoenix | https://github.com/Arize-ai/phoenix | `731b6817a2f881492c1a89f771a03016144aacd2` | **Elastic License 2.0**（禁止作为托管服务提供） | 2026-11-26 | 后端 + 前端 + evals 库 |
| LangWatch | https://github.com/langwatch/langwatch | `3d3ad36ee659d61a329f472fc19e02c6ad4fa8f2` | Apache-2.0（LICENSE.md）；含 `enterprise/` 模块 | 2026-11-26 | 平台（后端+前端） |
| Scenario | https://github.com/langwatch/scenario | `28da17fedb6752a75a6ec9f10322fc34dd73432b` | Apache-2.0 | 2026-11-25 | 测试框架（Python/JS SDK） |
| AgentOps | https://github.com/AgentOps-AI/agentops | `f8e907b92dabe47232978023fdcb01e2a7d4b752` | SDK：MIT；`app/`（后端+Dashboard）：**Elastic License 2.0**（`app/LICENSE`） | 2026-06-25 | SDK + 后端 + 前端 |
| AgentTrace（论文） | arXiv:2603.14688 “AgentTrace: Causal Graph Tracing for Root Cause Analysis in Deployed Multi-Agent Systems” | — | 论文；**未找到官方代码仓库链接**（arXiv 摘要页未给出） | 2026-03-16 发布 | 算法 |
| tensorstax/agenttrace（同名仓库） | https://github.com/tensorstax/agenttrace | `ab9999b5d4ddc906889e84886c4157631f7189ba`（最后提交 2025-04-01） | MIT | 2025-04-01 | 轻量 trace 库 + 前端；**与上述论文无证据关联**，且已约 19 个月无提交，仓库内提交了 `frontend/node_modules` |

> “此前提出的 AgentTrace”无法确认指哪一个：GitHub 上至少 8 个同名仓库（luoyuctl/agenttrace 为 Rust TUI、Rxflex/agenttrace 为单步调试器等）。与本项目“因果图根因归因”最相关的是 arXiv:2603.14688，其代码**未核实**。本项目据其摘要的思想（从执行日志重建因果图、从错误表现反向追踪、用结构与位置信号排序、不需 LLM）**独立实现**，不复制任何代码，且不宣称复现了论文指标。

## 2. 逐项核实

### 2.1 Langfuse
- 关键文件：
  - OTLP 接入：`packages/shared/src/server/otel/OtelIngestionProcessor.ts`、`ObservationTypeMapper.ts`；
  - Agent 图：`web/src/features/trace-graph-view/`（`buildStepData.ts`、`buildExpandedGraph.ts`、`fns/mapAgentGraphRecord.ts`）；
  - 评测：`fern/apis/server/definition/evaluators.yml`、`evaluation-rules.yml`；
  - 存储：Postgres（Prisma 迁移 `packages/shared/prisma/migrations/`）+ ClickHouse（`packages/shared/clickhouse/migrations/`）。
- 实际数据流：SDK/OTLP → ingestion processor → ClickHouse observations；UI 通过 tRPC `getAgentGraphData` 拿 observation 记录。
- **多 Agent 拓扑的真实实现方式**（读源码）：`trace-graph-view/README.md` 写明图是 **read-only**；无 LangGraph 元数据时，`buildStepData` 使用“**timing-based step inference**”，`buildExpandedGraph` 的边来自“instrumented hierarchy + **happened-before sibling ordering**”。`mapAgentGraphRecord.ts` 中节点名直接取 observation `name`。即：拓扑是**父子层级 + 时间先后**推断，**没有显式的 Agent 间消息 send/receive 关联**——这正是 AGENTS.md §7 禁止的“把时间先后当因果”。
- 回放：未发现执行回放/重执行实现（只有 trace 查看）。
- 部署：docker compose（Postgres、ClickHouse、Redis、MinIO、web、worker），资源较重。

### 2.2 Arize Phoenix
- 关键文件：`src/phoenix/server/grpc_server.py`（OTLP gRPC 接收）、`src/phoenix/server/api/routers/v1/traces.py`、`spans.py`、`src/phoenix/db/models.py`、`src/phoenix/trace/dsl/query.py`（span 查询 DSL）。
- 评测：仓库含 judge 对齐相关任务（`evals/harbor/datasets/eval-workflows/tasks/improve-judge/`、`judge-trust/`），说明支持 LLM-as-judge 与校准工作流。
- 多 Agent：以 OpenInference 语义约定为主的 span 树；未发现 Agent 间消息因果边、故障注入或根因归因。
- 许可证 **ELv2**：允许使用和修改，但禁止以托管服务提供；**不可复制源码到本项目**。
- 部署：单容器 + 可选 Postgres，较轻。

### 2.3 LangWatch
- 规模大（HEAD 文件树 43,753 个文件，含 Go/TS 多应用 monorepo）。关键：`dev/scripts/upgrade-rehearsal/otlp-batch.mjs`（OTLP 批量入口验证）、`apps/tasks/src/storage-seed/dashboards-demo-otlp.ts`。
- 平台提供 trace、评测、数据集、仿真（与 Scenario 联动）。未发现跨 Agent 消息关联 / 因果根因归因的实现（基于文件名检索与抽样阅读，**检索未覆盖全部源码，结论为“未发现”而非“不存在”**）。

### 2.4 Scenario（langwatch/scenario）
- 关键文件：`python/scenario/scenario_executor.py`、`judge_agent.py`、`user_simulator_agent.py`、`red_team_agent.py`、`pytest_plugin.py`、`cache.py`。
- 实际机制（读 `judge_agent.py`）：Judge Agent 按 criteria 列表给出 verdict；可拉取 OpenTelemetry traces（`expand_trace`、`grep_trace` 工具），并在系统提示中要求“trace 不完整时依赖内部行为的 criteria 标为 inconclusive，never passed”。这与 AGENTS.md §8.2 “解析失败不可记为通过”的原则一致，可借鉴**思想**（三值判定：pass/fail/inconclusive）。
- 定位：场景驱动的 Agent 测试（模拟用户 + Judge），不是可观测后端；无拓扑与归因。

### 2.5 AgentOps
- SDK：`agentops/client/client.py`、`agentops/instrumentation/agentic/langgraph/instrumentation.py`（基于 OTel 的框架插桩，MIT）。
- Dashboard：`app/dashboard/app/(with-layout)/traces/_components/session-replay.tsx`、`graph-view.tsx`。读源码：`session-replay.tsx` 以 `SpansGanttChart` 展示 span 列表 + 各框架（CrewAI/ADK/Agno/AG2）可视化组件——即“session replay”为**只读的 span 浏览/甘特图**，**不是**记录输出回放或重执行。
- `app/` 为 ELv2，不能复制。

## 3. 能力对照（是否真实实现）

| 能力 | Langfuse | Phoenix | LangWatch | Scenario | AgentOps |
|---|---|---|---|---|---|
| OTLP 接收 | 是（源码） | 是（gRPC 源码） | 是 | 否（消费 trace） | SDK 导出 |
| 跨 Agent trace（同 trace 内） | 是（层级） | 是（层级） | 是 | — | 是 |
| 显式 Agent 消息因果边（send/receive span link） | **未发现**；时间推断 | 未发现 | 未发现 | — | 未发现 |
| 拓扑图 | 只读，层级+时间推断 | 否（span 树） | 未核实 | 否 | graph-view（未深入核实） |
| 回放 | 否 | 否 | 未发现 | 有 `cache.py`（LLM 调用缓存，未深入） | 只读 span 浏览 |
| 评测 | 规则/LLM judge/人工 score | evals 库 + judge 校准 | 是 | Judge + 模拟用户 | 弱 |
| 故障注入 | 否 | 否 | 否 | red team（安全向） | 否 |
| 根因归因 | 否 | 否 | 否 | 否 | 否 |

## 4. 结论：自研与复用边界

1. **复用（作为依赖，许可证兼容）**：OpenTelemetry Python SDK / OTLP proto（Apache-2.0）用于 span 模型、上下文传播（W3C traceparent）、OTLP 导出与解析；FastAPI（MIT）、Pydantic（MIT）、SQLAlchemy（MIT）、React（MIT）、React Flow（`@xyflow/react`，MIT）、ECharts（Apache-2.0）。
2. **不复制源码**：Phoenix、AgentOps `app/` 为 ELv2；Langfuse `ee/` 为商业许可。仅借鉴公开的设计思想（三值 judge 判定、OTLP 作为接入协议）。
3. **必须自研**（调研中未发现任何项目真实实现）：显式 Agent 消息因果边、故障注入（带真值隔离）、基于依赖图的根因归因及其 benchmark、三种回放模式区分、回归门禁统计。
4. **互操作**：本平台 trace 可通过 OTLP/HTTP 导出到 Langfuse/Phoenix 等兼容后端（v0.2 用本平台自身的 OTLP 接收端完成导出往返验证；**未对 Langfuse/Phoenix 实例做导出验证**——NOT RUN）。

## 5. 局限

- 文件名检索 + 抽样阅读，非全量代码审计；“未发现”不等于“不存在”。
- 未运行这些平台；部署条件为静态核实。
- star 数、push 时间为调研时刻快照。
