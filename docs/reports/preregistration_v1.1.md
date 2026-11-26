# v1.1 预注册：假设、主要指标与分析计划

冻结时间：2026-11-26。本文件、`experiments/gates_v2.yaml` 与全部归因/评测/统计代码在**独立评估集 eval2 生成之前**提交（见 git 历史，本文件所在 commit 即冻结点）。eval2 的生成代码（新模板、新实体分区、新故障机制）在冻结 commit **之后**编写。冻结后发现的任何缺陷：如修复，必须同时报告修复前与修复后的结果，并说明原因。

## 1. 数据与单位

- 评估集 eval2：5 个工作流 × 100 个独立任务 = 500。分析单位 = 任务。主分析只用 seed 1；任何额外 seed 只用于稳健性描述，**不计入样本数**。
- 分层：clean（无注入）/ single / multi；按工作流与故障类别分层报告。
- 归因主分析总体：**已显现（manifested）**的含故障任务（与无故障孪生运行相比，最终输出或轨迹发生变化）。未显现的故障单独报告。误报率在 clean 任务上计算。
- 条件：
  - C0（主）：mock provider，无环境噪声。
  - C1（稳健性）：mock，环境噪声率 0.05（未标注的瞬时错误/超时，与注入故障不可区分）。
  - C2（真实模型）：DeepSeek 作为运行时模型，eval2 中每个工作流前 20 个任务（共 100），seed 1。单独报告，不与 mock 合并。
  - LLM 归因基线：DeepSeek（`llm-attr-v2` 提示词，在 dev2 上修订过一次），在 C0 的全部 500 条 trace 上运行。

## 2. 方法（全部冻结）

基线：earliest_error、last_error、dep_backtrack、error_propagation、graph（v1.0 方法）、llm（DeepSeek）。
主方法：semantic_graph（v1.1）。消融：-no_deps、-no_lineage、-no_semantic、-no_suppression；增强：semantic_graph+cf（反事实重排，真实重执行，持久性故障在反事实环境中保持生效）。

## 3. 假设与判定规则

| ID | 假设 | 指标 | 判定 |
|---|---|---|---|
| H1 | semantic_graph 的 Top-1 高于 graph（v1.0） | Top-1（严格：仅当 verdict=fault 时计分） | 配对 McNemar 精确检验 p < 0.05 **且** 配对 bootstrap 95% CI 下界 > 0 |
| H2 | semantic_graph 在 clean 任务上误报率 ≤ 5% | FP 率（C0） | 点估计 ≤ 0.05；同时报告 Wilson 95% CI |
| H3 | semantic_graph Top-1 高于每个非 LLM 基线 | Top-1 | 同 H1，对 5 个基线做 Holm 校正 |
| H4 | semantic_graph Top-1 高于 LLM 基线 | Top-1 | 同 H1 |
| H5 | 每个组件都有正贡献 | 完整方法 − 各消融的 Top-1 差 | 同 H1，对 5 个比较做 Holm 校正；差值 CI 跨 0 即“未证明有贡献” |

所有比较都报告：Top-1、Top-3、MRR、漏检率（判为 no_fault）、unknown 比例、覆盖率（判为 fault 且给出候选的比例）、clean 误报率、每条 trace 的归因延迟（ms），LLM 基线另报 token 用量（成本：未配置价格则为 null）。

## 4. 不做的事

- eval2 生成后不修改任何阈值、提示词、算法参数或数据集；不删除困难样本。
- 结果不支持假设时，如实报告为不支持。
- 人工标注：本轮没有人工标注者，所有人工校准相关项标记 NOT RUN。
