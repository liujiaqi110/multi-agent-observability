# 独立审核发现的处理（v1.1）

审核来源：`docs/reports/independent_review_v1.0.md`。审核由**独立 reviewer 子 Agent** 在 tag `v1.0` 的只读副本上完成（未参与编写代码；可运行测试与复现脚本，不能修改代码）。下表的修复与测试由开发 Agent 完成；修复是否充分**没有**再经独立复审（见文末“局限”）。

测试均位于 `tests/integration/test_v11.py`，除非另注。所有测试在 Windows 本机与 Linux 容器中均通过（见 `regression_tests_v1.1.md`）。

| ID | 级别 | 问题（摘要） | 处理 | 回归测试 | 状态 |
|---|---|---|---|---|---|
| IR-001 | high | 反事实重执行没有挂注入器，“干预”等于“移除注入”，按构造必然“解决” | `counterfactual(..., environment=)`：基准侧把**持久性故障**作为“世界条件”重新挂上；非持久故障按“瞬时”处理。消息与 LLM 重执行路径同样经过环境拦截器 | `test_ir001_counterfactual_respects_persistent_environment`（同一 trace：无环境 → resolved；有持久环境 → 仍失败） | 已修复。UI/API 中的单条反事实没有环境信息，页面注明“假设瞬时故障” |
| IR-002 | high | invalid_args 注入后 span 记录注入前参数（dict 别名） | 拦截上下文使用参数副本，注入后的参数写回 span | `test_ir002_injected_invalid_args_are_recorded` | 已修复 |
| IR-003 | medium | `iterations_bounded` 在超过迭代上限时恒真 | 失败结果携带真实迭代数；终止指标改为从 trace 中的 checkpoint 事件观测迭代数 | `test_ir003_iterations_bound_observed_from_trace`（含篡改检测） | 已修复 |
| IR-004 | medium | 无付费景点可删时仍“降级”，产生两次相同计算 → 干净 trace 误报 | 只有存在可删除的付费景点时才降级 | `test_ir004_no_identical_recalculation_without_paid_attractions` | 已修复 |
| IR-005 | medium | 基准中所有工具错误都来自注入，`error_leaf` 几乎等于标签 | (1) 新增**环境噪声**稳健性条件 C1：未标注的瞬时 503/超时，与注入不可区分，真值单独标为 `environment_noise`；(2) 报告按故障类别分层，单独给出“静默类”（事实篡改、信息丢失、消息篡改、模型生成错误、约束遗漏）结果 | `test_noise_is_deterministic_and_labelled_separately` | 已处理。**残余**：C0 中错误类故障仍可被任何方法直接定位；C1 中所有方法对干净任务的误报（15.2%）全部来自噪声 span |
| IR-006 | medium | 基线对 3 类故障结构性失明，却以显著性呈现 | 统计报告按故障类别分层；v1.0 报告的相关表述在 `comparison_v1.0_v1.1.md` 中更正 | — | 已处理（报告层面） |
| IR-007 | medium | 门禁把 (sample, seed) 当独立样本 | 门禁以**任务**为配对单位，seed 先平均；最小样本数按任务计；宣称提升需 CI 下界 > 0 且 McNemar p < 0.05 | `test_ir007_gate_pairs_by_task_not_seed`（复现审核者的 7 样本×3 seed 例子） | 已修复 |
| IR-008 | medium | 全对时 bootstrap 给出零宽 CI | 比例改用 Wilson 区间；差值仍用配对 bootstrap | `test_ir008_wilson_interval_is_not_degenerate`（24/24 → 下界 0.862） | 已修复 |
| IR-009 | medium | 泄漏审计多项检查失效（比较模板 ID、未查传递导入等） | 新的 `audit_v2`：比较**模板文本**、实体分区、请求中出现的他组实体（整词匹配）、评估集与开发集的故障机制重叠、样本中的标签键、**传递导入**（子进程导入归因包后检查 `sys.modules`） | `test_ir009_audit_v2_checks_texts_entities_and_imports` | 已修复（v1 审计保留为历史） |
| IR-010 | medium | test 与 dev 共用故障机制 | v2：评估集的故障机制（类型, 目标, 算子）与开发/校准集**不相交**，且在冻结后才编写与生成 | 审计项 `mechanism_overlap_eval_vs_dev_cal = []` | 已修复（v2） |
| IR-011 | medium | 传播抑制只看图可达性 | 语义图方法中只有**值类异常**（错误值起源、跨跳改变、未落地数值、遗漏）向下游传播；无关的错误/重复调用不再压低下游独立根。v1.0 graph 方法作为历史基线**保持不变** | `test_ir011_independent_root_downstream_of_error_is_not_suppressed` | 已修复（新方法） |
| IR-012 | low | Top-k 与 verdict 无关 | 严格计分：只有 verdict=fault 时排名才计分；同时保留 `rank_lenient` | `test_ir012_scoring_requires_fault_verdict` | 已修复 |
| IR-013 | medium | 取消时不写真值、Telemetry 状态泄漏 | `forget_trace`/`finalize` 移入 `finally`；按 trace 清理依赖表 | `test_ir013_ground_truth_written_on_cancellation` | 已修复 |
| IR-014 | low | span 持久化异常被静默吞掉；任何 IntegrityError 都算重复导出 | 记录日志并在 `/api/health` 暴露计数；只有主键已存在才算重复导出，其他约束错误抛出 | 间接：并发测试断言 `span_persistence_failures == 0` | 部分测试（错误路径未直接测） |
| IR-015 | medium | 无认证；compose 对外网卡暴露；文档说法矛盾 | `MAO_API_TOKEN`（Bearer / X-API-Key，`hmac.compare_digest`）；compose 端口改为 `127.0.0.1:8000:8000`；UI 支持输入 token | `test_auth_required_when_token_configured`；Docker 实测无 token 返回 401 | 已修复。仍无用户/角色体系，见已知限制 |
| IR-016 | low | 幂等键不校验请求；ID 取键后 12 位 | 同键不同请求 → `IdempotencyConflict`；ID 改为键的 sha256 前缀 | `test_ir016_idempotency_key_conflict` | 已修复 |
| IR-017 | low | D-004 回归测试未覆盖 runner 路径 | 新测试走 `run_v2` 路径并检查 trace 中无故障/样本/分层/机制标记；v2 任务 ID 为不透明哈希 | `test_ir017_runner_path_leaves_no_label_markers` | 已修复。**注意**：UI/API 中手动运行数据集样本时，trace 属性仍记录 `sample_id`（为了交互式评测），该路径不用于 benchmark |
| IR-018 | low | 重试规则复制了实现常量；把参数错误当可重试 | 评测侧独立定义策略：瞬时错误最多 3 次；参数错误后只允许**改变参数**的重试 | `test_ir018_retry_with_unchanged_rejected_args_is_a_violation` | 已修复 |
| IR-019 | low | 门禁 cost 用未配对子集；不检查 gates hash / 配置 | cost 只在两边都已知的任务上比较；gates hash、seed、limit 不一致 → fatal | `test_ir019_cost_compared_only_on_tasks_where_both_runs_know_it` | 已修复 |
| IR-020 | low (suspected) | Judge 不检查 verdict 与 score 一致性 | 不一致 → `inconclusive`（`verdict_score_inconsistent`） | `test_ir020_judge_inconsistent_verdict_is_inconclusive` | 已修复 |
| IR-021 | low (suspected) | 被截断的录制被当作真实输出用于回放比较 | 严格回放遇到截断记录 → `ReplayDivergence`；反事实中截断记录强制实时重执行；回放报告给出**首个**分歧 | `test_ir021_truncated_recording_is_a_divergence` | 已修复 |

## 审核报告第 3 节要求更正的说法

见 `comparison_v1.0_v1.1.md` §3（逐条列出 v1.0 报告中被推翻或需要限定的结论）。

## 局限

- 修复由开发 Agent 自己实现与验证，**没有第二轮独立复审**。
- IR-014 的错误路径、IR-015 的多用户权限模型没有覆盖。
