# 独立代码审查报告：multi-agent-observability v1.0

审查对象：`review-v1.0` 只读检出（tag v1.0，HEAD `b0e6f66`；实验代码版本 `c0bab5b`）
审查者：独立 reviewer。本人没有参与这份代码的编写。
日期：2026-11-26

## 0. 范围与方法

**读过的代码（逐行）：** `attribution/methods.py`、`benchmark/{scoring,stats,gate,runner,audit,datasets}.py`、`fault_injection/injector.py`、`tools/{executor,travel}.py`、`replay/engine.py`、`runtime/{runner,orchestrator,messaging,llm}.py`、`telemetry/{core,otlp}.py`、`evaluation/{engine,judge}.py`、`providers/mock.py`、`api/app.py`、`storage/store.py`（相关部分）、`utils.py`、`config.py`、`experiments/gates.yaml`、`docker-compose.yml`、`Dockerfile`、全部测试文件中的相关用例、`docs/reports/benchmark.md`、`docs/reports/final_review.md`、`defects.md`（相关条目）、README、design.md（相关段落）。

**运行过的内容：**
- 先把检出的 git 跟踪文件（不含 frontend）复制到 `reviewer_tmp/copy`，在副本中运行测试，避免测试或基准往检出目录写 `data/`、`experiments/runs/`。已确认包从副本的 `src` 加载。
  `PYTHONPATH=<copy>/src python -m pytest -q -p no:cacheprovider` 的结果是 **72 passed, 1 skipped, 1 deselected**。
- 复现脚本（全部使用 Mock provider，不调用外部 API）：`reviewer_tmp/probe1.py`（termination / dup_fp / cf_oracle / multi_prop / lenient）、`probe2.py`（cancel / cf_bystander / gate_pseudo / cost_unpaired）、`probe3.py`（invalid_args 输入记录、门禁伪重复）、`probe4.py`（test+stress seed 1：根/非根命中，错误 span 中注入所占比例）。另有几条 inline 命令：审计检查项、幂等键、导入审计绕过。
- 变异测试（只在副本中）：在 `benchmark/runner.py` 里重新引入 D-004 泄漏，然后跑隔离测试。跑完已恢复。
- 只读 git：`git log`，以及 `git diff c06054a c0bab5b -- src ...`，用来核实冻结后哪些代码有变动。

**没能检查的内容：** 前端（只 grep 了 `innerHTML` 一类危险用法，0 处）；PostgreSQL / Docker 部署；DeepSeek 真实运行（禁止调用付费 API）；`experiments/runs/*.json`（不在库内，因此无法逐条复核报告里的数字）；作者在冻结 gates 前是否看过 test 集结果（git 历史无法证明，也无法否定）。

**已核实没有问题的部分：**
- McNemar 精确双侧 p 值的公式正确（例如 2·0.5^18 = 7.63e-6，与报告一致）。
- bootstrap 的分位索引正确。
- 冻结 commit `c06054a` 之后，`attribution/`、`scoring.py`、`gate.py`、`stats.py` 都没有改动。
- 静态文件服务有 `resolve().is_relative_to(dist)` 防护，没有发现路径穿越。
- Mock 运行是确定性的。
- McNemar 和配对 bootstrap 的配对方式正确。

---

## 1. 发现汇总

| ID | 严重性 | 类别 | 一句话 |
|---|---|---|---|
| IR-001 | high | 真值泄漏 / 方法有效性 | 反事实重执行时没有挂载注入器，"干预"等于"移除注入"，按构造必然"解决"症状 |
| IR-002 | high | 可观测性正确性 | invalid_args 注入后，span 记录的是注入前的参数（别名 bug），trace 与实际执行不一致 |
| IR-003 | medium | 评测正确性 | termination 指标的 `iterations_bounded` 在 `max_iterations_exceeded` 时恒为真 |
| IR-004 | medium | 归因误报 / 运行时缺陷 | 降级时没有删掉任何景点，导致相同的 calc_budget 被调两次，干净 trace 被判为 fault；数据集恰好覆盖不到这种情况 |
| IR-005 | medium | 间接标签泄漏 / 基准有效性 | 基准中所有工具错误都来自注入，`error_leaf` 信号几乎就是标签本身 |
| IR-006 | medium | 基线 / 报告夸大 | 基线在三类故障上结构性失明，graph 相对基线的差距全部来自这三类 |
| IR-007 | medium | 统计 / 门禁 | 门禁把 (sample, seed) 当作独立样本；7 个样本复制 3 份即可"宣称提升" |
| IR-008 | medium | 统计 | 比例全为 1 时，百分位 bootstrap 给出零宽 CI [1.000, 1.000] |
| IR-009 | medium | 泄漏审计 | 审计有多项检查形同虚设：模板 ID 带拆分前缀、scenario_id 未列入 FAULT_KEYS、导入检查只看词法 |
| IR-010 | medium | 拆分独立性 | test 与 dev 只在与归因无关的维度上不同，故障机制表完全相同 |
| IR-011 | medium | 算法 | 传播抑制只看图可达性，独立的注入根被标成 propagated |
| IR-012 | low | 评分定义 | Top-k 与 verdict 无关；`unknown` 也能拿满分；任一注入 span 都算命中 |
| IR-013 | medium | 取消路径 | 取消时真值不落库、Telemetry 状态泄漏 |
| IR-014 | low | 错误吞没 | span 持久化失败被静默吞掉；任何 IntegrityError 都被当作"重复导出" |
| IR-015 | medium | 安全 | 所有端点均无认证；Docker 对所有网卡暴露端口，与报告"只监听 127.0.0.1"的说法矛盾 |
| IR-016 | low | 副作用 / 幂等 | 幂等键不校验请求内容；hold_id 取键的后 12 位，会冲突 |
| IR-017 | low | 测试 | D-004 的回归测试没有覆盖 benchmark runner；变异后测试仍通过 |
| IR-018 | low | 循环验证 | retry_policy 和 duplicate_calls 的规则与实现共享同一份常量和假设 |
| IR-019 | low | 门禁 | cost 用未配对的子集求和；没有比较两次运行的 gates hash / 配置 / limit |
| IR-020 | low | Judge | 不检查 verdict 与 score 是否一致（suspected，未复现） |
| IR-021 | low | 回放保真 | 录制的 payload 经过脱敏和截断后被当作真实输出回放（suspected，未复现） |

---

## 2. 详细发现

### IR-001 [high] 反事实重执行不挂注入器，"干预"即"移除注入"（真值泄漏 / 方法有效性）

**位置：** `replay/engine.py:173-176`（`counterfactual` 调用 `run_task` 时没有传 `interceptor`）；`runtime/messaging.py:73-78`（`recording` 存在时走 `elif`，消息拦截器被跳过）；`benchmark/runner.py:49-71`（`graph_with_counterfactual`）。

**描述：** 反事实分析的做法是：把候选 span 强制实时重执行，其余调用从录制中回放。重执行时没有 FaultInjector，所以对注入 span 的"干预"实际上就是把注入的故障删掉。这和真实世界的语义不一致：持续性上游故障、确定性的错误数据源，重新执行一遍仍然会出错。结果是 `symptoms_resolved` 只会在注入点上出现，方法通过注入机制间接拿到了标签。

**证据**（`probe1.py cf_oracle`，persistent tool_error 注入 search_hotels，attempt 1/2/3 全部注入）：

```
source outcome failed injected spans 3
CF on root: live_calls ['researcher/search_hotels#1', ...] resolved True after outcome plan
```

在一个"持续性故障"上，只重跑第 1 次调用就"解决"了。

**为什么重要：**
- README 把它宣传为"反事实验证"，UI 把 resolves 当作证据展示。
- `test_counterfactual_distinguishes_root_from_bystander` 依赖的正是同一个假设（无注入的重执行），属于循环验证。
- 报告称 graph_cf "增益未被证明"，这一点是诚实的。但"resolves"作为根因的佐证本身不成立。

**建议：**
- 反事实重执行时保留注入器，或者让注入器对已确认为 persistent 的故障在重执行时继续生效。
- 或者在文档和 UI 中明确写出："CF 只能证明'若该调用返回正确值则症状消失'，不能证明故障是瞬态的或可修复的。"
- 在基准中不要把 CF 结果当作对根因的验证。

### IR-002 [high] invalid_args 注入后，span 记录的输入是注入前的参数（可观测性正确性）

**位置：** `tools/executor.py:223,228-229`；`fault_injection/injector.py:96-99`。

**描述：** `_call_once` 用 `CallContext(..., args, ...)` 构造 ctx 时，传入的是**同一个 dict 对象**。`before_tool` 里的 `ctx.args.update(bad)` 会原地修改 `args`，所以紧接着的 `if ctx.args != args` 永远为 False，`sp.set_input(ctx.args)` 从来没有执行过。工具实际用坏参数执行，trace 里记录的却是原始的合法参数。

**证据**（`probe3.py`）：

```
injected override: {'nights': -1}
recorded input nights = 3 | status error ToolArgumentError | nights must be an int >= 1
```

**为什么重要：**
- 对一个可观测性平台来说，trace 记录的必须是实际执行的内容，这是核心契约，这里被违反了。
- 在 trace 中，失败的 attempt 1 和成功的 attempt 2 输入完全相同，人和算法都无法解释前者为什么失败。
- 录制回放 / 反事实是用记录的 input 判断"输入是否改变"（`Recording.decide`，`executor.py:96-108`），依据本身就是错的。
- `argument_correctness` 只能靠 `error_type` 判断，无法检查参数本身。

**建议：** 在 `_call_once` 里先保存原始参数的深拷贝，例如 `orig = copy.deepcopy(args)`，或者把 `dict(args)` 传给 ctx，然后比较 `ctx.args != orig`。补一个测试，断言记录的 input 等于实际执行的参数。

### IR-003 [medium] termination 指标在 max_iterations_exceeded 时恒为 pass（评测正确性）

**位置：** `evaluation/engine.py:306`；`runtime/orchestrator.py:117-118, 200`；`runtime/contracts.py:103`（`iterations: int = 0`）。

**描述：** 超过迭代上限时抛出 `WorkflowFailure("max_iterations_exceeded")`，构造出的 `FinalResult` 中 `iterations` 用的是默认值 0。于是 `iterations_bounded = 0 <= max_iter` 恒为真。这个检查恰好在它本该捕获的情况下失效。

**证据**（`probe1.py termination`，persistent corrupt_message，max_iterations=2）：

```
outcome failed max_iterations_exceeded iterations 0
termination pass {"checks": {"trace_closed": true, "termination_event": true, "iterations_bounded": true, ...}}
```

**为什么重要：**
- 报告中 termination 在所有拆分上都是 1.000，门禁把它当作 `max_regression: 0.0` 的硬指标。
- 对"迭代失控"类回归，这个指标完全不敏感。
- `test_max_iterations_bound` 只检查了运行时的行为，没有检查评测结果。

**建议：**
- 在 WorkflowFailure 路径上记录实际的迭代次数。
- 或者让 termination 指标根据 reviewer/agent span 数、`decision=revise` 事件数独立统计迭代次数，不依赖运行时自报的值。

### IR-004 [medium] 干净 trace 上出现重复调用，被归因为 fault（归因误报 / 运行时缺陷）

**位置：** `runtime/orchestrator.py:307-312`；`attribution/methods.py:198-208`；`evaluation/engine.py:264-275`。

**描述：** 预算超支时，代码会执行"去掉付费景点"再估算一次。如果 picks 本来就全是免费景点，第二次 calc_budget 的输入与第一次完全相同。这本身就是运行时的冗余调用，graph 方法会把它判为 `duplicate`，并给出 verdict=`fault`，而真值为空。数据集的 `days` 取值为 2-5，picks 至少 4 个，几乎必然包含付费景点，所以基准覆盖不到这种情况。报告中"干净样本误报 0%"只在这个分布下成立。

**证据**（`probe1.py dup_fp`，1 天 Kyoto，兴趣 shopping+culture，预算 100，未注入任何故障）：

```
no faults injected; outcome budget_conflict | graph verdict fault [('calc_budget', ['duplicate_of:8fc0e160ad6a8aa8'])]
duplicate_calls metric: fail
gt rows: []
```

**建议：**
- 运行时：`picks` 没有变化时跳过第二次估算。
- 归因：duplicate 信号只在"重复调用确实影响了结果"或"明显不必要"时才升级为 fault。
- 基准：加入 1 天行程和全免费景点的干净样本。

### IR-005 [medium] 基准中所有工具错误都来自注入（间接标签泄漏 / 基准有效性）

**位置：** `fault_injection/injector.py:100-105`；`tools/travel.py:16`（`ToolUpstreamError` 只由注入器抛出）；`tools/executor.py:143-146`（工具正常延迟为 2-8 ms，超时阈值为 250 ms）；`tests/unit/test_isolation.py:32-45`。

**描述：** 在这个合成世界里，工具自身永远不会超时，也不会抛 Upstream 错误；参数错误也只在注入时出现。因此"有错误的工具 span"在 Mock 和 DeepSeek 两种运行中都等价于"注入点"。超时 span 的时长约为 250 ms，正常调用只有毫秒级，这是一个非常强的时序标记。隔离测试只 grep 了字面量 "fault/inject/ground_truth"，检测不到这类**行为性标记**。

**证据**（`probe4.py`，test 和 stress 各 1 个 seed）：

```
tool error spans (error_type, is_injected): {('TimeoutError', True): 23, ('ToolUpstreamError', True): 11, ('ToolArgumentError', True): 6}
timeout span durations ms: [239 ... 266]
```

40/40 个错误 span 都是注入点，0 个是自然错误。

**为什么重要：** timeout、tool_error、invalid_args 三类故障上的 Top-1 = 100% 主要说明"能区分叶子 span 和父 span"，不能说明"能在含背景噪声的真实错误中定位根因"。v0.5 "标签隔离：通过"的结论只在字面层面成立。

**建议：**
- 在干净样本中加入自然的背景错误，例如随机的瞬态错误再加重试成功、与注入无关的慢调用。
- 让注入的超时时长分布与自然慢调用重叠。
- 在报告中说明"所有错误 span 均为注入"。

### IR-006 [medium] 基线在三类故障上结构性失明，差距被包装成显著性结果（基线 / 报告夸大）

**位置：** `attribution/methods.py:77-99`；`docs/reports/benchmark.md` §2 配对比较表。

**描述：** earliest_error 和 last_error 只看 error 状态以及 `error/validation.failed/fact.mismatch` 事件。duplicate_call 没有任何异常事件，基线不会产生候选，结果为 no_fault。wrong_fact 和 corrupt_message 的唯一异常落在 reviewer 上。分层表显示：在两边都有信号的 timeout、tool_error、invalid_args 上，earliest_error 的 Top-1 也是 100%；全部差距（例如 test 集上的 30 例 graph-only hits）都来自这三类基线无法处理的故障。表格却用 McNemar p=1.86e-09 一类数字来呈现这个差距。

**为什么重要：** 这不是算法优势的证据，而是两种方法拥有的信号不同。`final_review.md` 已限制 3 中部分承认了这一点，但 `benchmark.md` 主表的写法容易让人误读。

**建议：**
- 增加一个公平的基线，例如"earliest anomaly + 同样的血缘/重复信号"，或者"把 graph 的信号集原样交给 earliest 排序"，以隔离"图结构与传播抑制"本身的贡献。
- 在主表中按"基线可见 / 不可见"两类分开报告。

### IR-007 [medium] 门禁把种子副本当作独立配对样本（统计 / 门禁）

**位置：** `benchmark/gate.py:51-74`（`key=(sample_id, seed)`；配对 bootstrap 和 McNemar 都按记录计算）；`gates.yaml` 中的 `min_paired_samples: 20`。

**描述：** 报告本身也承认，Mock 下不同 seed 的轨迹几乎相同。门禁却把每个 (sample, seed) 当作独立观测。这有两个后果：第一，7 个样本跑 3 个 seed 就能凑出 21 条记录，满足 `min_paired_samples`；第二，CI 被人为收窄，既可能把"单次波动"判为"显著提升"，也可能放过回归。

**证据**（`probe3.py`：7 个样本中 2 个由 fail 变为 pass，seed 结果完全复制）：

```
7 samples x 3 identical seeds: n 21 fatal [] CI 0.095 claims ['task_success']
7 samples x 1 seed           : n 7 CI 0.0 claims [] mcnemar p 0.5
```

同样的 2/7 改进，按独立样本计 McNemar p=0.5，门禁却给出"宣称提升"。这与门禁"禁止以单次波动宣称提升"的设计目标直接冲突。`probe2.py gate_pseudo` 从回归方向演示了同一个问题：CI 下界从 -0.714 收窄到 -0.476。

**建议：**
- 按 sample_id 做聚类 bootstrap（以 sample 为重采样单元，同一 sample 的多个 seed 一起抽取），或者先在 seed 上求平均，再做配对检验。
- `min_paired_samples` 按不同的 sample_id 计数。

### IR-008 [medium] 全成功比例的 bootstrap CI 宽度为零（统计）

**位置：** `benchmark/stats.py:23-30`；`docs/reports/benchmark.md`，例如 "graph 1.000 [1.000, 1.000]"。

**描述：** 百分位 bootstrap 在样本全为 1 时，任何重采样的均值都是 1，所以 CI 退化为一个点。把它标作"95% CI"会误导读者。合理的区间是：72 条独立记录时 Clopper-Pearson 下界约为 0.950；按 24 个独立样本计约为 0.858（0.025^(1/24)）。

**建议：** 二元比例改用 Wilson 或 Clopper-Pearson 区间，并按 sample 聚类；n 很小或比例在边界时明确标注。

### IR-009 [medium] 泄漏审计有多项检查形同虚设（泄漏审计）

**位置：** `benchmark/audit.py:16, 46-64, 90-93`；`benchmark/datasets.py:8-10, 28-36, 48-55`；`api/app.py:190-192`。

**描述与证据**（inline 命令输出）：
1. **模板重叠检查是重言式。** 它比较的是 `template_id`，而 ID 由拆分名加前缀生成（`dev-t0`、`test-t0`），所以永远不会重叠。`stress` 模板的文本与 `test-t0` **完全相同**（`True`），但审计无法发现。文本上 dev 和 test 确实不同（最大 Jaccard 0.032），所以作者的实质结论成立，只是这项检查本身起不到作用。
2. **calibration 的城市是 dev 城市的子集**（`True`），而 `datasets.py` 的 docstring 写的是 "Splits use disjoint destination cities"。审计只检查 test 与其他拆分之间的重叠。
3. **`FAULT_KEYS` 不包含 `scenario_id`。** samples.jsonl 中的 `scenario_id` 直接就是故障类型（`wrong_fact_persistent`、`tool_error_persistent` 等）。`/api/datasets/{split}/samples` 的注释写着 "no fault plans"，实际却原样返回了 scenario_id。此外，trace 的 attributes 带有 `sample_id` 和 `split`，task_id 中也嵌入了 sample_id，借助 samples.jsonl 就能反查出故障类型。当前的归因代码没有这样做，但审计没有覆盖这条间接路径。
4. **导入审计只做词法匹配**，而且只检查 attribution 包。在被审计目录中写 `from ..benchmark.runner import run_benchmark`（它会传递导入 GroundTruthStore）**没有被报告**。

**建议：**
- 按模板文本（去掉占位符后）比较重叠。
- 把 `scenario_id` 列入敏感键，或者在样本文件中改用不透明的场景 ID。
- 导入审计改为基于 import 图的传递闭包检查，或者在运行时隔离（例如在子进程中禁止导入）。
- 修正 docstring。

### IR-010 [medium] test 与 dev 只在归因无关的维度上不同（拆分独立性）

**位置：** `benchmark/datasets.py:100-120, 144-157`。

**描述：** dev 和 test 共用同一张 `FAULT_PLANS` 表：同样的目标 agent、同样的目标工具、同样的注入方式。拆分只在城市、模板、出发地上不同，而归因算法对这些维度完全不敏感。因此 test 集上 Top-1 = 1.000 本质上是在另一批城市上把 dev 重放了一遍，不能称为独立的泛化证据。stress 集是唯一换了注入点的拆分，但它沿用了 test 的模板和城市。作者在 benchmark.md 第 1 节第 1 点部分承认了这一点（"故障机制相同"），但"独立测试集"这个用词仍然偏强。

**建议：**
- test 集应保留 dev 未出现过的注入点或组合，例如把 dev 与 stress 的注入点轮换。
- 或者把 test 改称"同分布复测集"。

### IR-011 [medium] 传播抑制只看可达性，独立的根被标为 propagated（算法）

**位置：** `attribution/methods.py:258-265`。

**描述：** 只要依赖图中存在任何一个异常祖先，候选就会被标为 `propagated`，分数乘以 0.2。代码不判断这个祖先能否解释当前的异常，例如异常类型是否相容、错误值是否真的流到了这里。在多根因场景中，一个真正独立的注入点，只要恰好位于另一个异常的数据下游，就会被降权，UI 上也会被标成"传播症状"。

**证据**（`probe1.py multi_prop`：corrupt_message 发生在 researcher→budget 消息上，同时独立注入 budget 的 invalid_args）：

```
1 send:budget_request 1.067  corrupt_message ['wrong_value_origin:...']
2 calc_budget 0.18 propagated invalid_args ['error:ToolArgumentError']
```

这个例子中 Top-1 和 recall@3 都没有受影响（只有两个候选），但标签在语义上是错的。候选更多时，它可能被挤出 top-3。

**建议：** 只有当祖先异常能"解释"当前异常时才判定为 propagated，例如：错误值的血缘到达了该 span，或者错误类型属于可传播的一类（父 agent 的错误由子错误解释）。ToolArgumentError 这类注入在调用点的错误不应被上游的错误值解释。

### IR-012 [low] 评分定义偏宽松（评分定义）

**位置：** `benchmark/scoring.py:23-55`。

**描述：**
- 计算 rank 和 Top-k 时不看 verdict。verdict 为 `unknown` 但有候选时，可以拿到 Top-1 满分；而 FP 只在 verdict=="fault" 时计数。
- 任意一个注入 span 命中都算命中，包括 persistent 故障的后续 occurrence。
- 多根因时 Top-1 的定义是"任一根命中"。
- `agent_top1` 用的是 `root_span_id`，`top1` 用的是全部 injected ids，两者口径不一致。

**证据**（`probe1.py lenient`）：把 verdict 强行改为 unknown 后，结果仍是 `top1: True, rr: 1.0`。不过我也检查了宽松定义在当前数据上是否造成了虚高：`probe4.py` 显示 test 集 24/24、stress 集 17/17 的 Top-1 都命中 `root_span_id`，**当前数据上没有虚高**，所以这是一个潜在问题。

**建议：** Top-k 只对 verdict==fault 计分，或者同时报告"verdict 正确且 Top-1"；把严格的"命中 root_span_id"作为主指标。

### IR-013 [medium] 取消路径上真值不落库、状态泄漏（异常与取消处理）

**位置：** `runtime/runner.py:91-93, 114-116`；`telemetry/core.py:177, 253-256`。

**描述：** 发生 `CancelledError` 时，异常被重新抛出。`finish_trace` 在 finally 中会执行，但 `tel.forget_trace` 和 `interceptor.finalize`（写入真值）位于 try/finally 之外，不会执行。另外，`Telemetry._deps` 从来没有被清理过（长时间运行的服务会内存增长）。

**证据**（`probe2.py cancel`）：

```
trace status cancelled error cancelled
injector applied {'t': ['9e70d694917f7749']} | GT rows persisted: []
telemetry state leaked: seq has trace True | open dict has trace True
```

span 层面的处理是正确的（`Cancelled` 被逐层记录）。

**为什么重要：** 被取消的基准或 API 运行会留下"注入了故障、但真值为空"的 trace。之后如果拿去评分，这些 trace 会被当作干净样本，从而污染 FP 统计。

**建议：** 把 `forget_trace` 和 `finalize` 移进外层的 finally；在 `forget_trace` 中同时清理 `_deps`。

### IR-014 [low] 持久化错误被静默吞掉（错误吞没）

**位置：** `telemetry/core.py:394-400`；`storage/store.py:97-109`。

**描述：** `StoreSpanProcessor.on_end` 把异常追加到 `self.failures`，但全库没有任何地方读取这个列表（grep 确认），span 丢失时完全静默。`insert_span` 把所有 `IntegrityError`（包括外键违规、event_id 冲突）都计为 `duplicate_span_exports`，会掩盖真正的写入错误。

**建议：** 在 run 结束时检查 `failures`，非空就把 trace 标为异常；区分主键冲突和其他完整性错误。

### IR-015 [medium] API 无认证，Docker 对外暴露（安全）

**位置：** `api/app.py`（全部路由）；`docker-compose.yml:27-28`（`"8000:8000"`）；`Dockerfile:25`（`--host 0.0.0.0`）；`docs/reports/final_review.md` 已知限制 6。

**描述：**
- 所有端点都没有认证。
- compose 的 `"8000:8000"` 会绑定宿主机的所有网卡。final_review 写的是"默认只监听 127.0.0.1（Docker 映射 8000 端口，仅适合本地使用）"，这只对 CLI 默认参数成立，对 Docker 部署不成立。
- 未认证的调用方可以做到：
  - 用已配置的 DeepSeek key 发起**付费**运行（`POST /api/runs`、`POST /api/benchmarks`，其中 `seeds` 列表没有长度上限，后台任务也没有并发限制）；
  - 读取故障真值（`/ground-truth`）；
  - 通过 `/v1/traces` 向**已存在的** trace 注入任意 span（包括 `mao.*` 属性和 error 状态），从而改变后续的归因与评测结果（OTLP 请求体也没有大小限制）。
- 路径穿越防护是正确的；没有发现 SQL 注入（全部使用 SQLAlchemy Core 参数化查询）。

**建议：**
- compose 改为 `"127.0.0.1:8000:8000"`。
- 为写操作和付费 provider 加 token。
- 限制 seeds 数量和并发任务数。
- OTLP 拒绝写入非 `external` 来源的 trace，并设置请求体大小上限。

### IR-016 [low] 幂等键不校验请求内容；hold_id 会冲突（副作用 / 幂等）

**位置：** `tools/executor.py:259-274`；`runtime/orchestrator.py:190-193`。

**证据**（inline 复现）：同一个键、不同的 nights/travelers，第二次调用返回第一次的结果，并带 `deduplicated: True`：

```
{'hold_id': 'hold--1:h-kyoto-3', ..., 'nights': 3, 'travelers': 2, 'deduplicated': False}
{'hold_id': 'hold--1:h-kyoto-3', ..., 'nights': 3, 'travelers': 2, 'deduplicated': True}   # 请求的是 6 晚 / 4 人
```

`hold_id = key[-12:]`：benchmark 中 seed 相同、酒店相同的不同任务（task_id 以 `:s1` 结尾），会得到相同的 hold_id。

**建议：** 键冲突且请求内容不同时报错（这是标准的幂等语义）；hold_id 改用键的完整哈希。

### IR-017 [low] D-004 回归测试没有覆盖实际出问题的代码路径（测试）

**位置：** `tests/unit/test_isolation.py:32-45`；`defects.md` D-004。

**描述：** D-004 的修复位于 `benchmark/runner.py` 和 `api/app.py`，而它引用的回归测试直接调用 `run_task`，`TaskInput` 用的是默认的 `scenario_id="custom"`，根本没有经过 runner。另外，grep 的关键词是 "fault/inject"，像 `wrong_fact`、`corrupt_message`、`tool_timeout_persistent` 这样的场景名本来就不会被匹配到。

**证据（变异测试，仅在副本中）：** 把 runner 恢复为 `scenario_id=s["scenario_id"]` 后，`test_isolation.py` 全部通过。只有 `test_api_otlp.py:41` 对 **API** 路径的断言失败。所有报告数字都来自 runner 路径，而这条路径没有回归保护。

**建议：** 用小规模 `limit` 跑一次 `run_benchmark`，断言 trace 的 scenario_id 和 attributes 中不含任何场景名或故障类型；grep 的词表改为从 `FAULT_PLANS` 和 `SCENARIOS` 动态生成。

### IR-018 [low] 评测规则与实现共享常量和假设（循环验证）

**位置：** `evaluation/engine.py:28-29, 264-296`；`runtime/orchestrator.py:40`；`attribution/methods.py:198-208`。

**描述：**
- `retry_policy` 的 `RETRYABLE_ERRORS`（包括确定性的 `ToolArgumentError`）和 `MAX_TOOL_ATTEMPTS=3` 是运行时实现的复制品，所以 retry_policy 在所有拆分上都是 1.000，这是由构造决定的。
- `duplicate_calls` 指标和归因的 `_duplicates` 使用完全相同的键 `(parent, op, hash(input))`。
- "瞬态 invalid_args"（用相同参数重试就成功）本身不现实，而它能成立又依赖 IR-002 的记录错误。
- `retry_policy` 判断"是否重试过"时，只要求同一父 span 下有任意一个更晚的同名调用。reviewer 并行发起的两个 verify_fact 可以互相充当对方的"重试"。

**建议：** 评测规则应独立于实现来定义（例如参数错误不应重试）；对 duplicate 的判定至少用不同的键或语义独立实现。

### IR-019 [low] 门禁的其他问题

**位置：** `benchmark/gate.py:84-94, 47-50`。

**描述：**
- cost 检查分别在两边过滤 None 后求和，样本没有配对。复现（`probe2.py cost_unpaired`）：每个样本的成本都相同，候选只是缺失了一半，就得到 `ratio 0.5 PASS`。
- 没有比较两次运行的 `gates_sha256`、`runtime_config`、`limit`。门禁使用的是比较时的 `gates.yaml`，而不是运行时记录的冻结版本。
- 延迟门禁基于单次运行的 wall-clock p95，对 CI 机器的抖动很敏感。

**建议：** cost 只在配对且两边都已知的样本上比较；不一致时作为 fatal 处理；延迟用多次运行，或者在 Mock 下只报告不判定。

### IR-020 [low] Judge 不检查 verdict 与 score 是否一致（suspected）

**位置：** `evaluation/judge.py:53-60`。

**描述：** 模型返回 `{"verdict":"pass","score":0.25}` 也会被接受；rubric 要求"所有条件都满足才 pass"。这一条只阅读了代码，没有复现。

**建议：** 当 verdict 与 score 的阈值不一致时，标为 inconclusive。

### IR-021 [low] 回放 payload 经过脱敏和截断（suspected）

**位置：** `utils.py:75-80`；`tools/executor.py:96-108`；`runtime/messaging.py:94`。

**描述：** span 的输入输出在保存时经过 `safe_payload`：键名敏感的字段会被替换为 `[REDACTED]`，超过 20k 字符会截断为 preview。录制回放会把这些处理过的值当作真实输出返回，反事实也会用它们做哈希比较。当前数据集中没有触发这种情况，未复现。

**建议：** 回放所需的原始输出另行加密存储；或者在 payload 被截断或脱敏时，把该调用标为不可回放。

---

## 3. 对作者自述（docs/reports）的总体评价

**作者做得诚实的地方：**
- Mock 和真实模型分开报告；
- 标明了 provisional 状态，人工标注为 0；
- 承认 stress 集上无症状故障的命中率为 0/12；
- 承认"按记录计的 CI 偏乐观"；
- 承认反事实没有带来可测增益；
- 承认 stress 集上相对基线不显著。

**需要更正或加强的地方：**
1. "反事实验证"（README、UI）：见 IR-001，"resolves"不构成根因证据。
2. "v0.5 标签隔离：通过"：只在字面层面成立；行为层面存在强标记，见 IR-005。审计中有若干检查是重言式，见 IR-009。
3. "test 与 dev 互斥（泄漏审计通过）"、"独立测试集"：见 IR-009（第 1 点）和 IR-010。
4. "Top-1 1.000 [1.000, 1.000]"这类零宽 CI，以及基于伪重复记录的 McNemar p 值：见 IR-006、IR-007、IR-008。门禁本身同样按记录计数（IR-007），这一点报告没有披露。
5. "termination 1.000"：这个指标对迭代失控不敏感，见 IR-003。
6. "API……默认只监听 127.0.0.1"：Docker 部署下不成立，见 IR-015。
7. "干净样本误报 0%"：只在 days≥2 的数据分布下成立，见 IR-004。
