# 系统设计（v1.0）

## 1. 数据流

```
 UI (React) ──HTTP──► FastAPI ──► run_task ──► TravelWorkflow (5 roles, asyncio)
                         │              │          ├─ ToolExecutor  (timeouts, retries, interceptor, recording)
                         │              │          ├─ LLMClient     (mock | deepseek | ollama | openai_compatible)
                         │              │          └─ Messenger     (envelopes + W3C traceparent + span links)
                         │              ▼
                         │      OpenTelemetry SDK spans ──► StoreSpanProcessor ──► DB (SQLite / PostgreSQL)
                         │                               └► OTLPSpanExporter (optional) ──► /v1/traces
                         ├─► evaluation (rules + judge)   ─► evaluations
                         ├─► attribution (graph, baselines) ─► attributions        (reads ONLY trace data)
                         ├─► replay (event / recorded / reexecute / counterfactual)
                         └─► benchmark (runner, scoring, stats, gate, audit) ──► benchmark_runs + experiments/runs/*.json
 FaultInjector ──► GroundTruthStore (separate DB)  ◄── benchmark scorer only
```

## 2. 运行时（v0.1）

| 角色 | 输入契约 | 输出契约 | 主要动作 |
|---|---|---|---|
| Supervisor | `TaskInput` | `FinalResult` | LLM 解析约束；缺失字段→澄清；控制最大迭代次数；审核拒绝→带排除项重来；批准→`place_hold` 副作用 |
| Researcher | `ResearchRequest` | `ResearchBundle` → `BudgetRequest` | 三个检索工具**并行**（`asyncio.gather`），各自有界重试（3 次） |
| Budget | `BudgetRequest` | `BudgetEstimate` → `PlanRequest` | 确定性选择 + `calc_budget`；超预算→**条件分支**降级（去掉付费景点）→仍超→冲突 |
| Planner | `PlanRequest` | `Itinerary` → `ReviewRequest` | 分配景点到每天；LLM 写摘要 |
| Reviewer | `ReviewRequest` | `Review` → Supervisor | `check_constraints` + 两次 `verify_fact` 并行；不一致产生 `fact.mismatch` 事件；LLM 写说明（决策本身是确定性的） |

结果类型：`plan` / `clarification` / `no_feasible_plan` / `budget_conflict` / `failed`。

## 3. 追踪契约（v0.2）

- Trace / Span / Event / Message 字段与 AGENTS.md §7 一致（见 `storage/schema.py`）。
- 跨 Agent 传播：发送方在 `message.send` span 内注入 W3C `traceparent`；接收方 `message.receive` span 用 **span link** 指向发送 span，`messages` 表记录 `send_span_id/receive_span_id/correlation_id`。拓扑只由这些记录构成，**不使用时间先后推断**。
- 数据依赖：span 属性 `depends_on`（显式列出消费了哪些 span 的输出）。
- 时间：所有时间为 UTC；`duration_ms` 用 `perf_counter_ns`（单调时钟）测量，与 wall-clock 时间戳分别存储。
- token / cost：provider 未报告则为 NULL（mock 永远为 NULL；DeepSeek 报告真实 token，未配置价格则 cost 为 NULL）。
- 完整性校验 `validate_trace`：ID 唯一、恰一个根、孤儿 span/事件、未结束 span、事件序号连续、消息收发 span 存在且有链接。
- 重复导出：同一 span_id 第二次写入被拒并计数；异常关闭：未关闭 span 在 trace 结束时强制关闭并标记 `Unclosed`。
- 脱敏：键名匹配 api_key/password/token/email/phone… 的值与文本中的邮箱替换为 `[REDACTED]`；payload 超过 20k 字符截断。不采集隐藏思维链，只记录可观察输入输出。

## 4. 评测（v0.4）

结果维度与轨迹维度**分开计算与报告**；每项指标的适用范围、分母、缺失值规则见 `evaluation/engine.py::METRIC_RUBRICS`（UI「Data Audit」页面也展示）。要点：

- 不适用 → `not_applicable`，不计入分母；Judge 解析失败 → `inconclusive`，绝不记为通过。
- 轨迹评测不强制唯一顺序（集合式检查），因此允许多种合法轨迹。
- 每条评分保存 evaluator 名称与版本、证据；Judge 额外保存模型、prompt、rubric、temperature、seed、原始输出、解析状态、是否自评（judge 模型 == 生成模型）。
- 所有自动评分 `evaluation_status=provisional`、`human_approved=false`；人工标注入口：UI 评测页 / `POST /api/traces/{id}/annotations`；一致性：`GET /api/calibration/{metric}`（Cohen's kappa、混淆矩阵）。

## 5. 故障注入（v0.5）

`FaultInjector` 拦截工具调用与消息发送；按 `(agent, target, occurrence)` 匹配，`persistent` 控制是否影响后续调用；随机性来自 `sha256(seed, fault_id, call_key)`，固定 seed 可复现。
类型：timeout（延迟超过工具超时）、tool_error（上游 503）、invalid_args（改写参数）、wrong_fact（篡改检索结果中的价格）、duplicate_call（重复调用）、corrupt_message（篡改 Agent 间消息载荷 → 跨 Agent 传播）。
**隔离**：注入器不在 span/事件上留下任何标记；真值只写入独立数据库；trace 的场景名使用不透明标签；归因代码禁止引用真值（AST 审计 + 测试）。

## 6. 根因归因（v0.6）

图方法 `graph-v1`（只读 trace 数据）：

1. 建图（因→果）：子 span → 父 span；`depends_on` 的源 → 消费者；消息 send → receive（span link）。
2. 局部异常信号：工具/LLM/消息 span 的错误；成功的重复工具调用（同父 span、同工具、同参数哈希）；**数据血缘比对**——对每个 `fact.mismatch`（Reviewer 用独立核验得到的真实值），找出输出中携带该错误值的所有 span，只保留在依赖图中没有“携带者祖先”的最上游 span（错误值的起源）；接收方契约校验失败指向发送方。
3. 传播抑制：若某异常 span 在依赖图中存在异常祖先，则视为传播症状（分数 ×0.2）。
4. 排序：基础分（起源 1.0 > 叶子错误 0.9 > 上游契约违例 0.8 > 重复 0.6 > Agent 级错误 0.4）× 传播系数 + 0.1×下游覆盖率；同分按时间。
5. 判定：无异常 → `no_fault`；有症状但无可信起源 → `unknown`。

基线：earliest-error / last-error（按异常**发生时间**排序）。
反事实（`graph_cf`）：对图方法 Top-3 候选逐一“干预”——强制实时重执行该调用，输入未变的调用从记录中回放、输入改变的调用实时重执行；若症状消失/减少则前移。**这是真实重执行**（工具 + 模型），副作用工具在分析回放中一律 dry-run。

## 7. 回放（v0.7）

| 模式 | 执行什么 | 外部调用 | 副作用 |
|---|---|---|---|
| event | 什么都不执行，按时间/序号重放 span 与事件 | 无 | 无 |
| recorded（严格） | 重跑 Agent 逻辑，所有工具/模型/消息输出取自记录；缺失记录 → `ReplayDivergence` | 无（模型 provider 被替换为一旦调用即报错的对象） | 无 |
| reexecute | 真实重执行（可从 `parse`/`research` checkpoint 恢复），不注入故障 | 有 | 通过幂等键 `task_id:hotel_id` 防止重复 |
| counterfactual | 干预一个调用，其余按输入一致性决定回放或重执行 | 仅被干预/输入改变的调用 | dry-run |

Checkpoint：每个阶段结束写入 `checkpoints` 表（状态快照）并产生 `checkpoint` 事件。

## 8. Benchmark 与门禁（v0.8–v0.9）

- 数据：`dev`(24) / `calibration`(16) / `test`(40) 三个拆分，城市与请求模板互斥；`stress`(25) 在方法与门禁冻结**之后**生成，复用 test 的城市/模板但只使用 dev 中从未出现的故障注入点。
- 每个拆分有 `manifest.json`（样本数、sha256、生成器版本、种子）；数据版本 `split@samples_hash+faults_hash`。
- 泄漏审计：精确/近似重复（4-gram Jaccard）、模板与目的地重叠、样本文件中无故障字段、归因代码无真值引用。
- 门禁：`experiments/gates.yaml`（sha256 写入每次运行配置）；按 (sample, seed) 配对；paired bootstrap 95% CI + McNemar 精确检验；目标能力（归因 Top-1/MRR）、非目标能力（任务成功、约束、事实、handoff、终止）、延迟 p95、成本均检查；只有 CI 下界 > 0 才宣称提升；数据版本或 seed 不一致直接判失败。
