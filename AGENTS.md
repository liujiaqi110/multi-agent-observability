# AGENTS.md — Multi-Agent Observability & Evaluation

## 1. 项目目标

开发独立、可运行、可复现的多智能体可观测性与自动化评测平台。核心能力为跨 Agent 执行追踪、通信拓扑、轨迹评测、故障注入、根因归因、回放及回归门禁。禁止将普通聊天应用或仅展示日志的后台当作最终交付。

暂定项目目录：`E:\AI\multi-agent-observability`。项目名称及技术选型为初始建议。授权 Agent 在既定目标内自行选型、记录决策并持续交付，不需要逐阶段征求确认。

## 2. 自主开发授权与工作规则

- 用户一次性授权 P0 至 v1.0 的完整开发闭环，包括源码调研、架构设计、实现、测试、自审、故障归因、修复、复测和交付。阶段门禁由开发 Agent 自行执行，不等待用户逐阶段审核。
- 开始前检查 Git 状态、分支、依赖、磁盘空间和现有测试；保护用户已有修改。可创建独立开发分支、安装项目隔离环境内的必要依赖、执行本地迁移和本地提交，记录实际操作。
- 禁止擅自推送远端、覆盖用户文件、执行破坏性 Git 命令、购买服务、调用付费 API、泄露密钥或修改系统级配置。遇到此类操作需要授权时，优先采用安全本地替代方案并继续其他可执行工作。
- 自行规划任务依赖与优先级。每一阶段先定义可执行验收条件，再实现、测试、审查和修复。阶段通过后自动推进下一阶段；不能通过则定位原因、修复并复测，而不是交给用户判断。
- 禁止伪造测试结果、模型输出、截图、指标或实验日志。Mock 必须显式标记；无法执行的测试标记 NOT RUN，不能算作通过。
- 不追求形式化的版本数量或代码量。交付以真实可运行能力及可复现证据为准。上下文或执行预算不足时，保存 `docs/progress.md`，记录准确断点和恢复命令；不得宣称已经在后台继续工作。

## 3. 技术方案（由 P0 自主验证）

| 层 | 建议技术 |
|---|---|
| Runtime | Python 3.12、LangGraph |
| API | FastAPI、Pydantic |
| Telemetry | OpenTelemetry SDK、OTLP |
| Persistence | 初期 SQLite 或 JSONL；平台阶段 PostgreSQL |
| UI | React、TypeScript、React Flow、ECharts |
| Model | 可替换 provider：Mock、Ollama、兼容 OpenAI API 的服务 |
| Tests | pytest、确定性 fixtures |
| Deployment | Docker Compose、GitHub Actions |

优先支持 Windows/WSL、本地 RTX 4060 Laptop 8GB。依赖和模型缓存尽量放在非 C 盘；不默认下载大模型、不默认调用付费 API。密钥走环境变量，提供 `.env.example`，禁止提交真实凭证。

## 4. 开源调研 P0（第一项任务）

调研 Langfuse、Arize Phoenix、LangWatch、Scenario、AgentOps，以及此前提出的 AgentTrace（先核实仓库实际存在、维护状态、许可证和功能，不假定其可用）。

- 记录仓库 URL、commit SHA、许可证、关键源码文件路径、实际数据流、部署条件。
- 区分 SDK、后端、前端、评测引擎；检查多 Agent handoff、跨 Agent trace、拓扑、回放、评测能力是否真实实现。
- 输出 `docs/research/open_source_review.md` 与 `docs/architecture/adr-001.md`，比较自研与复用的边界及许可证约束。
- 可自主选择许可证兼容的依赖并注明来源；不得未经许可复制第三方源码。
- P0 自审通过后锁定 ADR，自动启动 v0.1；不能核实的参考项目标记未核实，不阻塞可独立实现的模块。

## 5. 版本路线与验收门槛

| 版本 | 范围 | 验收标准 |
|---|---|---|
| v0.1 | 多 Agent Runtime | 5 个角色；顺序/并行/条件/有界重试；至少 20 个开发样本；Mock 与真实模型模式分离 |
| v0.2 | Trace SDK | Trace/Span/Event 规范；跨 Agent context propagation；并发隔离；异常及取消可追踪；OTLP 导出验证 |
| v0.3 | 观测平台 | API 查询真实持久化数据；拓扑与时间线；成本/延迟统计；错误详情；不依赖固定演示数据 |
| v0.4 | 评测引擎 | 结果与轨迹分别评分；规则与 Judge 可插拔；保存证据和评分版本；人工校准入口 |
| v0.5 | 故障注入 | 超时、工具异常、无效参数、错误事实、重复调用、跨 Agent 传播；固定 seed；故障标签与评测输入隔离 |
| v0.6 | 故障归因 | 基于因果依赖的根因候选排名；与 earliest-error 等基线对比；Top-k、MRR 与分层错误分析 |
| v0.7 | 回放 | 区分只读事件回放、记录输出回放与真实重执行；记录 checkpoint；避免重复外部副作用 |
| v0.8 | Benchmark | 场景分层、独立测试集、数据版本、人工标注、无泄漏审计 |
| v0.9 | 回归门禁 | 基于固定样本和配置的版本对比；统计分析；CI 失败门槛；禁止以单次波动宣称提升 |
| v1.0 | 完整交付 | Docker 部署、端到端测试、实验报告、复现说明、真实运行记录 |

可根据依赖关系自主调整开发顺序，记录原因；不得将计划当作完成结果。

## 6. v0.1 业务场景

默认使用旅游规划作为可控实验场景：Supervisor、Researcher、Budget、Planner、Reviewer。每个角色有明确输入输出契约；Supervisor 控制流程及最大迭代次数；预算计算和约束检查优先使用确定性工具；检索数据初期使用固定 fixture，避免外部数据变化破坏复现。

样本覆盖正常任务、预算冲突、缺失约束、工具超时、无结果、重试与终止。至少 20 条仅为开发集，不得宣称具有统计代表性。真实模型测试使用明确 provider 和模型版本，独立记录结果。未配置模型时只运行 Mock 测试并披露。

## 7. 数据与追踪契约

- Trace：`trace_id`, `task_id`, `session_id`, `run_id`, `scenario_id`, `status`, `started_at`, `ended_at`, `config_version`。
- Span：`span_id`, `trace_id`, `parent_span_id`, `agent_id`, `operation`, `span_kind`, `started_at`, `ended_at`, `status`, `error_type`, `model`, `input_tokens`, `output_tokens`, `cost`。
- Event：`event_id`, `span_id`, `event_type`, `timestamp`, `sequence`, `attributes`。
- Agent 通信：`message_id`, `sender_agent_id`, `receiver_agent_id`, `send_span_id`, `receive_span_id`, `correlation_id`；并行或异步依赖使用 span links / 显式关联，不能把时间先后当作因果关系。
- 事件支持 agent.start/end、handoff、tool.call/result、retry、error、checkpoint。缺失 token/cost 记为 null，不伪造为 0。
- 统一 UTC 时间；区分 wall-clock 与 monotonic duration；校验 ID 唯一性、父子关系、孤儿事件、并发隔离、重复导出及异常关闭。
- 不采集隐藏思维链；只采集可观察的输入输出、显式计划、工具调用、状态和事件。敏感字段默认脱敏，限制原始 payload 的访问和留存。

## 8. 评测与算法规范

### 8.1 结果和轨迹

结果维度：任务成功、约束满足、事实正确、完整性。轨迹维度：工具选择、参数正确性、handoff 合规性、重复调用、重试策略、终止性、效率。分别报告，不能用最终答案正确替代过程正确。定义每项分母、适用范围、缺失值规则及评分 Rubric；支持多种合法轨迹，不强制唯一执行顺序。

### 8.2 Judge 校准

规则优先，Judge 用于难以程序化的语义指标。保存 judge 模型、prompt、rubric、temperature、原始输出和解析状态；解析失败不可记为通过。区分自动评分和人工审定；检查位置、冗长及自评偏差。人工独立标注子集，报告一致性（适用时 Cohen's kappa / weighted kappa）与逐类错误。开发集调规则，独立测试集验证。

### 8.3 根因归因

把通信及数据依赖建模为图，区分原始故障、传播症状和最终失败。建立 earliest-error、last-error、规则/图排序等基线，使用故障注入真值独立评测 Top-1、Top-3、MRR；覆盖无故障与多根因场景，允许输出 unknown。若引入反事实重执行，控制模型随机性和工具返回，不能仅凭相关性宣称因果成立。

### 8.4 实验可信度

- 开发、校准、正式测试集独立；正式集不参与阈值、prompt 或模型选择。
- 记录 dataset hash、git SHA、模型版本、seed、运行配置、环境、样本级结果和失败原因。
- 对同一批样本做 paired comparison，使用适用的 bootstrap 置信区间或配对检验；重复 seed，报告样本规模和不确定性。
- 初步自动评分标记 `evaluation_status=provisional`、`human_approved=false`；证据不足不得声称显著提升、生产就绪或全面优于基线。
- 回归门禁同时检查目标能力、非目标能力、延迟与成本，阈值在正式测试前冻结。

## 9. 建议目录（逐阶段创建）

```text
AGENTS.md
README.md
pyproject.toml
.env.example
.gitignore
src/agent_observability/
  runtime/
  providers/
  tools/
  telemetry/
  storage/
  api/
  evaluation/
  fault_injection/
  attribution/
  replay/
frontend/
datasets/
  dev/
  calibration/
  test/
tests/
  unit/
  integration/
  e2e/
experiments/
docs/
  research/
  architecture/
  reports/
.github/workflows/
```

未开始的模块不必创建空目录。正式集与敏感运行记录根据数据治理要求隔离；不要将密钥、完整模型权重、未脱敏 trace 或大型运行产物提交 Git。

## 10. 测试与开发门禁

每阶段先写验收用例，再实现。至少包含正常流程、异常路径、边界条件、数据契约、确定性复现。CI 默认离线且不依赖付费服务；真实模型测试独立标记。新增功能必须有相应测试；修复 bug 必须有回归测试。运行 `python -m pytest -q`（以项目实际环境为准），并执行当前阶段指定的集成测试与 lint。不得通过删除断言、放宽阈值、吞掉异常等手段获得绿色测试。

## 11. 交付报告模板

```text
阶段 / 分支 / commit:
目标与完成范围:
变更文件:
实际运行命令:
测试结果（passed / failed / skipped / not run）:
真实模型与 Mock 结果（分开）:
实验数据、配置与报告路径:
未解决问题 / 风险:
是否满足验收标准及依据:
下一阶段与自动推进条件:
```

## 12. 自审、归因与修复闭环（强制）

每个阶段执行以下循环，不将自审意见留给用户处理：

1. **实现**：按验收用例完成真实功能。
2. **验证**：运行单元、集成和适用的端到端测试，保留退出码与日志。
3. **独立视角审查**：以审查者身份检查 diff、契约、异常处理、并发、数据泄漏、安全性、依赖与许可证。若环境支持独立 reviewer 子 Agent，则使用；否则明确是同一 Agent 的自审，不冒充独立审核。
4. **故障归因**：先复现，再用日志、最小复现、调用链和对照实验区分根因与症状。分类为代码、数据、模型、环境、依赖、配置、测试或设计问题；记录证据、影响范围、置信度和备选解释。
5. **修复**：优先修复根因，补充回归用例；不得靠删除断言、隐藏异常、降低既定门槛使测试变绿。
6. **复测**：重跑失败用例及相关回归集；必要时运行完整测试。更新问题状态和证据后才允许推进。

将审查及归因记录保存至 `docs/reports/`，包括问题编号、严重级别、复现命令、根因证据、修复文件、复测结果与残余风险。阻塞性问题不得标记通过。对于反复失败的问题，采用最小复现和替代实现；若仍受外部资源限制，记录阻塞并继续独立任务。禁止无限重试。

注意区分开发过程中的缺陷归因和平台自身的 Agent 根因归因算法。两者均须有证据，但不能用开发自审替代平台算法的独立 benchmark。平台归因器不能读取故障注入真值；真值仅供独立评测使用。比较 earliest-error、last-error 与图依赖归因，报告 Top-1、Top-3、MRR、无故障误报及 unknown 覆盖率；反事实验证必须注明是否真实重执行。

## 13. 最终成品验收与交付

- 完整源码、可安装依赖、数据库初始化、环境变量示例、Docker Compose 与实际运行入口。
- 可实际操作的 UI：任务列表、真实 Trace、通信拓扑、时间线、异常详情、结果/轨迹评测、故障归因、回放与版本对比；禁止用硬编码演示数据冒充运行数据。
- 从任务发起到多 Agent 执行、追踪入库、评测、故障归因、界面展示的端到端闭环；验证正常场景和故障场景。
- 可复现 benchmark、数据隔离审计、基线对比、样本级结果、统计不确定性与回归门禁。真实模型未配置或人工校准未完成时必须标明限制，不得宣布生产就绪。
- 最终执行干净环境安装、启动、API 与 UI 冒烟测试、完整测试、密钥扫描及交付文件检查。Docker/真实模型等未实际验证项单列，不得算作通过。
- 提供 `README.md`、`docs/architecture/`、`docs/reports/final_review.md`、`docs/reports/benchmark.md`、`docs/progress.md` 与实际运行证据。最终报告列出已实现功能、未通过项、测试数量、缺陷修复记录、已知限制、启动命令、访问地址（以实际配置为准）、本地提交 SHA。
- 仅在所有核心验收通过时标记 v1.0 完成。若客观条件阻塞，交付当前可运行版本并明确缺口，不得将部分实现包装为完整成品。

## 14. 当前执行指令

立即从 P0 开始，自主推进到 v1.0。无需等待用户审核架构或每次版本提交。自行查证、自行实现、自行审核、自行归因、自行修复、自行复测；通过门禁后自动进入下一阶段。最终交付可运行产品、源码和真实验证报告，而不是仅交付规划、设计图或演示页面。仅在涉及授权边界或无法安全替代的外部阻塞时请求用户介入。
