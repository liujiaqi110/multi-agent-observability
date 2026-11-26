# 最终自审报告（v1.0）

> 自审声明：本报告由开发 Agent **自审**完成，未使用独立 reviewer 子 Agent。所有数字来自实际运行（命令与产物路径已列出）；未运行的项目标记为 NOT RUN。

## 交付报告（AGENTS.md §11 模板）

**阶段 / 分支 / commit：** v1.0 / `main`（本地仓库，未推送远端）/ 最终 commit 见文末「提交记录」。实验代码版本 `c0bab5b`。

**目标与完成范围：** P0 调研 + ADR；v0.1–v0.9 全部实现；React UI；Docker Compose（PostgreSQL）；自动化测试；Benchmark；故障归因实验；本报告。

**变更文件：** 全部为新建（仓库从空目录开始，仅保留用户原有的 `AGENTS.md` 未改动）。主要位置：`src/agent_observability/**`、`frontend/src/**`、`tests/**`、`datasets/**`、`experiments/`、`docs/**`、`Dockerfile`、`docker-compose.yml`、`.github/workflows/ci.yml`。

**实际运行命令（均已执行）：**

```powershell
.venv\Scripts\python -m pytest -q                                   # 73 passed, 1 deselected (real_model)
.venv\Scripts\python -m pytest -q -m real_model tests/e2e/test_real_model.py   # 1 passed (DeepSeek)
.venv\Scripts\python -m ruff check src tests                        # All checks passed
cd frontend; node_modules\.bin\tsc -b; node_modules\.bin\vite build # 0 type errors; build ok
.venv\Scripts\python -m agent_observability audit                   # passed: true
.venv\Scripts\python -m agent_observability benchmark --split {dev,test,stress} --seeds 1,2,3 --provider mock --cf
.venv\Scripts\python -m agent_observability benchmark --split test --seeds 1,2 --provider deepseek --judge --judge-provider deepseek
.venv\Scripts\python -m agent_observability gate --baseline <test-mock> --candidate <rerun|retry1>
docker compose up -d --build                                        # app + postgres healthy
$env:MAO_E2E_BASE_URL="http://127.0.0.1:8000"; pytest tests/e2e/test_end_to_end.py   # 4 passed against the Docker deployment
docker compose exec app python -m pytest -q                         # 73 passed inside the Linux container
git clone <repo> <tmp>; new venv; pip install -e ".[dev]"; pytest   # clean install: 72 passed, 1 skipped (UI not built in clean clone)
```

**测试结果：**

| 套件 | 环境 | passed | failed | skipped | not run |
|---|---|---|---|---|---|
| 默认（unit + integration + e2e，mock） | Windows 本机 | 73 | 0 | 0 | 1 deselected（real_model） |
| 默认 | Docker Linux 容器 | 73 | 0 | 0 | 1 deselected |
| 默认 | 全新克隆 + 全新 venv | 72 | 0 | 1（前端未构建时跳过 UI 托管测试） | 1 deselected |
| e2e 对 Docker 部署实例（PostgreSQL） | 本机 → 容器 | 4 | 0 | 0 | — |
| 真实模型（DeepSeek） | 本机 | 1 | 0 | 0 | — |
| 真实模型（Ollama / 其他 OpenAI 兼容服务） | — | — | — | — | **NOT RUN**（代码已实现，未测试） |
| 前端端到端自动化（浏览器自动化测试） | — | — | — | — | **NOT RUN**；已在内置浏览器中手动操作验证（见下） |

UI 手动验证（内置浏览器，真实数据）：发起 dev-022 运行 → 拓扑 / 时间线 / 归因（命中真值）/ 反事实（resolves）/ 记录回放 / 重执行 / Benchmark 详情，控制台 0 错误。该过程发现并修复了 D-008。

**真实模型与 Mock 结果（分开）：** 见 `docs/reports/benchmark.md`。摘要：

| 运行 | 记录数 | task_success [95% CI] | graph Top-1 | earliest-error Top-1 | last-error Top-1 | 干净样本误报 |
|---|---|---|---|---|---|---|
| Mock dev（设计集） | 72 | 0.917 [0.847, 0.972] | 1.000 | 0.571 | 0.357 | 0% |
| Mock test | 120 | 0.900 [0.842, 0.950] | 1.000 | 0.583 | 0.375 | 0% |
| Mock stress（冻结后、新注入点） | 75 | 0.920 [0.853, 0.973] | 0.810 | 0.667 | 0.429 | 0% |
| DeepSeek test（2 seeds） | 80 | 0.900 [0.825, 0.963] | 1.000 | 0.583 | 0.375 | 0% |

**实验数据、配置与报告路径：** `datasets/*/manifest.json`、`experiments/gates.yaml`、`experiments/runs/*.json`（本地产物，不入库）、数据库 `data/mao.db` 表 `benchmark_runs`、`docs/reports/benchmark.md`、`docs/reports/defects.md`。

**是否满足验收标准及依据：** 逐版本见下节。总体：**核心功能均已实现并有真实运行证据；以下限制使其不能被称为生产就绪**：人工校准 0 条；数据合成且规模小；归因器对无症状故障无效；分布外集上相对最强基线的优势在独立样本层面不显著。

## 逐版本验收

| 版本 | 验收标准（AGENTS.md §5） | 结论 | 证据 |
|---|---|---|---|
| v0.1 | 5 角色；顺序/并行/条件/有界重试；≥20 开发样本；Mock 与真实模型分离 | 通过 | `test_five_roles_and_parallel_research`（三个检索时间重叠）、`test_bounded_retry_and_termination`、`test_max_iterations_bound`；dev 24 条；provider 字段 + `mock` 标记 |
| v0.2 | 规范；跨 Agent 传播；并发隔离；异常/取消可追踪；OTLP 导出验证 | 通过 | `test_telemetry.py`（8 项）、`test_otlp_export_round_trip`（真实 OTLPSpanExporter → 运行中的 HTTP 服务 → 字段逐一比对） |
| v0.3 | API 查询真实持久化数据；拓扑与时间线；成本/延迟；错误详情；无固定演示数据 | 通过 | `test_empty_platform_has_no_demo_data`；UI 各页面；`/api/stats` |
| v0.4 | 结果与轨迹分开；规则与 Judge 可插拔；保存证据与版本；人工校准入口 | 通过（校准**未执行**） | `evaluation/`；`test_evaluation_separates_outcome_and_trajectory`；annotations + `/api/calibration`；人工标注 0 条 → NOT RUN |
| v0.5 | 6 类故障；固定 seed；标签隔离 | 通过 | `fault_injection/`；`test_injected_faults_leave_no_markers_in_traces`；泄漏审计；D-004 |
| v0.6 | 因果依赖排序；对比基线；Top-k、MRR、分层分析 | 通过 | `benchmark.md` §2；按故障类型分层；无故障与多根因样本；unknown 输出已实现（本基准中未触发） |
| v0.7 | 三种回放区分；checkpoint；避免重复副作用 | 通过 | `test_replay_modes`、`test_resume_from_checkpoint`、`test_reexecution_does_not_duplicate_side_effects`、`test_counterfactual_never_creates_side_effects`、`test_strict_recorded_replay_reports_divergence` |
| v0.8 | 场景分层、独立测试集、数据版本、人工标注、无泄漏审计 | **部分通过** | 分层/独立集/版本/审计均完成；**人工标注未完成**（故障真值为程序化构造，不是人工标注） |
| v0.9 | 固定样本与配置的版本对比；统计分析；CI 失败门槛；禁止单次波动宣称提升 | 通过（GitHub Actions **未实际运行**） | `benchmark/gate.py`、门禁演示（PASS / FAIL 各一，exit code 0/1）；`.github/workflows/ci.yml` 已编写但未推送远端 → NOT RUN |
| v1.0 | Docker、端到端测试、实验报告、复现说明、真实运行记录 | 通过 | 见上表 |

## 已实现功能清单

- 运行时：5 角色旅游规划多 Agent 工作流、显式输入输出契约、并行检索、条件分支、有界重试、迭代上限、checkpoint、幂等副作用。
- Trace SDK：基于 OpenTelemetry；W3C 上下文传播 + span link；事件序号；单调时钟时长；脱敏；重复导出检测；未关闭 span 强制关闭；OTLP 导出 + OTLP/HTTP 接收端。
- 存储：SQLAlchemy Core（SQLite / PostgreSQL），真值独立数据库。
- 评测：4 个结果指标 + 7 个轨迹指标、rubric、LLM Judge（解析失败=inconclusive、自评标记）、人工标注、kappa、冗长偏差探针。
- 故障注入：6 类、seeded、persistent/occurrence 控制、真值隔离。
- 归因：图方法（依赖图 + 数据血缘起源 + 传播抑制）、两个基线、反事实重排、unknown/no_fault 判定。
- 回放：事件回放、严格记录回放、真实重执行（含 checkpoint 恢复）、反事实回放。
- Benchmark：四个拆分、manifest/版本、泄漏审计、样本级结果、bootstrap CI、McNemar、回归门禁、CLI 与 UI。
- UI：运行发起、trace 列表、拓扑、时间线、span 详情、评测/标注、归因/真值/反事实、回放、benchmark/门禁、成本延迟、审计。
- 部署：Dockerfile（多阶段）、docker-compose（PostgreSQL + 健康检查）、GitHub Actions 工作流。

## 缺陷修复记录

10 个开发缺陷（D-001 … D-010），详见 `docs/reports/defects.md`。其中通过**评测或实验本身**发现的：D-001（handoff 评测）、D-002（基线对照）、D-007（回归门禁对照）；通过 UI 实际操作发现的：D-008；通过 Docker 构建发现的：D-009。每个均有回归测试或复测记录。

## 未通过 / 未运行项

| 项 | 状态 | 说明 |
|---|---|---|
| 人工标注与 Judge–人工一致性（Cohen's kappa） | NOT RUN | 0 条人工标注；开发 Agent 不伪造人工标签 |
| GitHub Actions CI | NOT RUN | 已编写；按授权边界未推送远端 |
| Ollama / 其他 OpenAI 兼容 provider 的测试 | NOT RUN | 代码已实现（Ollama 在开发初期有可用实例，但未纳入测试） |
| 浏览器自动化 UI 测试 | NOT RUN | 改为手动操作验证 |
| 向 Langfuse / Phoenix 实例的 OTLP 导出 | NOT RUN | 只验证了到本平台接收端的往返 |
| 模型层语义错误的注入与归因 | 未实现 | 故障均在工具/消息层 |

## 已知限制

1. 合成、小规模、单场景（旅游规划）数据；test 与 dev 共享故障机制；结论不能外推到其他多 Agent 系统。
2. 图归因依赖可观测症状：Reviewer 的核验与契约校验是主要信号来源；无症状故障（stress 景点价格错误）0/12。
3. stress 集上 graph 相对 earliest-error：按记录 +0.143 [0.063, 0.238]，但按每样本一条记录 +0.143 [0.000, 0.286]、McNemar p=0.25——**不显著**。在 dev/test 上的大幅领先主要来自 wrong_fact / corrupt_message / duplicate 这三类基线结构上无法处理的故障。
4. 反事实重排在本基准中没有带来可测增益。
5. Mock provider 是规则桩；DeepSeek 运行的模型名由服务端返回为 `deepseek-flash`，请求别名为 `deepseek-chat`；成本未配置价格，记为 null。
6. API 无认证；默认只监听 127.0.0.1（Docker 映射 8000 端口，仅适合本地使用）。原始 payload 已脱敏但仍会在本地数据库中留存，未实现留存期限清理。
7. 单进程内存中的 benchmark 任务队列，服务重启会丢失运行中的任务（已完成结果已持久化）。

## 启动方式与访问地址

```powershell
cd E:\AI\multi-agent-observability
.venv\Scripts\python -m agent_observability serve    # 本地 SQLite（含本次全部实验数据）→ http://127.0.0.1:8000
docker compose up -d --build                         # PostgreSQL 部署 → http://127.0.0.1:8000（两者不要同时占用 8000 端口）
```

## 提交记录

本地 git 仓库（未推送）。`git log --oneline` 的完整列表见仓库；最终 commit SHA 在交付时由 `git rev-parse HEAD` 给出（见对话中的交付说明）。
