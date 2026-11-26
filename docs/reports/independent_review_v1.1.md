# 独立代码审查报告：multi-agent-observability v1.1

- 审查对象：只读检出 `scratchpad/review-v1.1`，HEAD `bedc180`；冻结 tag `v1.1-freeze` = `ba05b39`
- 审查者：第二位独立 reviewer（R2）。没有参与这份代码的编写，也没有参与 v1.0 审查。
- 日期：2026-11-26

## 0. 范围、方法与未能检查的内容

### 0.1 读过的代码
逐行阅读：`attribution/{semantic,baselines,llm_attr,methods(前 120 行)}.py`、`scenarios/{base,travel,rag,code,data,approval}.py`、`fault_injection/{operators,injector}.py`、`benchmark/{datasets_v2,datasets_v2_eval,runner_v2,audit_v2,gate,stats,scoring}.py`、`experiments/{report_v11,run_v11}.py`、`experiments/gates_v2.yaml`、`tests/integration/test_v11.py`。
按 diff 阅读（`git diff v1.0 v1.1-freeze`）：`tools/executor.py`、`runtime/{llm,messaging,runner,orchestrator}.py`、`evaluation/{engine,judge}.py`、`replay/engine.py`、`telemetry/core.py`、`storage/store.py`、`api/app.py`（auth、OTLP、v2 数据集端点）、`cli.py`、`docker-compose.yml`、`Dockerfile`、`.env.example`。

### 0.2 运行过的内容（全部只用 Mock provider，没有调用任何外部或付费 API）
- 用 `git archive HEAD` 把检出导出到 `reviewer2_tmp/copy`（另导出一份 `reviewer2_tmp/mut/m` 用于变异测试），检出目录本身没有改动。
  - 包路径核实：`PYTHONPATH=<copy>\src;<copy>` 下 `agent_observability.__file__` 指向副本。
  - 测试结果：`pytest -q -p no:cacheprovider` → **145 passed, 1 skipped, 3 deselected**。
- **副作用说明（需要处理）**：第一次跑测试时 PYTHONPATH 写成了 POSIX 路径，没有生效，导入的是 `E:\AI\multi-agent-observability\src`（editable install）。那次运行在主项目目录写入了 3 个文件：`E:\AI\multi-agent-observability\experiments\runs\bm-20261126T144806-a97866.json`、`bm2-20261126T144859-01835b.json`、`bm-20261126T144908-5e023e.json`（分别来自 e2e/runner/jobs 测试的小规模运行）。我没有删除它们，请所有者自行清理。除此之外没有写入主项目，测试使用 tmp 数据库。
- 探针脚本（放在 `reviewer2_tmp/probes/`）：
  - `audit_cmp.py`：对比冻结前和冻结后的实体泄漏审计规则。
  - `run_subset.py`：eval2 每个工作流取前 20 个任务（共 100 个），在隔离数据库中跑 `run_v2`（C0，带 CF）。结果与开发者的 C0 运行**逐任务一致**（0 处差异，见下文）。
  - `analyze_c0.py` / `analyze_sub.py`：分层统计；统计语义方法相对 graph 的胜出来自哪些信号。
  - `paraphrase_fp.py`：换成一个输出**正确**但措辞不同的模型，测干净任务上的误报。
  - `ir004.py`、`ir004_011.py`、`ir011_orig.py`：复现 IR-004、IR-011 的原始场景，检查对应回归测试是否真的覆盖了它们。
  - `llm_visibility.py`：注入的错误值有多少能出现在 LLM 基线的输入渲染里。
  - `mutate.sh`：在 `mut` 副本中逐一回退修复，再跑对应测试，跑完恢复原文件。
- 只读 git：`git log/show/diff/grep`、`git log -S`。

### 0.3 额外参考（不属于被审 commit）
开发者工作目录 `E:\AI\multi-agent-observability` 里有**未提交**的正式运行结果：`experiments/runs/bm2-20261126T143110-bc1902.json`（C0，500 个任务，含 LLM 基线）、`bm2-…143452-4f9490.json`（C1）、`bm2-…143921-8ac332.json`（C2）和 `docs/reports/statistics_v1.1.md`。我只读打开过这些文件，用来核对数字和时间线。文件时间戳由文件系统给出，不具备证明力。

### 0.4 未能检查的内容
- 前端、Docker/PostgreSQL 部署、Playwright/Ollama/Jaeger 相关测试（被 deselect，或需要外部服务）。
- C2（DeepSeek 运行时）和 LLM 归因基线：禁止调用付费 API。我只读了开发者的结果文件，没有复现。
- 作者在写 `report_v11.py` 之前是否看过 eval2 的结果：git 无法证明；文件时间戳只能作为旁证，见 R2-007。
- `comparison_v1.0_v1.1.md`、`regression_tests_v1.1.md` 被 resolution 文档引用，但不在 commit `bedc180` 中，无法核对。

---

## 1. IR-001..IR-021 逐项复核

"变异"一列：在副本中回退修复后，对应回归测试的结果（FAIL 表示测试能抓到回退，是有效的回归保护）。

| ID | 结论 | 变异 | 说明 |
|---|---|---|---|
| IR-001 | **部分修复** | FAIL（有效） | 机制本身是对的：`counterfactual(environment=)` 会对持久故障重新挂载注入器。但 dev2/cal2/eval2 的 `faults.jsonl` 中**没有一个 persistent 故障**（`grep -c '"persistent": true'` → 0/0/0），所以 `runner_v2.py:110-111` 的 `env_factory` 恒为 None，基准里的 CF 仍然等于"移除注入"。C0 中 `semantic_graph+cf − semantic_graph = +0.000`（R2-003）。 |
| IR-002 | 已修复 | FAIL（有效） | `executor.py:279` 改为 `dict(args)`。 |
| IR-003 | 已修复 | FAIL（有效） | 迭代数改为从 checkpoint 事件观测。 |
| IR-004 | 代码已修复，**回归测试无效** | **PASS**（测试抓不到） | 用 v1.0 的场景（1 天 Kyoto，购物+文化，预算 100）：修复后 calc_budget 只调用 1 次，两种方法都判 no_fault；回退后调用 2 次，两种方法都判 fault。但 `test_ir004` 用的请求里有付费景点（价格 12、33），回退后测试仍然通过（R2-010）。 |
| IR-005 | 部分处理（作者已承认残余） | — | C0 中错误 span 仍然全部来自注入。C1 的噪声只作用于工具调用的第 1 次尝试，不会作用于 LLM 和消息。C1 中被噪声命中的 22/145 个干净任务，被**所有方法**判为 fault（15.2%）（R2-018）。 |
| IR-006 | **未修复** | — | H3 仍然拿主方法和"信号集结构性不同"的基线比较。新增的 dep_backtrack 和 error_propagation 仍然只看 error 和事件，没有加入"同信号集"基线。duplicate_call 占总体 71/305，earliest_error 在这一类上只有 0.10（R2-005）。 |
| IR-007 | 已修复 | 测试有效（逻辑核对） | `_per_task` 先在 seed 上求平均，再以任务为单位计数。 |
| IR-008 | 已修复 | — | 比例改用 Wilson 区间；MRR 和差值仍用 bootstrap，这是合理的。 |
| IR-009 | 部分修复 | — | audit_v2 的检查项确实更实在。但冻结后被改宽松，注释也与实现不符（R2-008）；code 工作流的需求短语 `REQ_PHRASES` 在各拆分间共享，模板文本检查没有覆盖到（R2-021）。 |
| IR-010 | 部分修复 | — | (类型, agent, 目标, 算子) 元组确实不相交，但有 8/31 个 eval 机制与 dev 的注入点完全相同，只是算子不同；而语义方法的检测本身与算子无关（R2-021）。 |
| IR-011 | **部分修复** | **PASS**（测试抓不到） | 只放过了"上游是错误或重复"的情况。v1.0 的原始用例（上游 corrupt_message + 下游独立的 invalid_args）在 semantic_graph 中仍被标为 propagated，得分 0.18（R2-011）。回归测试中的错误 span 根本不是目标 span 的祖先，属于空测（R2-010）。 |
| IR-012 | 已修复 | 逻辑核对 | 严格计分。多根因时 Top-1 仍是"任一根命中"，已经有文档说明。 |
| IR-013 | 已修复 | FAIL（有效） | `finalize` 已移入 finally。 |
| IR-014 | 部分修复 | — | 主键判定已经改正。但 `failures` 是全局、无上限的列表，trace 本身没有被标记为异常，错误路径也没有测试（作者已承认）。 |
| IR-015 | 部分修复 | 测试有效 | token 是**可选的，默认关闭**（`.env.example:28`、`docker-compose.yml:27` 中都为空）。OTLP 请求体没有大小上限，仍可往已有 trace 写入 span；`seeds` 数量没有上限（R2-015）。 |
| IR-016 | 部分修复 | 测试有效（place_hold） | 新增的 `send_notification` 只比较 recipient：同一个键配上不同的 message，会被静默去重（R2-014）。 |
| IR-017 | **部分修复** | 2 个变异中 1 个 PASS | 把 `plan["faults"]` 写进 trace 属性，测试能抓到。但把 `fault_classes`（如 `fact_tampering`）写进 scenario_id，或者把 `wrong_fact/search_docs` 这类机制标签写进属性，测试**都能通过**：标记词表仍然是字面量（R2-010）。 |
| IR-018 | **基本未修复** | 测试有效（仅限新规则） | `retry_policy` 仍按 (parent, operation) 分组，同一 agent 的不同调用会互相充当"重试"；`run_len` 把之前成功的不同调用也计入次数；`duplicate_calls` 指标与归因的 duplicate 信号仍用同一个键（`engine.py` 的 duplicate_calls 与 `semantic.py:222`）（R2-013）。 |
| IR-019 | **部分修复** | 测试有效（只测了合成的顶层字段） | cost 配对已经修好。但 v2 运行不写顶层 `gates_sha256`（只写在 `config.frozen.gates_v2_sha256` 下），而 `gate.py:68` 只读顶层字段，所以对 v2 运行的 hash 校验从不触发；不传 `--gates` 时也不校验（R2-009）。 |
| IR-020 | 已修复 | 测试有效 | — |
| IR-021 | 部分修复 | FAIL（有效） | 截断的记录已经正确处理。被脱敏的字段（`[REDACTED]`，以及字符串中被替换掉的邮箱）仍被当作真实输出回放（R2-016）。 |

---

## 2. 新发现汇总

| ID | 严重性 | 类别 | 一句话 | 位置 |
|---|---|---|---|---|
| R2-001 | high | 标签泄漏（oracle） | 语义事实检查用的 canonical lookup 与工具读的是同一份内存数据，对 wrong_fact 等于"与未注入输出做 diff" | `attribution/semantic.py:64-78`；`scenarios/rag.py:83-85`、`data.py:92-93`、`travel.py:177-182`、`approval.py:76-78` |
| R2-002 | high | 循环验证 | 覆盖率（omission）的参照就是 mock 模型自己的解析器；未落地数字检查（ungrounded）预设模型只会照抄数字；换成正确但措辞不同的模型，干净任务误报 16/38 | `scenarios/travel.py:185-198`（调用 `providers.mock.parse_request`）、`rag.py:211-216`、`code.py:475-481`、`data.py:220-226`、`approval.py:186-194`；`semantic.py:92-111`；`scenarios/base.py:155-163` |
| R2-003 | high | 方法有效性（IR-001 失效） | 所有 v2 拆分都没有 persistent 故障，CF 环境从不挂载，CF 仍等于移除注入；+cf 与基础方法的增益恒为 0 | `datasets/v2/*/faults.jsonl`；`benchmark/runner_v2.py:59-74,110-111` |
| R2-004 | medium | 循环验证 | 重算校验直接调用工具自身的实现（`reference_total`）；hop 一致性检查在构造上只有注入才能触发；`-no_semantic` 消融仍然保留 hop 检查 | `scenarios/code.py:484-498` 与 `325-330`；`semantic.py:131-149,159-160` |
| R2-005 | medium | 基线公平性 | H3 的基线没有 duplicate 信号和值信号（IR-006 依旧）；没有"同信号集"基线 | `attribution/baselines.py:13-22`；`experiments/report_v11.py:23,158` |
| R2-006 | medium | LLM 基线公平性 | 每个 span 的输出被截断到 260 字符，LLM 也拿不到 canonical 数据源；可替换类注入值中有 5/20 在提示里不可见 | `attribution/llm_attr.py:125-150` |
| R2-007 | medium | 冻结完整性 | 分析代码在冻结后提交，而且按工作目录时间戳，提交时 C0/C1 结果已经存在；"eval2 生成代码在冻结后编写"在 70 秒间隔内不可信；mock 解析器的同义词在冻结前就覆盖了只出现在 eval2 中的措辞 | `experiments/report_v11.py`（`8548716`）；`benchmark/datasets_v2_eval.py`、`experiments/run_v11.py`（`9eb308d`）；`scenarios/rag.py:23-30` |
| R2-008 | medium | 冻结后改审计 | 实体泄漏检查在冻结后从"不区分大小写的子串"改成"区分大小写的子串"，注释却写着 whole word；原规则命中 33 条，新规则 0 条 | `benchmark/audit_v2.py:115` |
| R2-009 | medium | 门禁 | v2 运行没有顶层 `gates_sha256`，hash 校验恒不触发；字段缺失或不传 `--gates` 时也被静默跳过 | `benchmark/gate.py:67-70`；`runner_v2.py:144-148`；`cli.py:118-120` |
| R2-010 | medium | 测试 | IR-004、IR-011、IR-017 的回归测试在修复被回退或泄漏被重新引入后仍然通过 | `tests/integration/test_v11.py:98-103, 183-191, 217-224` |
| R2-011 | medium | 算法 | 只要上游有任何"值异常"祖先，下游独立的 ToolArgumentError 或 503 仍被抑制为 propagated（v1.0 IR-011 原例未修复） | `attribution/semantic.py:246-255` |
| R2-012 | medium | 总体定义 / 混杂 | 非 normal 类任务（missing/unknown/conflict）只出现在 clean 层（52/145），FP 有一部分是在短路 trace 上测的；请求文本本身就暴露了分层 | `benchmark/datasets_v2.py:239-241, 251-253` |
| R2-013 | low | 循环验证 / 评测正确性 | retry_policy 的分组和计数仍有缺陷；duplicate 指标与归因信号共用同一个键（IR-018） | `evaluation/engine.py:285-307`；`semantic.py:220-226` |
| R2-014 | low | 幂等 | send_notification 只比较 recipient | `tools/executor.py:316-332` |
| R2-015 | low | 安全 | 认证默认关闭；OTLP 无大小上限，可写入已有 trace；seeds 无上限 | `config.py:79`、`docker-compose.yml:27`、`.env.example:28`、`api/app.py:91, 216-222, 452-463` |
| R2-016 | low | 回放保真 | 被脱敏的值仍被回放 | `utils.py:63-71`；`tools/executor.py:139,152` |
| R2-017 | low | 错误吞没 | 持久化失败只计数，不标记 trace；列表全局且无上限 | `telemetry/core.py:403-409` |
| R2-018 | low | 稳健性条件设计 | 噪声只作用于工具的第 1 次尝试；没有任何方法尝试区分噪声；`llm_pass` 用全部 GT 行计分，包括噪声 | `tools/executor.py:39-50`；`runner_v2.py:173` |
| R2-019 | low（潜在） | 间接标签泄漏 | 只有含故障的任务才会在同一个 store 里留下 twin trace（task_id 相同，属性 `twin: true`） | `benchmark/runner_v2.py:97-105` |
| R2-020 | low（suspected） | 注入伪影 | swap_string 找不到替换值时把字符串倒序；model_error 会用 `json.dumps` 重新序列化 LLM 文本，真实模型下会留下格式标记，带代码块包裹时注入会静默不生效 | `fault_injection/operators.py:87-88`；`injector.py:333-342` |
| R2-021 | low | 拆分独立性 | 8/31 个 eval 机制与 dev 的注入点相同；`REQ_PHRASES` 跨拆分共享；eval 新模板的措辞早已在 mock 解析器的同义词表里 | `datasets_v2_eval.py:35-93`；`datasets_v2.py:131-136` |
| R2-022 | low | 循环验证（评测） | rag/data 的期望答案由 mock 解析器生成，所以 Mock 下的 task_success 是自证的；C2 下解读不同但正确的回答会被判失败 | `benchmark/datasets_v2.py:180, 217-219` |

---

## 3. 详细发现

### R2-001 [high] canonical lookup 就是工具的数据源：fact_check 对 wrong_fact 是 oracle（标签泄漏）

**位置：** `semantic.py:64-78`（`fact_check`：对每个 span 输出中带 `id` 的记录调用 `spec.lookup(id)`，逐字段比较）。lookup 的实现：`rag.lookup = kb()["docs"] / kb()["companies"]`，而 `search_docs` 返回的正是 `dict(d) for d in kb()["docs"]`；`data.lookup = table().get`，而 `load_rows` 返回 `dict(r) for r in table()`；travel 的 lookup 是 `verify_fact`，同样读 `load_catalog()`。

**描述：** 在这个合成世界里，"可信校验源"和"工具读的数据"是同一个对象。只要工具输出与 lookup 不一致，原因就只能是 `after_tool` 的 wrong_fact 注入。所以这个信号等价于"与未注入的输出做 diff"，等于直接拿到了标签。真实系统中，工具和校验通常读同一个数据库，两者不会互相矛盾；能被发现的错误来自其他地方（过期缓存、上游 API 漂移等），而这些情况在基准中不存在。

**证据：**
- C0（开发者的运行；我的 100 任务子集逐任务一致）在 fact_tampering 类上：`semantic_graph` 1.00，`-no_semantic` 0.46，graph 0.43，earliest_error 0.21。
- `analyze_sub.py`：语义方法相对 graph 的 14 次独赢中，3 次的胜出信号就是 `wrong_value:*`（另外 11 次见 R2-002、R2-004）。
- 干净任务上 fact_mismatch 的发现数为 0（FP 0/145），这在构造上必然成立。

**影响：** 对事实篡改类的增益（H1/H3/H4），以及"语义组件有贡献"（H5）的一部分，是由构造决定的，不能推广到真实系统。

**建议：** 让校验源与工具数据源独立，并带上各自的噪声或过期，例如校验 KB 在干净条件下有 x% 的条目与工具数据不一致；或者把"有完美可信校验源"作为单独的条件报告；在报告中明确写出"lookup ≡ 工具数据源"。

### R2-002 [high] 覆盖率和未落地数字检查的参照就是 mock 模型（循环验证）

**位置：**
- `travel.py:185-198`：`coverage` 调用 `providers.mock.parse_request`。`MockProvider.complete` 处理 `parse_request` 用的正是这个函数（`providers/mock.py:111-112`）。
- rag、code、data、approval 的 `coverage` 都调用本模块的 `parse_question` / `parse_requirements` / `parse_request`，而这些函数同时就是 `mock_plan` / `mock_spec` / `mock_parse` 的实现。
- `semantic.py:92-111`（ungrounded）与 `base.py:155-163`（`grounded`）：mock 的报告和 note 生成器只会原样复制输入中的数字。

**描述：** 在 Mock 运行时下，extraction 的输出 = parser(request)，而 coverage 检查的是 diff(parser(request), 输出)。这个差异非空，当且仅当 model_error 注入改动了这个输出。干净任务的 FP 为 0 是构造使然，与方法好坏无关。ungrounded 检查同样如此：mock 从不做推导计算，所以任何"不在输入里的数字"都只能来自 text_number 或 scale_number 注入。此外，`corrupt_text_number` 跳过 ≤12 的数字，`grounded` 豁免 ≤12 的整数，两边共用同一个阈值 12。

**证据**（`paraphrase_fp.py`）：在 eval2 中选取 clean 且 normal 的 approval 和 data 任务，只做一处改动：模型在 note 或报告末尾追加一句**正确**的推导数字（"剩余 X"/"约每月 Y"）。

```
mock       clean normal approval+data tasks: 38, semantic_graph verdict=fault: 0
paraphrase clean normal approval+data tasks: 38, semantic_graph verdict=fault: 16
example eval2-data-030 task_success pass top llm:data_report ['ungrounded:number']
```

task_success 仍然是 pass，但语义方法判了 fault。在语义方法的 14 次独赢中，有 7 次来自 ungrounded 或 omission。

**影响：** C0 中 model_generation_error（0.67 对 0.18）和 constraint_omission（0.50 对 0.20）的增益，以及 H2 的 FP=0%，都依赖"模型与校验器出自同一份代码"。C2 中 clean 只有约 25 个任务（0.0% [0, 13.8]），不足以排除这个风险。

**建议：** coverage 的参照应当与模型实现无关，例如由数据集生成器直接写出结构化约束，或者用人工标注；ungrounded 应允许常见的推导（差、商、均值），或者只检查"声称照抄"的字段。另外要用一个改写式的 mock 跑一次 FP 稳健性条件。

### R2-003 [high] v2 中没有 persistent 故障，IR-001 的修复在基准中从未生效

**证据：** `grep -c '"persistent": true' datasets/v2/{dev2,cal2,eval2}/faults.jsonl` 的结果是 0/0/0。`runner_v2.py:110-111`：`persistent = [s for s in specs if s.persistent]`，恒为空，所以 `env_factory=None`。于是 `semantic_with_cf` 中每次重执行都没有注入器：wrong_fact 或 model_error 重新执行后必然得到正确值，"resolved"仍然只会出现在注入点上，与 v1.0 的 IR-001 一样。开发者 C0 统计中 `semantic_graph+cf − semantic_graph = +0.000 [+0.000, +0.000]`，CF 带来的增益为 0。

**影响：** H5 中关于 "+cf" 的结论没有信息量。resolution 文档说 IR-001"已修复"，但在基准层面这一修复是空转的。

**建议：** eval 中加入一定比例的 persistent 故障；或者在报告中写明"CF 只在瞬时故障假设下有效，基准不含持久故障"。

### R2-004 [medium] 重算校验与 hop 一致性检查在构造上就是注入检测器

- `code.validate`（`code.py:484-498`）用 `reference_total` 重算测试用例的期望值，而 `make_tests` 工具（`code.py:325-330`）就是用同一个函数生成这些期望值的。所以不一致只可能来自 wrong_fact 注入。
- `hop_checks`（`semantic.py:131-149`）比较"agent 声明的输出"和"它发出的消息 payload"。各场景都遵守"先 set_output 同一个对象，再 send"的约定（`base.py:33-34`），所以只有 `before_send` 注入能制造差异。这是对注入点的精确 diff。
- `-no_semantic` 消融关闭的是 `cfg.semantic`，hop 检查挂在 `cfg.lineage` 下（`semantic.py:159-160`），因此仍然保留。C0 中 message_corruption 类在 `-no_semantic` 下仍有 0.95，消融的命名会误导读者对"语义组件贡献"的理解。

**建议：** 在报告中把这些信号标为"依赖插桩约定或同源重算"；单独报告"去掉所有同源 diff 信号"后的结果；hop 检查应当在干净运行中经受合法变换（字段重命名、聚合）的考验。

### R2-005 [medium] H3 仍在比较信号集不同的方法（IR-006 未修复）

**证据**（C0 按类别的 Top-1）：

| 类别 | n | earliest_error | graph | semantic |
|---|---|---|---|---|
| duplicate_call | 71 | 0.10 | 0.99 | 1.00 |
| fact_tampering | 28 | 0.21 | 0.43 | 1.00 |
| message_corruption | 21 | 0.14 | 0.14 | 0.95 |
| information_loss | 39 | 0.13 | 0.15 | 0.69 |
| model_generation_error | 39 | 0.08 | 0.10 | 0.67 |
| timeout / tool_error / invalid_args | 142 | 0.99 / 1.00 / 1.00 | — | — |

`baselines.py:1-22` 写明只使用 error/event 信号；没有基线拿到与主方法相同的 findings。

**影响：** H3"高于每个非 LLM 基线"所对应的显著性，主要说明的是"拥有更多信号"，不能说明"排序、图结构或抑制更好"。真正能说明问题的是消融（尤其 no_suppression 与主方法完全相同）。

**建议：** 加入"把 semantic findings 原样交给 earliest/last 排序"的基线，并把它作为 H3 的主比较对象。

### R2-006 [medium] LLM 基线信息不足

**位置：** `llm_attr.py:144-145`（每个 span 的输入截断到 180 字符、输出截断到 260 字符）；系统提示只给出 trace，没有 canonical KB 或目录。

**证据**（`llm_visibility.py`，100 任务子集中的已显现任务，可替换类注入共 20 次：offset、scale、swap）：有 **5/20** 个注入后的值不在 LLM 看到的渲染文本里（corrupt_message/swap_string 0/2，wrong_fact/offset_number 2/4，wrong_fact/swap_string 1/2）。即使值可见，LLM 也没有任何参照来判断它是错的，而主方法有 oracle lookup（R2-001）。

**影响：** H4（semantic > llm，+0.213）部分来自信息不对称。

**建议：** 给 LLM 提供同样的校验工具（function calling 调用 lookup），或者提供完整的相关字段；同时报告上下文长度和截断比例。

### R2-007 [medium] 冻结完整性：分析代码在冻结后编写，"eval2 在冻结后编写"无法成立

**git 时间线**（`git log --format='%h %ad'`）：
- `ba05b39` FREEZE 14:29:59，tag 14:30:01。
- `9eb308d` 14:31:09：新增 `datasets_v2_eval.py`（106 行，含 31 个新机制、9 个新模板）、`run_v11.py`（52 行）、audit_v2 改动，以及 eval2 的 500 个任务。距 tag 只有 **68 秒**。
- `8548716` 14:39:15：新增 `experiments/report_v11.py`（209 行：主分析总体 `_pop`、各假设族的组成、Holm、H2 判定），即正式分析代码。

**工作目录旁证**（未提交，时间戳来自文件系统）：C0 运行 `bm2-20261126T143110` 在 eval2 commit 之后 1 秒启动（git_sha `9eb308d`）；C1 运行 `bm2-…143452` 在 14:37:58 结束。也就是说，`report_v11.py` 是在 C0 和 C1 结果已经存在的情况下才提交的。另有冻结前 14:08–14:29 在 dev2 上的 6 次 `dev-explore` 和 3 次 `llm-dev` 运行，与"提示词在 dev2 上只修订过一次"的说法能否对上，无法核实。

**另一条旁证：** `rag.ATTR_WORDS` 在 `dd2325e`（12:48）中就已经包含 "workforce"、"chief executive"、"industry"。这些词在 dev2 和 cal2 的请求中出现 0 次，在 eval2 中分别出现 31、38、31 次。

**冻结后对指定目录的全部改动：**
- `benchmark/audit_v2.py:115`（1 行，见 R2-008）：不影响归因数字，影响的是"审计通过"这个结论。
- `benchmark/datasets_v2_eval.py`（新增）：这就是 eval2 本身。
- `attribution/`、`evaluation/`、`scenarios/`、`fault_injection/`、`experiments/*.yaml`：冻结后**没有改动**（`git diff v1.1-freeze HEAD --stat`）。
- 冻结后在指定目录之外的相关改动：`experiments/report_v11.py`、`run_v11.py`（分析与条件定义，例如 C2 子集的选取方式）、`api/app.py` 和 `cli.py`（v2 入口，不影响 C0/C1 数字）。

**影响：** 算法、阈值和 gates 确实在 eval2 之前就提交了，这一点成立。但"全部统计代码冻结"不成立；"eval2 生成代码在冻结后编写"在 68 秒内不可信，更可能是冻结前就写好、冻结后才提交。分析代码中可自由裁量的部分（主分析总体、方法族的组成）是在拿到结果后才落地的。

**建议：** 把分析脚本纳入冻结 commit；由第三方保管 eval 的生成种子或生成代码（例如事先只提交它的 hash）；预注册文档如实写明时间线。

### R2-008 [medium] 冻结后放宽实体泄漏审计，注释与实现不符

**证据**（`audit_cmp.py`）：

```
pre-freeze (case-insensitive substring) 33 [('dev2-code-001', ['Sales']), ...]
post-freeze (case-sensitive substring) 0 []
true whole-word case-insensitive 33 [...]
```

命中项是 eval2 部门名 "Sales" 与 dev2 中的 "sales tax"，属于误报，实质无害。但修复方式是把匹配改成区分大小写，并且没有加 `\b`，与注释 "whole word" 不符。这样一来，所有小写形式的泄漏都检测不到了。这次改动发生在冻结之后，作用是让审计通过。

**建议：** 使用 `\b…\b`，不区分大小写，外加带理由的例外清单；同时报告改动前的审计结果。

### R2-009 [medium] 对 v2 运行，门禁的 gates hash 校验恒不触发

**证据：** `runner_v2.py:144-148` 的 config 中没有 `gates_sha256`；`gate.py:68-69` 的条件是 `if expected_gates_hash and gh and gh != expected_gates_hash`。

```
v2-shaped runs, both produced under OTHER gate hashes than expected -> fatal = [] passed = True
```

不传 `--gates` 时（`cli.py:118-120`），`expected_gates_hash=None`，同样不校验。provider、mock、runtime_config 也都没有比较。

**建议：** 缺失 hash 时按 fatal 处理；从 `config.frozen` 中读取 hash；比较 runtime_config 和 provider。

### R2-010 [medium] 三个回归测试是空测或覆盖不全

在 `mut` 副本中执行 `probes/mutate.sh`：

```
[IR004]  1 passed   # 回退 orchestrator.py:308 的付费景点条件后仍通过（测试请求里有价格 12/33 的付费景点）
[IR011]  1 passed   # 把 propagated 改回 bool(anc) 后仍通过（错误 span 不是 llm:plan_summary 的祖先）
[IR017c] 1 passed   # scenario_id = "dataset:dev2:" + "/".join(fault_classes)
[IR017d] 1 passed   # attributes 加入 'wrong_fact/search_docs' 一类机制标签
[IR002/003/013/021/001] FAILED   # 这些测试有效
```

辅助核实（`ir004_011.py`）：

```
IR-004 test request: ... calc_budget calls 2 | attractions [0, 0, 12, 12, 0, 33]
IR-011 test: ... error span is ancestor of llm:plan_summary: False
```

**建议：**
- IR-004：使用全免费景点的请求（例如 1 天 Kyoto，购物+文化，预算 100）。
- IR-011：构造"下游独立根确实位于上游异常数据下游"的场景。
- IR-017：标记词表从 `FAULT_TYPES`、`OPERATORS`、`fault_class` 的取值以及机制 ID 动态生成。

另外两条测试弱点：`test_semantic_graph_localises_silent_rag_faults` 只用了 dev 机制，没有覆盖 eval 算子；`test_noise_is_deterministic…` 只断言噪声与注入"相同"，没有断言任何方法能把两者区分开。

### R2-011 [medium] 上游的值异常仍会抑制下游独立的错误根（v1.0 IR-011 原例未修复）

**证据**（`ir011_orig.py`，同一条 trace 中注入 corrupt_message researcher→budget 和独立的 invalid_args 或 tool_error at budget/calc_budget）：

```
1 send:budget_request 1.067  corrupt_message ['hop_alteration:payload', ...]
2 calc_budget 0.18 propagated invalid_args ['error:ToolArgumentError']
(变体) 2 calc_budget 0.18 propagated tool_error ['error:ToolUpstreamError']
```

一个 HTTP 503 显然不可能由"酒店价格被改"来解释，但它仍被抑制为传播症状。按 `semantic.py:253` 的规则，只要祖先中有任一 VALUE_KINDS，就会触发抑制。

**建议：** 错误类异常（Timeout、Upstream、ArgumentError，在调用点产生）不应被上游的值异常解释；或者要求值的血缘确实到达了该调用的参数。

### R2-012 [medium] clean 层与 fault 层的任务分布不同

**位置：** `datasets_v2.py:253`：`kind = rng.choice(CLEAN_KINDS[wf]) if stratum == "clean" else "normal"`。

**证据：** C0 的 clean 层：normal 93，missing 36，unknown 11，conflict 5；faulty 层全部是 normal。

**影响：**
- 有 52/145 个 clean 任务是短路 trace（clarification、not_found 等），可能误报的位置更少，所以 H2 的 FP 偏乐观。
- 预算冲突和降级路径（IR-004 那一类）只在 clean 层出现，fault 层从未覆盖。
- 请求文本本身（缺出发地、"the company"、"our best product"）就暴露了任务属于 clean 层。目前没有方法利用这一点，但它是一个潜在的泄漏通道。

**建议：** 在所有 kind 上都注入故障；FP 只在 clean 且 normal 的任务上报告，或者分开报告。

### R2-013 [low] retry_policy 与 duplicate 指标仍有循环和计数问题（IR-018，代码推理，未执行）

**位置：** `engine.py:291-307`。
- 分组键为 (parent, operation)：同一 agent 对不同 item 的 verify_fact 或 kb_lookup 会互相充当"重试"。
- `run_len` 把之前成功的不同调用也计入次数：如果第 4 个不同的 kb_lookup 在第一次尝试时出现瞬时失败，会被判为 `exceeded_max_attempts`。
- `duplicate_calls` 指标的键与 `semantic.py:222` 的归因信号完全相同。
- `MAX_TOOL_ATTEMPTS=3` 仍留在 engine.py，`POLICY_MAX_ATTEMPTS=3` 与运行时的值一致，属于复制的常量。

### R2-014 [low] send_notification 的幂等冲突只比较 recipient
**位置：** `executor.py:322`。同一个键、不同的 message，会返回 `deduplicated: True`。

### R2-015 [low] 认证可选且默认关闭，OTLP 写入面未收敛
- `MAO_API_TOKEN` 默认为空，`docker-compose.yml:27`、`.env.example:28` 中都是空值。好在 compose 只绑定 127.0.0.1。
- `/v1/traces` 读入整个请求体，没有大小上限，也不拒绝写入非 external 来源的已有 trace（`app.py:452-463`）。
- `BenchmarkIn.seeds` 没有长度上限（`app.py:91`）。
- 有 token 时也只有单一角色，持有者可以读取 ground truth（作者已承认）。

### R2-016 [low] 脱敏后的值被当作真实输出回放
`utils.py:63-71` 会把敏感键和字符串中的邮箱替换为 `[REDACTED]`，但 `Recording.take/decide` 只识别 `_truncated`（`executor.py:139,152`）。

### R2-017 [low] 持久化失败的可见性有限
`core.py:403-409`：`failures` 是进程级、无上限的列表，只在 `/api/health` 暴露计数；对应的 trace 没有被标记。

### R2-018 [low] C1 噪声条件只能测出"噪声率"
- 噪声只作用于工具调用的 `attempt == 1`（`executor.py:281`），不作用于 LLM 和消息。
- C1 中被噪声命中的 22/145 个 clean 任务全部被判为 fault，所有方法都是如此（FP 15.2%，top 候选 100% 是噪声 span）。也就是说，没有任何方法尝试区分噪声与故障，这个条件实际测到的只是噪声率本身。
- `llm_pass`（`runner_v2.py:173`）用 `gt.get(...)` 取全部 GT 行计分，包括 `environment_noise`。如果在 C1 上运行 LLM 基线，噪声会被当作故障计分；当前只在 C0 上运行，所以还没有造成影响。

### R2-019 [low，潜在] twin trace 暴露标签
`runner_v2.py:97-105`：只有含故障的任务才会产生一条 task_id 相同、`attributes.twin=true` 的 trace，而且存在同一个 store 中。任何能按 task_id 查询 store 的组件（API、UI、未来的方法）都能据此推断任务是否含故障。目前的归因方法不会这样查询。

**建议：** twin 写入单独的 store，或者使用不同的 task_id。

### R2-020 [low，suspected] 注入伪影
- `operators.py:87-88`：swap_string 找不到同键的替换值时，退回到 `v[::-1]`（例如 "Oslo" 变成 "olsO"），产生不自然的、容易识别的值。
- `injector.py:333-342`：model_error 的 JSON 算子会把 LLM 文本重新序列化为 `json.dumps(..., ensure_ascii=False)`。在真实模型（C2）下，原有的换行和缩进被替换成紧凑 JSON，留下格式标记；如果模型输出带有代码块包裹，`json.loads` 失败，注入会静默不生效。C2 上未复现。

### R2-021 [low] eval2 的"新颖性"有限
- 8/31 个机制与 dev 的 (类型, agent, 目标) 相同，只是算子不同；而语义检测与算子无关。
- `REQ_PHRASES`（`datasets_v2.py:131-136`）在三个拆分中完全相同，eval2 的 code 请求中，需求短语与 dev2 逐字相同；模板文本审计只检查外层包装。
- eval2 新模板的措辞早已在 mock 解析器的同义词表中（见 R2-007）。

### R2-022 [low] Mock 下 rag/data 的期望答案是自证的
`datasets_v2.py:180`（`attrs = rag.parse_question(req)["attributes"]`）和 `217-219`（`da.parse_question`）：期望答案由 mock 模型的解析器生成，所以 Mock 下 clean 任务的 task_success 在构造上成立；C2 下，真实模型给出的解读不同但合理的回答会被判为失败。

---

## 4. 已核实没有问题的部分
- `stats.py`：Wilson 公式、McNemar 精确检验、配对 bootstrap 的方向正确。`report_v11.paired` 的方向核对过：diff = a − b，a-only 计为 improved。Holm 实现正确。
- 严格计分（IR-012）、任务级门禁配对（IR-007）、cost 配对（IR-019 的这一部分）正确。
- Mock 运行是确定性的：我的 100 任务子集与开发者的 C0 运行逐任务一致（`mismatches vs developer C0 run: 0`）。
- `transitive_imports()` 为空：导入归因包不会加载 fault_injection 或 benchmark 模块。
- v2 的 trace 中没有 sample_id、分层或机制字段：runner 路径只写 `split` 和 `scenario_id="dataset:eval2"`，task_id 为不透明哈希。
- 算法、阈值、gates_v2 和预注册文本在 eval2 commit 之前就已提交，冻结后归因、评测、场景、注入代码没有改动。

## 5. 对结论的整体评估

C0 中 semantic_graph 相对 graph 的 +0.239 和相对 LLM 的 +0.213，是在可复现的基础上算出来的，统计流程本身也正确。但这些增益几乎全部来自三类信号：
1. 与工具同源的 oracle lookup（R2-001）；
2. 与 mock 模型同源的 coverage 和 ungrounded 检查（R2-002）；
3. 在构造上只能由注入触发的 hop、重算和 duplicate diff（R2-004、R2-013）。

再加上 CF 空转（R2-003）和基线信息不对称（R2-005、R2-006），这些结果只能解读为"在可信源完美、插桩约定成立、模型行为与校验器同构的合成世界中可以定位注入点"，不能作为对真实多 Agent 系统根因定位能力的证据。冻结的时间线（R2-007、R2-008）也应当在报告中如实披露。
