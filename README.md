# MAO · Multi-Agent Observability & Evaluation Platform

一个可本地运行、可复现的多智能体可观测性与自动化评测平台：跨 Agent 执行追踪、通信拓扑、结果/轨迹评测、故障注入、根因归因（含基线对比与反事实验证）、三种回放模式、Benchmark 与回归门禁，配套 React UI、FastAPI、SQLite/PostgreSQL、Docker Compose。

> **v1.1** 状态与限制请先读 [`docs/reports/final_review_v1.1.md`](docs/reports/final_review_v1.1.md)；统计结果见 [`docs/reports/statistics_v1.1.md`](docs/reports/statistics_v1.1.md)，v1.0→v1.1 对比见 [`docs/reports/comparison_v1.0_v1.1.md`](docs/reports/comparison_v1.0_v1.1.md)。v1.0 报告（`final_review.md`、`benchmark.md`）保留为历史记录，其中部分结论已被更正。**本项目不是生产就绪系统**：评测数据为合成数据，人工校准未执行（NOT RUN）。

## v1.1 新增

- 5 个多 Agent 工作流：旅游规划、多 Agent RAG、软件开发、数据分析、企业审批（`src/agent_observability/scenarios/`）
- 静默语义故障：模型生成错误、约束遗漏、信息丢失、消息篡改、事实篡改（通用故障算子，`fault_injection/operators.py`）
- 语义感知图归因 `semantic_graph`（语义核验 + 数据血缘 + 跨跳一致性 + 传播抑制）及消融；新基线 dep_backtrack、error_propagation、LLM 归因（DeepSeek）
- Benchmark v2：dev2 150 / cal2 50 / eval2 500 个独立任务，实体、模板、故障机制按拆分隔离；eval2 在算法与门禁冻结（tag `v1.1-freeze`）之后生成
- 环境噪声稳健性条件、反事实中的持久故障环境、任务级配对统计（Wilson CI、配对 bootstrap、McNemar、Holm）
- API token 认证、数据留存清理、持久化任务队列、浏览器自动化 E2E、Ollama 测试、Jaeger OTLP 兼容测试

## 快速开始（Windows / PowerShell）

```powershell
cd E:\AI\multi-agent-observability
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
cd frontend; pnpm install; pnpm build; cd ..
.venv\Scripts\python -m agent_observability serve      # http://127.0.0.1:8000
```

Linux/macOS 相同，把 `.venv\Scripts\python` 换成 `.venv/bin/python`。

### Docker（PostgreSQL + 独立真值库）

```powershell
$env:MAO_API_TOKEN="<choose-a-token>"; docker compose up -d --build   # http://127.0.0.1:8000（只绑定回环地址）
```

可选：`$env:MAO_MODEL_PROVIDER="deepseek"` 并设置 `DEEPSEEK_API_KEY` 后再启动，或在 UI 中按次选择 provider。

## 模型 provider

| provider | 说明 | 配置 |
|---|---|---|
| `mock`（默认） | 确定性规则桩，**不是语言模型**，离线、零成本；token/cost 记为 null | 无 |
| `deepseek` | DeepSeek API（OpenAI 兼容） | `DEEPSEEK_API_KEY`，可选 `MAO_DEEPSEEK_MODEL`、价格 `MAO_DEEPSEEK_PRICE_*` |
| `ollama` | 本地模型（默认 qwen2.5:7b） | `MAO_OLLAMA_BASE_URL`、`MAO_OLLAMA_MODEL` |
| `openai_compatible` | 任意兼容服务 | `MAO_OPENAI_BASE_URL/API_KEY/MODEL` |

所有配置见 [`.env.example`](.env.example)。密钥只从环境变量读取。

## 常用命令

```powershell
.venv\Scripts\python -m pytest -q                         # 离线测试（unit/integration/e2e，mock）
.venv\Scripts\python -m pytest -q -m real_model           # 真实模型测试（需 DEEPSEEK_API_KEY）
.venv\Scripts\python -m agent_observability run --request "Plan a 3-day trip from Tokyo to Seoul for 2 travelers with a total budget of 2500 USD."
.venv\Scripts\python -m agent_observability benchmark --split test --seeds 1,2,3 --cf
.venv\Scripts\python -m agent_observability gate --baseline <run_id> --candidate <run_id>
.venv\Scripts\python -m agent_observability audit         # 数据泄漏审计（v1 历史集）
.venv\Scripts\python -m agent_observability audit2        # v2 泄漏审计
.venv\Scripts\python -m agent_observability benchmark2 --split eval2 --cf   # v2 基准（每任务一条记录）
.venv\Scripts\python experiments/run_v11.py c0            # 预注册实验 C0（另有 c1 / c2 / llm）
.venv\Scripts\python experiments/report_v11.py --c0 <id> --c1 <id> --c2 <id>
.venv\Scripts\python -m pytest -q -m browser tests/e2e/test_ui_browser.py   # 浏览器 E2E（需 frontend/dist 与 Chromium）
.venv\Scripts\python -m agent_observability replay <trace_id> --mode recorded
```

## UI

- **Runs & Traces**：发起运行（数据集样本或自定义请求，可叠加故障），trace 列表（全部来自真实运行，无演示数据）。
- **Trace 详情**：通信拓扑（React Flow，边只来自消息 send/receive 链接）、时间线（ECharts）、span 树与输入输出/事件/错误、结果与轨迹评测（可选 LLM Judge、人工标注）、根因归因（三种方法 + 真值对照 + 反事实验证）、回放（事件步进 / 记录回放 / 真实重执行 / 从 checkpoint 恢复）。
- **Benchmarks & Gate**：发起 benchmark、样本级结果、按故障类型分层、两次运行的配对门禁对比。
- **Cost / Latency**：按 Agent 与 span 类型的延迟、错误、token、成本（null 不当 0）。
- **Data Audit**：泄漏审计结果与指标 rubric。

## 目录

```
src/agent_observability/
  runtime/  providers/  tools/  telemetry/  storage/  api/
  evaluation/  fault_injection/  attribution/  replay/  benchmark/
frontend/            React + TypeScript + @xyflow/react + ECharts
datasets/            fixtures/、dev/、calibration/、test/、stress/（samples 与 faults 分文件）
experiments/         gates.yaml（冻结阈值）、报告脚本；runs/（运行产物，不入库）
tests/               unit/、integration/、e2e/
docs/                research/、architecture/、reports/、progress.md
```

## 文档

- 调研：`docs/research/open_source_review.md`
- 架构决策：`docs/architecture/adr-001.md`；设计：`docs/architecture/design.md`
- Benchmark：`docs/reports/benchmark.md`；缺陷记录：`docs/reports/defects.md`；最终自审：`docs/reports/final_review.md`
