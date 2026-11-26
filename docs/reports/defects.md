# 开发缺陷与归因记录（自审）

> 说明：以下审查与归因由**同一个开发 Agent 自审**完成，未使用独立 reviewer 子 Agent，不冒充独立审核。
> 这里记录的是**开发过程中的缺陷归因**，与平台自身的 Agent 根因归因算法（`attribution/`，其独立 benchmark 见 `benchmark.md`）是两回事。

| ID | 严重级别 | 分类 | 发现方式 | 现象 | 根因（证据） | 修复 | 回归测试 / 复测 | 状态 |
|---|---|---|---|---|---|---|---|---|
| D-001 | 中 | 设计 | dev 集评测：`handoff_compliance` 在预算冲突/无结果/持久故障样本上失败 | 消息被发送但无人接收 | Researcher/Budget 无条件向下游 handoff；Supervisor 终止后消息悬空（trace 中 `receive_span_id` 为空可直接看到） | 无结果/冲突时改为回报 Supervisor（`research_result` / `budget_result`），允许边加入白名单 | dev 全量重跑 handoff_compliance=1.0；`test_fault_free_dev_samples_reach_expected_outcome` | 已修复 |
| D-002 | 中 | 代码（基线实现） | 对照实验：earliest-error 在持久超时样本上 rank=3 | 基线被不公平压低 | 按 span **开始时间**排序，根 span 最早开始、也带错误状态 → 被排第一；应按**异常发生时间**排序 | `_anomaly_times` 按错误/异常事件时间排序 | 修复后 earliest-error dev Top-1 0.43→0.57（对基线更公平） | 已修复 |
| D-003 | 高 | 环境 | 补丁脚本后文件出现 CRLF；数据集哈希依赖平台 | Windows 与 Linux 的 `dataset_version` 不同 | Python 在 Windows 文本模式写入 `\r\n`；哈希直接取字节 | 写文件固定 `newline="\n"`；哈希前统一换行；`.gitattributes` `eol=lf` | Docker（Linux）内 dataset_version 与 Windows 完全一致：`dev@e7789d24a1e6+c587165757ff` | 已修复 |
| D-004 | 高 | 数据泄漏 | 编写隔离测试时代码审查 | trace 的 `scenario_id` 写入了样本场景名（如 `wrong_fact`、`multi_fault`），等于把故障类型写进评测输入 | benchmark runner / API 用 `s["scenario_id"]` 作为 trace 场景 | trace 只写不透明标签 `dataset:<split>`；场景只留在 benchmark 侧记录 | `test_injected_faults_leave_no_markers_in_traces`（全文检索 fault/inject/ground_truth） | 已修复 |
| D-005 | 中 | 代码 | `test_benchmark_job_and_gate` 失败（PydanticSerializationError: `_asyncio.Task`） | `/api/benchmarks` 500 | 任务字典中的内部 `asyncio.Task` 句柄被直接序列化 | 返回前过滤 `_` 前缀字段 | 该测试复测通过 | 已修复 |
| D-006 | 低 | 测试 | `test_runs_are_deterministic` 失败 | 两次运行输出不同 | 非缺陷：同一 task 第二次运行，副作用按幂等键去重（`deduplicated` 与时间戳不同）。测试比较方式错误 | 比较去除副作用元数据的指纹，并**额外断言**第二次确实去重 | 复测通过（未放宽断言，反而增加断言） | 已修复（测试） |
| D-007 | 高 | 代码 | 回归门禁对照实验：劣化配置下 `termination` 意外失败；定位到 6 条 invalid_args 样本 | 工作流走“崩溃”路径，无 `termination` 事件 | `calc_budget` 重试耗尽后的异常未转换为 `WorkflowFailure`，冒泡至 runner 的崩溃分支（trace.error=`ToolArgumentError: nights must be an int >= 1`） | Budget 工具失败 → `budget_tool_failure`；Supervisor 兜底捕获任意 Agent 异常并显式终止 | `test_budget_tool_failure_terminates_explicitly[1,3]`；最终门禁 retry1 配置下 termination 由 FAIL→PASS | 已修复 |
| D-007b | 低 | 代码（连带） | D-007 修复后 `test_strict_recorded_replay_reports_divergence` 失败 | 回放报告不再给出 divergence | ReplayDivergence 现在走显式失败（reason 字段）而非崩溃（error 字段） | 回放结果同时读取 reason 中的 ReplayDivergence | 复测通过（断言未改） | 已修复 |
| D-008 | 高 | 设计 | 在 UI 中实际操作反事实验证后，看到再执行结果显示 hold 已去重 | 反事实分析创建了真实的预订占位副作用 | 反事实模式下 `place_hold` 输入不同 → 被判定为实时执行 → 写入副作用台账 | 任何回放分析（recording 不为空）中副作用工具一律 dry-run | `test_counterfactual_never_creates_side_effects` | 已修复 |
| D-009 | 中 | 依赖/配置 | `docker compose build` 失败：`ERR_PNPM_IGNORED_BUILDS` | 镜像无法构建 | corepack 未固定版本，容器拉取 pnpm 12；新版把被忽略的构建脚本视为错误，且不再读取 package.json 中的 `pnpm` 字段 | `packageManager: pnpm@11.27.1`；`pnpm-workspace.yaml` 中 `allowBuilds: {esbuild: true}` | 重新构建成功；容器内 73 项测试通过 | 已修复 |
| D-010 | 低 | 环境 | 报告脚本在 Windows 控制台 `UnicodeEncodeError (gbk)` | 无法打印 | 控制台 GBK 编码不支持 `−` | 改用 ASCII `-` | 复测通过 | 已修复 |

## 自审中确认但**未修复**的问题（残余风险）

| ID | 说明 | 影响 | 原因 |
|---|---|---|---|
| R-001 | 归因器对**不产生可观测症状**的故障无能为力：stress 集中景点价格错误（Reviewer 不核验景点）三种方法 0/12 | 静默数据错误会被判为 `no_fault` | 归因器只读 trace；结果评测 `factual_correctness` 能发现，但未接入归因输入。这是在方法冻结后才发现，未为“刷分”而修改 |
| R-002 | Mock 下多个 seed 几乎产生相同轨迹，按记录计的 CI 偏乐观 | 统计不确定性被低估 | 报告同时给出“每样本一条记录”的配对检验 |
| R-003 | 数据集为合成模板生成，故障机制在 dev 与 test 间相同（test 仅在城市/模板上独立） | test 上 graph=1.0 不能外推 | 已用方法冻结后生成的 stress 集补充 OOD 证据 |
| R-004 | 人工标注为 0 条，Judge 与人工一致性 NOT RUN | Judge 结果只能作为 provisional | 开发 Agent 不能伪造人工标注 |
