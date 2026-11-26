# Benchmark 报告（v1.0）

生成日期：2026-11-26。所有表格由 `experiments/make_report_tables.py` 从 `experiments/runs/<run_id>.json`（运行产物，未入库；同样内容存于数据库 `benchmark_runs` 表，可在 UI「Benchmarks & Gate」查看）自动生成，未手工改写数字。

## 1. 实验设置

| 项 | 内容 |
|---|---|
| 代码版本 | 所有 FINAL 运行的源码为 commit `c0bab5b`（DeepSeek 运行记录为 `c0bab5b-dirty`：运行期间仅修改了 docs/ 与报告脚本，`git diff c0bab5b -- src tests datasets experiments/gates.yaml` 为空） |
| 门禁阈值 | `experiments/gates.yaml`，在任何 test 运行前提交（commit `c06054a`），sha256 前缀 `239f2a963459` 记录于每次运行 |
| 数据 | dev 24 / calibration 16 / test 40 / stress 25 条；合成模板数据，**仅为开发集规模，不具统计代表性** |
| seed | Mock：1,2,3；DeepSeek：1,2 |
| 模型 | Mock = 确定性规则桩（不是语言模型）；DeepSeek：请求模型 `deepseek-chat`，API 返回的模型名为 `deepseek-flash`（228/228 次调用），temperature 0，seed 透传 |
| 状态 | 所有自动评分 `evaluation_status=provisional`、`human_approved=false` |

**读数前必须知道的三点：**

1. dev 集是归因方法与规则的设计依据；test 与 dev 在城市与请求模板上互斥（泄漏审计通过），但**故障机制（6 类注入点）相同**，所以 test 上的高分只说明“对已知故障类型有效”，不能外推。
2. `stress` 集在方法和门禁冻结**之后**生成，只使用 dev 中从未出现的注入点，运行一次、未调参，是本项目唯一的分布外证据。
3. Mock 下不同 seed 只改变故障参数（如篡改比例），轨迹几乎相同；按“记录”计的置信区间偏乐观。配对比较表同时给出“每样本一条记录”的结果。

## 2. 结果总表
### FINAL-dev-mock-3seeds (`bm-20261126T105101-35d413`)

- split / dataset: `dev@e7789d24a1e6+c587165757ff`; samples 24 × seeds [1, 2, 3] = 72 records
- provider / model: `mock` / `mock-deterministic-v1` (mock=True); git `c0bab5b47b254e3bbca097e6e02a0235eedbaea6`; gates sha256 `239f2a963459`
- latency p50 217 ms, p95 641 ms; input tokens None; cost None (null = no pricing configured)
- evaluation_status=provisional, human_approved=false

| metric | category | pass rate [95% bootstrap CI] | n applicable | n/a | inconclusive |
|---|---|---|---|---|---|
| argument_correctness | trajectory | 0.909 [0.833, 0.970] | 66 | 6 | 0 |
| completeness | outcome | 1.000 [1.000, 1.000] | 57 | 15 | 0 |
| constraint_satisfaction | outcome | 1.000 [1.000, 1.000] | 51 | 21 | 0 |
| duplicate_calls | trajectory | 0.955 [0.894, 1.000] | 66 | 6 | 0 |
| efficiency | trajectory | 0.636 [0.515, 0.758] | 66 | 6 | 0 |
| factual_correctness | outcome | 1.000 [1.000, 1.000] | 51 | 21 | 0 |
| handoff_compliance | trajectory | 1.000 [1.000, 1.000] | 66 | 6 | 0 |
| retry_policy | trajectory | 1.000 [1.000, 1.000] | 24 | 48 | 0 |
| task_success | outcome | 0.917 [0.847, 0.972] | 72 | 0 | 0 |
| termination | trajectory | 1.000 [1.000, 1.000] | 72 | 0 | 0 |
| tool_selection | trajectory | 1.000 [1.000, 1.000] | 66 | 6 | 0 |

| method | Top-1 [95% CI] | Top-3 | MRR | recall@3 | agent Top-1 | missed (said no_fault) | clean FP | unknown | n faulty / clean |
|---|---|---|---|---|---|---|---|---|---|
| graph | 1.000 [1.000, 1.000] | 100.0% | 1.000 | 100.0% | 100.0% | 0.0% | 0.0% | 0.0% | 42 / 30 |
| earliest_error | 0.571 [0.429, 0.714] | 57.1% | 0.571 | 53.6% | 57.1% | 7.1% | 0.0% | 0.0% | 42 / 30 |
| last_error | 0.357 [0.214, 0.500] | 57.1% | 0.440 | 53.6% | 35.7% | 7.1% | 0.0% | 0.0% | 42 / 30 |
| graph_cf | 1.000 [1.000, 1.000] | 100.0% | 1.000 | 100.0% | 100.0% | 0.0% | 0.0% | 0.0% | 42 / 30 |

Top-1 by fault type (layered error analysis):

| fault type | n | graph | earliest_error | last_error | graph_cf |
|---|---|---|---|---|---|
| corrupt_message | 6 | 100.0% | 0.0% | 0.0% | 100.0% |
| duplicate_call | 3 | 100.0% | 0.0% | 0.0% | 100.0% |
| invalid_args | 6 | 100.0% | 100.0% | 100.0% | 100.0% |
| multi_root | 3 | 100.0% | 100.0% | 0.0% | 100.0% |
| timeout | 9 | 100.0% | 100.0% | 66.7% | 100.0% |
| tool_error | 6 | 100.0% | 100.0% | 50.0% | 100.0% |
| wrong_fact | 9 | 100.0% | 0.0% | 0.0% | 100.0% |

Paired comparison on identical faulty records (graph vs baseline, Top-1):

| comparison | n | mean diff [95% CI] | McNemar exact p | graph-only hits | baseline-only hits |
|---|---|---|---|---|---|
| graph - earliest_error, all seeds (records are NOT independent across seeds) | 42 | 0.429 [0.286, 0.571] | 7.63e-06 | 18 | 0 |
| graph - last_error, all seeds (records are NOT independent across seeds) | 42 | 0.643 [0.500, 0.786] | 1.49e-08 | 27 | 0 |
| graph - earliest_error, seed 1 only (one record per sample) | 14 | 0.429 [0.143, 0.714] | 0.0312 | 6 | 0 |
| graph - last_error, seed 1 only (one record per sample) | 14 | 0.643 [0.357, 0.857] | 0.00391 | 9 | 0 |

### FINAL-test-mock-3seeds (`bm-20261126T105135-df896c`)

- split / dataset: `test@d502a240d242+3004def8b016`; samples 40 × seeds [1, 2, 3] = 120 records
- provider / model: `mock` / `mock-deterministic-v1` (mock=True); git `c0bab5b47b254e3bbca097e6e02a0235eedbaea6`; gates sha256 `239f2a963459`
- latency p50 223 ms, p95 664 ms; input tokens None; cost None (null = no pricing configured)
- evaluation_status=provisional, human_approved=false

| metric | category | pass rate [95% bootstrap CI] | n applicable | n/a | inconclusive |
|---|---|---|---|---|---|
| argument_correctness | trajectory | 0.919 [0.865, 0.964] | 111 | 9 | 0 |
| completeness | outcome | 1.000 [1.000, 1.000] | 93 | 27 | 0 |
| constraint_satisfaction | outcome | 1.000 [1.000, 1.000] | 84 | 36 | 0 |
| duplicate_calls | trajectory | 0.946 [0.901, 0.982] | 111 | 9 | 0 |
| efficiency | trajectory | 0.649 [0.559, 0.730] | 111 | 9 | 0 |
| factual_correctness | outcome | 1.000 [1.000, 1.000] | 84 | 36 | 0 |
| handoff_compliance | trajectory | 1.000 [1.000, 1.000] | 111 | 9 | 0 |
| retry_policy | trajectory | 1.000 [1.000, 1.000] | 42 | 78 | 0 |
| task_success | outcome | 0.900 [0.842, 0.950] | 120 | 0 | 0 |
| termination | trajectory | 1.000 [1.000, 1.000] | 120 | 0 | 0 |
| tool_selection | trajectory | 1.000 [1.000, 1.000] | 111 | 9 | 0 |

| method | Top-1 [95% CI] | Top-3 | MRR | recall@3 | agent Top-1 | missed (said no_fault) | clean FP | unknown | n faulty / clean |
|---|---|---|---|---|---|---|---|---|---|
| graph | 1.000 [1.000, 1.000] | 100.0% | 1.000 | 100.0% | 100.0% | 0.0% | 0.0% | 0.0% | 72 / 48 |
| earliest_error | 0.583 [0.472, 0.708] | 58.3% | 0.583 | 56.2% | 58.3% | 8.3% | 0.0% | 0.0% | 72 / 48 |
| last_error | 0.375 [0.264, 0.486] | 58.3% | 0.451 | 56.2% | 37.5% | 8.3% | 0.0% | 0.0% | 72 / 48 |
| graph_cf | 1.000 [1.000, 1.000] | 100.0% | 1.000 | 100.0% | 100.0% | 0.0% | 0.0% | 0.0% | 72 / 48 |

Top-1 by fault type (layered error analysis):

| fault type | n | graph | earliest_error | last_error | graph_cf |
|---|---|---|---|---|---|
| corrupt_message | 9 | 100.0% | 0.0% | 0.0% | 100.0% |
| duplicate_call | 6 | 100.0% | 0.0% | 0.0% | 100.0% |
| invalid_args | 9 | 100.0% | 100.0% | 100.0% | 100.0% |
| multi_root | 3 | 100.0% | 100.0% | 0.0% | 100.0% |
| timeout | 18 | 100.0% | 100.0% | 66.7% | 100.0% |
| tool_error | 12 | 100.0% | 100.0% | 50.0% | 100.0% |
| wrong_fact | 15 | 100.0% | 0.0% | 0.0% | 100.0% |

Paired comparison on identical faulty records (graph vs baseline, Top-1):

| comparison | n | mean diff [95% CI] | McNemar exact p | graph-only hits | baseline-only hits |
|---|---|---|---|---|---|
| graph - earliest_error, all seeds (records are NOT independent across seeds) | 72 | 0.417 [0.306, 0.528] | 1.86e-09 | 30 | 0 |
| graph - last_error, all seeds (records are NOT independent across seeds) | 72 | 0.625 [0.514, 0.736] | 5.68e-14 | 45 | 0 |
| graph - earliest_error, seed 1 only (one record per sample) | 24 | 0.417 [0.208, 0.583] | 0.00195 | 10 | 0 |
| graph - last_error, seed 1 only (one record per sample) | 24 | 0.625 [0.417, 0.792] | 6.1e-05 | 15 | 0 |

### FINAL-stress-mock-3seeds (`bm-20261126T105233-e6c224`)

- split / dataset: `stress@b6da3cb26b9d+a513938c51e8`; samples 25 × seeds [1, 2, 3] = 75 records
- provider / model: `mock` / `mock-deterministic-v1` (mock=True); git `c0bab5b47b254e3bbca097e6e02a0235eedbaea6`; gates sha256 `239f2a963459`
- latency p50 232 ms, p95 895 ms; input tokens None; cost None (null = no pricing configured)
- evaluation_status=provisional, human_approved=false

| metric | category | pass rate [95% bootstrap CI] | n applicable | n/a | inconclusive |
|---|---|---|---|---|---|
| argument_correctness | trajectory | 0.880 [0.800, 0.947] | 75 | 0 | 0 |
| completeness | outcome | 1.000 [1.000, 1.000] | 69 | 6 | 0 |
| constraint_satisfaction | outcome | 1.000 [1.000, 1.000] | 69 | 6 | 0 |
| duplicate_calls | trajectory | 0.760 [0.667, 0.853] | 75 | 0 | 0 |
| efficiency | trajectory | 0.800 [0.707, 0.880] | 75 | 0 | 0 |
| factual_correctness | outcome | 0.826 [0.739, 0.913] | 69 | 6 | 0 |
| handoff_compliance | trajectory | 1.000 [1.000, 1.000] | 75 | 0 | 0 |
| retry_policy | trajectory | 1.000 [1.000, 1.000] | 42 | 33 | 0 |
| task_success | outcome | 0.920 [0.853, 0.973] | 75 | 0 | 0 |
| termination | trajectory | 1.000 [1.000, 1.000] | 75 | 0 | 0 |
| tool_selection | trajectory | 1.000 [1.000, 1.000] | 75 | 0 | 0 |

| method | Top-1 [95% CI] | Top-3 | MRR | recall@3 | agent Top-1 | missed (said no_fault) | clean FP | unknown | n faulty / clean |
|---|---|---|---|---|---|---|---|---|---|
| graph | 0.810 [0.714, 0.905] | 81.0% | 0.810 | 81.0% | 81.0% | 19.0% | 0.0% | 0.0% | 63 / 12 |
| earliest_error | 0.667 [0.556, 0.778] | 66.7% | 0.667 | 57.1% | 66.7% | 33.3% | 0.0% | 0.0% | 63 / 12 |
| last_error | 0.429 [0.302, 0.556] | 57.1% | 0.524 | 47.6% | 42.9% | 33.3% | 0.0% | 0.0% | 63 / 12 |
| graph_cf | 0.810 [0.714, 0.905] | 81.0% | 0.810 | 81.0% | 81.0% | 19.0% | 0.0% | 0.0% | 63 / 12 |

Top-1 by fault type (layered error analysis):

| fault type | n | graph | earliest_error | last_error | graph_cf |
|---|---|---|---|---|---|
| duplicate_call | 9 | 100.0% | 0.0% | 0.0% | 100.0% |
| invalid_args | 9 | 100.0% | 100.0% | 100.0% | 100.0% |
| multi_root | 9 | 100.0% | 100.0% | 0.0% | 100.0% |
| timeout | 15 | 100.0% | 100.0% | 60.0% | 100.0% |
| tool_error | 9 | 100.0% | 100.0% | 100.0% | 100.0% |
| wrong_fact | 12 | 0.0% | 0.0% | 0.0% | 0.0% |

Paired comparison on identical faulty records (graph vs baseline, Top-1):

| comparison | n | mean diff [95% CI] | McNemar exact p | graph-only hits | baseline-only hits |
|---|---|---|---|---|---|
| graph - earliest_error, all seeds (records are NOT independent across seeds) | 63 | 0.143 [0.063, 0.238] | 0.00391 | 9 | 0 |
| graph - last_error, all seeds (records are NOT independent across seeds) | 63 | 0.381 [0.270, 0.508] | 1.19e-07 | 24 | 0 |
| graph - earliest_error, seed 1 only (one record per sample) | 21 | 0.143 [0.000, 0.286] | 0.25 | 3 | 0 |
| graph - last_error, seed 1 only (one record per sample) | 21 | 0.381 [0.190, 0.619] | 0.00781 | 8 | 0 |

### FINAL-test-deepseek-seeds12 (`bm-20261126T105055-43a074`)

- split / dataset: `test@d502a240d242+3004def8b016`; samples 40 × seeds [1, 2] = 80 records
- provider / model: `deepseek` / `deepseek-chat` (mock=False); git `c0bab5b47b254e3bbca097e6e02a0235eedbaea6-dirty`; gates sha256 `239f2a963459`
- latency p50 4476 ms, p95 7984 ms; input tokens 60734; cost None (null = no pricing configured)
- evaluation_status=provisional, human_approved=false

| metric | category | pass rate [95% bootstrap CI] | n applicable | n/a | inconclusive |
|---|---|---|---|---|---|
| argument_correctness | trajectory | 0.919 [0.851, 0.973] | 74 | 6 | 0 |
| completeness | outcome | 1.000 [1.000, 1.000] | 62 | 18 | 0 |
| constraint_satisfaction | outcome | 1.000 [1.000, 1.000] | 56 | 24 | 0 |
| duplicate_calls | trajectory | 0.946 [0.892, 0.986] | 74 | 6 | 0 |
| efficiency | trajectory | 0.649 [0.541, 0.757] | 74 | 6 | 0 |
| factual_correctness | outcome | 1.000 [1.000, 1.000] | 56 | 24 | 0 |
| handoff_compliance | trajectory | 1.000 [1.000, 1.000] | 74 | 6 | 0 |
| plan_quality_judge | outcome | 1.000 [1.000, 1.000] | 56 | 24 | 0 |
| retry_policy | trajectory | 1.000 [1.000, 1.000] | 28 | 52 | 0 |
| task_success | outcome | 0.900 [0.825, 0.963] | 80 | 0 | 0 |
| termination | trajectory | 1.000 [1.000, 1.000] | 80 | 0 | 0 |
| tool_selection | trajectory | 1.000 [1.000, 1.000] | 74 | 6 | 0 |

| method | Top-1 [95% CI] | Top-3 | MRR | recall@3 | agent Top-1 | missed (said no_fault) | clean FP | unknown | n faulty / clean |
|---|---|---|---|---|---|---|---|---|---|
| graph | 1.000 [1.000, 1.000] | 100.0% | 1.000 | 100.0% | 100.0% | 0.0% | 0.0% | 0.0% | 48 / 32 |
| earliest_error | 0.583 [0.438, 0.729] | 58.3% | 0.583 | 56.2% | 58.3% | 8.3% | 0.0% | 0.0% | 48 / 32 |
| last_error | 0.375 [0.250, 0.500] | 58.3% | 0.451 | 56.2% | 37.5% | 8.3% | 0.0% | 0.0% | 48 / 32 |

Top-1 by fault type (layered error analysis):

| fault type | n | graph | earliest_error | last_error |
|---|---|---|---|---|
| corrupt_message | 6 | 100.0% | 0.0% | 0.0% |
| duplicate_call | 4 | 100.0% | 0.0% | 0.0% |
| invalid_args | 6 | 100.0% | 100.0% | 100.0% |
| multi_root | 2 | 100.0% | 100.0% | 0.0% |
| timeout | 12 | 100.0% | 100.0% | 66.7% |
| tool_error | 8 | 100.0% | 100.0% | 50.0% |
| wrong_fact | 10 | 100.0% | 0.0% | 0.0% |

Paired comparison on identical faulty records (graph vs baseline, Top-1):

| comparison | n | mean diff [95% CI] | McNemar exact p | graph-only hits | baseline-only hits |
|---|---|---|---|---|---|
| graph - earliest_error, all seeds (records are NOT independent across seeds) | 48 | 0.417 [0.271, 0.562] | 1.91e-06 | 20 | 0 |
| graph - last_error, all seeds (records are NOT independent across seeds) | 48 | 0.625 [0.479, 0.771] | 1.86e-09 | 30 | 0 |
| graph - earliest_error, seed 1 only (one record per sample) | 24 | 0.417 [0.208, 0.583] | 0.00195 | 10 | 0 |
| graph - last_error, seed 1 only (one record per sample) | 24 | 0.625 [0.417, 0.792] | 6.1e-05 | 15 | 0 |


## 3. DeepSeek（真实模型）补充

- 80 条记录（40 样本 × 2 seed），228 次 LLM 调用，输入 token 合计 60,734（真实值，来自 API usage）；cost 为 null（未配置价格，不估算）。
- LLM span 延迟 p50 1371 ms、p95 1931 ms；整条 trace p50 约 4.3 s。
- seed 1 与 seed 2 的最终结果 40/40 完全一致；与 Mock 的 seed-1 结果逐样本对比 0 处不一致。
- 任务失败的 8 条记录全部来自持久故障样本（`tool_timeout_persistent`、`tool_error_persistent`）——这是预期的：工具一直不可用时系统无法完成任务。
- 归因在 DeepSeek 轨迹上的结果与 Mock 相同（见上表），说明在本场景下归因主要依赖工具/消息层信号，与生成模型关系不大。**这不能说明归因器对“模型自身产生的错误”有效**——本基准没有注入模型层错误。

## 4. LLM Judge 校准（`experiments/judge_bias_probe.py`，DeepSeek 运行中的 40 条 plan 轨迹）

| judge | 解析成功 | 与规则 completeness 的一致率 | Cohen's κ | 冗长偏差探针（追加无信息长句后判定翻转） | 人工一致性 |
|---|---|---|---|---|---|
| mock（规则式桩） | 40/40 | 1.000 | 未定义（两者全为 pass，期望一致率=1） | 0/40 | **NOT RUN**（0 条人工标注） |
| deepseek（judge 模型 = 生成模型，`self_evaluation=true`） | 40/40 | 0.975 | 0.0 | 0/40 | **NOT RUN**（0 条人工标注） |

- κ=0 但一致率 97.5%：规则指标在这 40 条上全部为 pass，judge 判了 1 条 fail，这是“患病率悖论”，说明该子集类别极度不平衡、无法评估一致性，而不是“judge 很准”。
- 规则指标**不是人工标注**，以上只是两个自动评分器的一致性检查。
- 位置偏差：本 judge 为单输出打分，不涉及两两比较，位置偏差探针不适用（未运行）。
- 人工独立标注入口已实现（UI 评测页 / API），但本次交付**没有任何人工标注**，所有 judge 结论均为 provisional。

## 5. 回归门禁演示（配对比较，test 集，3 seeds，基线 = `FINAL-test-mock-3seeds`）

| 候选 | 门禁结果 | 关键检查（paired diff [95% CI]，McNemar p） |
|---|---|---|
| 同配置重跑 `bm-20261126T105321-0b9753` | **PASS**，宣称提升：无 | 全部指标 diff 0.000 [0.000, 0.000]；延迟 p95 比 1.067（≤1.5） |
| 工具最多尝试 1 次 `bm-20261126T105422-730696` | **FAIL**（exit 1） | task_success −0.200 [−0.275, −0.133]，p=1.19e-07；termination 0.000（D-007 修复前此项也失败）；efficiency +0.108 [0.036, 0.189]（info 角色，不影响门禁） |

门禁从不以单次波动宣称提升：只有 CI 下界 > 0 才列入 `claims`；数据版本或 seed 不一致直接判失败（单元测试覆盖）。

## 6. 局限

- 合成场景、合成目录、模板化请求；20–40 条/拆分，只够作为开发与回归基准。
- 故障是“受控注入”，真实系统中的故障分布未知；归因器对无可观测症状的故障（stress 中的景点价格错误）完全无效（0/12），对模型层语义错误未测试。
- 反事实验证（`graph_cf`）在本基准中没有改变任何排名（图方法 Top-1 已经命中），其增益**未被证明**；它的价值只体现在单条 trace 的人工核查中（UI 可用）。
- 人工校准、生产流量、多场景泛化均未完成。不得据此宣称生产就绪或全面优于其他工具。
