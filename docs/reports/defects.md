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

---

# v1.1 开发缺陷（开发 Agent 自审；独立审核发现见 `review_resolution_v1.1.md`）

| ID | 级别 | 分类 | 发现方式 | 现象 | 根因（证据） | 修复 | 回归 / 复测 | 冻结前/后 |
|---|---|---|---|---|---|---|---|---|
| D-011 | 高 | 代码 | dev2 探索：travel 干净样本被语义图判为 fault（clean FP 13%） | `hop_alteration` 误报 | 跨跳一致性把非记录字段按路径锚定，payload 外包一层后路径变化（`estimate.nights` vs `.nights`） | 非记录字段按键名锚定 | dev2 clean FP 13.3% → 0% | 前 |
| D-012 | 中 | 代码 | dev2：RAG 中 `ungrounded:21.0` | 误报“未落地数值” | 数字提取把 `doc-co-021-f` 里的 021 当数量 | 排除嵌在标识符中的数字 | 同上 | 前 |
| D-013 | 中 | 代码（mock 模型） | dev2：干净 code 任务失败 | 规格缺少 bulk 折扣 | mock 解析不认识“for orders of N units” | 修正正则 | dev2 解析 30/30 与期望一致 | 前 |
| D-014 | 高 | 代码 | 调试 D-013 时发现正确代码也被判失败 | `expected 12.9202 got 12.9202` 仍 FAIL | 期望值四舍五入到 4 位，比较容差 1e-6 | 容差改为 0.005（半分钱）；评测 `artifact_ok` 同样修正 | dev2 code 干净任务全部通过 | 前 |
| D-015 | 中 | 设计 | `test_semantic_graph_localises_silent_rag_faults[...drop_list_item]` 失败 | 丢掉整条文档的消息损坏未被发现 | 跨跳检查用“重叠率 ≥0.6”判断是否为转发跳，整条记录丢失时重叠率低于阈值被跳过 | 改为可观测的插桩事实：发送方在交接前已记录输出（`sender_output_recorded`）才做跨跳检查，且不再设重叠阈值 | 该测试通过；dev2/cal2 clean FP 仍为 0 | 前 |
| D-016 | 中 | 代码 | `test_ir021` 失败 | 严格回放报告的是下游分歧 | 首个分歧（截断记录）被 researcher 的 gather 吸收 | `Recording.divergences` 记录首个分歧，回放报告优先给出 | 通过 | 前 |
| D-017 | 中 | 代码 | 浏览器 E2E（Playwright）失败 | 未带 token 打开页面时出现未处理的 Promise rejection | RunsPage 对 401 没有 catch | 显示错误信息 | 浏览器 E2E 通过 | 后（仅 UI） |
| D-018 | 低 | 工具（审计） | eval2 生成后审计报“实体重叠” | `Sales` 部门名出现在 dev2 code 请求中 | 实为“sales tax”，审计用大小写不敏感子串匹配 | 改为整词、大小写敏感匹配（数据未改） | 审计通过 | 后（仅审计工具） |
| D-019 | 中 | 分析脚本 | 生成 C1 报告时 KeyError | 部分“已显现”任务没有可计分的根 | 噪声在注入点之前触发，注入故障未触发，但输出仍与孪生运行不同 | 主分析总体明确为“**故障已触发且已显现**”（C0 中两者等价：0 个未触发）；未触发任务单独计数 | C0 数字不变；C1 排除 9 个任务并在报告中列出 | 后（预注册写的是“已显现的含故障任务”，此处为澄清） |
| D-020 | 中 | 设计（基线） | dev2 上 LLM 基线 3/16 | 把重试成功的瞬时错误判为无故障、质疑业务约定 | 提示词中的故障定义与基准不一致 | 提示词修订一次（`llm-attr-v2`，仅对齐定义，不含任务特定提示） | dev2 11/16 | 前 |
| D-021 | 低 | 环境/工具 | 开发中补丁脚本写入 f-string 换行 | 语法错误 | 补丁转义问题 | 修正 | 测试通过 | 前 |
| D-022 | — | 已知局限（未修） | IR-011 测试调试 | 数值被改成恰好等于输入中另一个数（×2.0 = 3384）时 grounding 无法发现 | 方法设计固有 | 未修；文档披露 | — | — |
| D-023 | 中 | 数据（标签） | 分析 C0 中 clean 任务失败 | 11 个 eval2“缺失约束”clean 任务标签为 clarification，但请求实际完整（系统给出 plan/approve/reject） | 生成器用字符串替换删除 origin/vendor；两个新 eval 模板措辞（"departing X;"、"with V"）不匹配替换模式，未删除任何内容 | **未修改 eval2**（预注册禁止事后改测试集）。报告同时给出原始任务成功率与排除这 11 个任务的敏感性分析；归因指标不受影响（无注入故障）。v1.2 应改为结构化生成请求而非字符串删除 | C0 task_success 428/500 → 428/489；C2 85/100 → 85/99 | 后（发现于实验后） |
| D-024 | 低 | 测试 | 全量测试 7 次中失败 1 次（未记录用例名） | 偶发失败 | 最可能是“三个并行检索时间重叠”断言：Windows 墙钟粒度下 2–8 ms 的调用偶尔看起来不重叠（单独测量 2/300）；无法证明那次失败就是它 | 改为基于事件序号断言（所有 tool.call 先于任一 tool.result），300 次 0 失败 | 之后 4 次全量通过 | 后 |
| D-025 | 中 | 代码（审计） | 二次独立审核 R2-008 | 实体泄漏检查从不命中 | 补丁脚本的转义把 `\b` 写成了退格符 `\x08` | 改用 `chr(92)` 构造并写入；全库扫描无退格符 | 审计重跑：0 命中（原 33 个“Sales”/“sales tax”词汇碰撞） | 后 |
