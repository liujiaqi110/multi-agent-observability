# rc.2 P1 异步并发专项验证报告

日期 2026-11-30（+08:00）。分支 `feature/v2.0-production-release`，实验基于 `8e9726a` 加本报告同次提交中的修复（D-065–D-070）。
环境：Windows 11 工作站，32 逻辑 CPU；PostgreSQL 16 隔离测试实例 `mao-pg-test`（127.0.0.1:55432，每个实验前清空并迁移到 head）；
Python 3.12.10；mock 模型（无真实推理）或本地桩模型（`model_stub.py`，0.3 s 固定延迟，仅 127.0.0.1）。
脚本：`experiments/rc2/async/p1/`（`p1_workers.py`、`p1_db.py`、`p1_tenancy.py`、`p1_api.py`、`p1_extras.py`、`run_all.ps1`）；
原始数据：`experiments/rc2/async/p1/raw/*.json`，worker 日志 `raw/logs/`。数据均为单次运行（未做重复实验的置信区间），除非另注。
缺陷详情见 `docs/rc2/DEFECTS_RC2.md`。

## 结论总览

| # | 项 | 结论 | 关键数据 |
|---|---|---|---|
| 1 | 事件循环阻塞检测 | **PASS（有发现并修复）** | SQL 审计仍 0（`audit_blocking_after-p1.json`）；所有 worker 运行 `max_loop_lag` 13–75 ms、>100 ms 次数 0；**发现 D-065**：模型 HTTP 客户端每次调用在事件循环上加载 CA 证书（约 0.25 s CPU/次），SQL 审计看不到，已修复 |
| 2 | 多任务真实并发 | **PASS** | `diag.sleep` 64×1 s、c=16：墙钟 4.56 s，最大重叠 16、平均 14.97（串行 64 s）；`run_task` 200 个、c=16：工作项最大重叠 16，吞吐 19.1/s，对照 c=1 为 9.8/s |
| 3 | 阶梯负载（冻结配置） | **PASS** | M1（rc.2 镜像）冻结 profile 全部 SLO PASS；step_100 控制面 P95 13.3/14.1/21.9 ms（M0：25.5/26.4/39.8）；burst_300 无 5xx、无 429 |
| 4 | 1000 在途任务 | **PASS** | 1000 个先全部 queued，2 进程×16：running 峰值 32（=容量），29.3 s 全部 succeeded，1000 条 completed trace，attempts 全为 1，open span 0 |
| 5 | 连接池耗尽 | **PASS** | 池 2+1、超时 2 s：10 个 3 s 持有者 → 3 成功、7 个 2.02 s 超时；取消 6 个（持有中+等待中）后 checked_out=0、无 idle in transaction；恢复首查询 10 ms；40 个并发需求峰值占用 3（=上限）|
| 6 | Worker 崩溃恢复 | **PASS** | 硬杀（TerminateProcess）持有 8 个租约的 worker：40/40 收敛，8 个重执行，side effect 40 行/40 键（无重复）；`run_task` 120/120 succeeded，traces 无遗留 running，completed trace 内无未闭合 span |
| 7 | 批量写入失败与重试 | **PASS** | 120 任务×5 场景：提交前暂时性错误、提交后确认丢失、真实断连（`pg_terminate_backend` 23 个后端）、毒性 span；对账 3240 span / 5640 event：丢失 0（毒性场景仅毒性 span 及其 2 个 event 未写入，且该运行明确报告 `trace_incomplete`），主键重复 0 |
| 8 | 并发跨租户安全 | **PASS** | 真实 PG RLS、非超级用户、3 worker、池 1+1 复用连接、异步评测：越权成功 0；60 个恶意评测作业全部被拒（首次运行因实验准备缺陷无效，已保留）|
| 9 | Trace 丢失与重复检测 | **PASS（含限制）** | 写入对账见第 7 项；崩溃场景 120 个工作项 121 条 completed trace：1 条属于被取代的尝试（at-least-once 可见的重复执行，`work_attempt` 属性可区分），3 个被杀尝试的未确认缓冲丢失后由重执行补齐 |
| 10 | 过载背压与恢复 | **PASS**（2026-11-30 多进程复测） | 503+Retry-After、无其他 5xx、探针可用、在途归零、队列深度 429、恢复到基线：PASS。原 INCONCLUSIVE 的 14–16 s 已归因于单进程压测端饱和（客户端事件循环滞后 P99 457 ms、最大 3.9 s）；真实服务端在 25 倍过载下被接纳请求 P95 约 0.75 s（见第 10 节） |
| 11 | 横向扩容 | **PASS（单机）** | 相同 600 任务：1/2/4 进程 20.3/37.5/64.3 任务/s（1.84×/3.16×）|
| + | 模型配额跨 worker | **默认 FAIL → 新增 global 范围 PASS** | process 范围（默认）2/3 进程实测 8/10 个并发（限额 4）；`MAO_MODEL_CONCURRENCY_SCOPE=global` 下 1/2/3 进程峰值均为 4；硬杀持槽进程后槽位立即释放（D-066）|
| + | evaluate 作业 | **PASS（重试路径未触发）** | 幂等、排队取消、永久失败、DB 中断后恢复均通过；未完成 trace 的评测现在在作业结果中明确标注 |
| + | trace 超限 | **修复后 PASS** | 修复前工作项 `succeeded` 而 trace `failed`（D-067）；修复后工作项 `failed`/`span_limit_exceeded`，trace `failed`，终止原因明确 |

## 1. 事件循环阻塞检测
* 方法 A（同步 SQL）：`experiments/rc2/async/audit_blocking.py` 严格模式 `SyncDbOnLoopDetector`，覆盖 worker 路径与 11 条 API 路由；P1 修复后复测见 `audit_blocking_after-p1.json`。
* 方法 B（任意阻塞）：每个 worker 进程内置 `LoopLagMonitor`，统计事件循环调度延迟。P1 全部 worker 运行：`max_loop_lag_ms` 13–75 ms，`loop_lag_over_100ms` 均为 0（`concurrency.json`、`inflight1000.json`、`scale.json`、`crash.json`）。
* 方法 C（定向测量）：桩模型下测得单次模型调用 0.55–0.64 s（桩延迟 0.3 s），4 个并发 1.27 s —— 调用被事件循环上的 CPU 工作串行化。根因 D-065（`httpx.AsyncClient()` 每次构建 SSLContext）。修复后单次 0.31 s，4 并发 0.311 s。回归测试 `test_d065_*`。
* 限制：方法 B 是采样式的，只能证明观测期内无 >100 ms 阻塞，不能证明不存在短于采样间隔的阻塞；API 进程未接入 LoopLagMonitor 的报告输出（过载期间探针 P95 958 ms 见第 10 节）。

## 2. 多任务真实并发
重叠由审计轨迹（`work_item_events` 的 claim/终态时间）和 trace 的 `start_ns/end_ns` 计算（`common.overlap_profile`），不依赖配置值。
* `diag.sleep` 64 个、每个 1 s、单进程 c=16：所有项完成用时 4.56 s，最大同时执行 16，时间加权平均 14.97。
* `run_task`（真实编排器 + TraceWriter，mock 模型）200 个：c=16 工作项最大重叠 16、平均 13.81，吞吐 19.1/s；c=1 对照 9.8/s。
* 观察：mock 运行本身很短（单条 trace 约 29 ms），c=16 时工作项从认领到终态平均 0.72 s，而 c=1 时为 65 ms —— 单进程内并发收益仅约 2×，因为单个进程在 CPU 上饱和（Python 编排 + SQLAlchemy 异步开销，单事件循环）。扩容依靠多进程（第 11 节）。

## 3. 阶梯负载（= P2 M1）
`experiments/rc2/perf/perf_run.py --image mao:rc2-async --label m1-rc2-async --extra-env MAO_PG_ARCHIVE=0 --pyspy`，冻结 profile `configs/v1.6/slo.yaml`（sha256 `c489d75ba18bbcbf`，M0 与 M1 相同）。逐阶段对照：`experiments/rc2/perf/runs/compare_m0-rc1-fresh_vs_m1-rc2-async.md`。
* 全部 6 项 SLO PASS（M0 也全部 PASS）；完整率 1.0（36000/36000 span），1800/1800 工作项 succeeded。
* step_100 P95：list_traces 13.3 ms（M0 25.5）、get_work 14.1（26.4）、enqueue 21.9（39.8）、OTLP 34.4（34.0）；burst_300 P95：18.9/23.6/26.4/37.6（M0 62.0/61.0/74.4/91.2）。
* 负载结束后排空 0.16 s（M0 5.36 s）；pg_stat_statements 调用总数 566k（M0 884k，−36%），语句总耗时 25.5 s（M0 39.5 s）。
* **更正（2026-11-30 同环境复测，见 `docs/rc2/P2_PERF_FOLLOWUP.md` 第 5 节）**：上面与 M0 的延迟对比来自不同时段的两次测量；同环境交替复测显示，rc.2 与 rc.1 在 100% 冻结负载下控制面延迟基本持平，排空时间相同（约 0.15 s）。“P95 减半”和“排空 5.36 → 0.16 s”不成立，属于环境差异，不应作为 rc.2 的性能收益引用。
* 回退项：OTLP P50 约 27 ms（M0 约 20–22 ms），仍远低于 500 ms 目标。**更正（2026-11-30）**：原推测的 advisory 事务锁不成立（冻结负载无 event，不加锁）；固定开销分析与消融计划见 `docs/rc2/P2_PERF_FOLLOWUP.md`，尚未归因。
* 限制：M0/M1 各 1 次运行；Docker Desktop（WSL2）单机；同机其他容器（Dify/FastGPT 等）处于运行状态但未施加负载。

## 4. 1000 在途任务
1000 个 `run_task` 入队（4.3 s）后才启动 worker（2 进程 × c=16 = 执行容量 32）。每 0.5 s 采样状态：queued 1000 → 0，running 峰值 32（从未超过容量），succeeded 单调增长到 1000，用时 29.3 s（34.2 任务/s）。终态：1000 succeeded、1000 条 completed trace 且与工作项一一对应、attempts 全为 1、27000 span、未闭合 span 0。说明：这是“1000 在途（排队+执行）”，并非 1000 个同时执行。

## 5. 连接池耗尽
`p1_db.py pool`：`AsyncDB` 池 `pool_size=2, max_overflow=1, pool_timeout=2`。
* 10 个协程各持连接 3 s：3 个成功（3.04–3.08 s），7 个在 2.02 s 收到 `TimeoutError`（有界等待，不无限排队）。
* 取消：6 个协程（3 个在事务中 `pg_sleep`，3 个在等连接）被取消 → `checked_out` 回到 0，服务端无残留后端、无 idle in transaction。
* 恢复：随后首个查询 10.3 ms。预算：40 个并发需求下 `checked_out` 峰值 3（= 2+1）。
* TraceWriter 把 `sqlalchemy.exc.TimeoutError` 视为暂时性错误（重试而非丢弃）。
* 连接总预算：每进程主池 5+5、辅池 1+2（D-047）；global 模型配额额外 ≤ limit（D-066）。

## 6. Worker 崩溃恢复
* `diag.sleep` 40 个（2 s）、租约 3 s：worker A 持有 8 个租约时被硬杀；B 启动后 11.7 s 内全部 40 个 succeeded；8 个工作项 attempts=2（经 `retry_wait` 重新认领）；带幂等键的 side effect 40 行、40 个不同键 —— 重执行没有产生重复副作用；存活者 stale=0。
* `run_task` 120 个：A 完成 ≥20 个后被硬杀（当时持有 4 个），B 接管：120/120 succeeded，4 个重执行，trace 无遗留 running，completed trace 中无未闭合 span，每个 succeeded 工作项都关联一条 completed trace。
* fencing：过期 worker 写入被拒由 `tests/integration/test_v13_pg.py::test_pg_worker_kill9_lease_takeover_and_fencing` 覆盖（PG 套件）。

## 7. 批量写入失败与重试
`p1_db.py writer_faults`：进程内 120 个任务（16 并发、2 个租户），对 `TraceWriter._write` 注入故障；对账基准是 SDK 交给写入器的全部操作键集合（预期），与库中实际行比较。

| 场景 | 注入 | 重试 | 重复（ON CONFLICT 吸收） | 预期 span / 实际 | 缺失 | 运行结果 |
|---|---|---|---|---|---|---|
| clean | 0 | 0 | 0 | 3240/3240 | 0 | 120 completed |
| 提交前暂时性错误 15% | 9 | 9 | 0 | 3240/3240 | 0 | 120 completed |
| 提交后确认丢失 15% | 6 | 6 | 779 | 3240/3240 | 0 | 120 completed |
| 真实断连 ×4 | 23 个后端 | 4 | 0 | 3240/3240 | 0 | 119 completed、1 failed（见下）|
| 组合 + 1 个毒性 span | 26+8+11 | 35 | 5305 | 3239/3240 | 1（毒性）| 119 completed、1 `trace_incomplete` |

* event 对账：clean 5640/5640；组合场景 5638/5640（缺的 2 个是毒性 span 的 event，被正确拒绝）。主键重复 0；遗留 running trace 0。
* 断连场景中 1 个运行 `failed`：`pg_terminate_backend` 同时杀掉了同步存储（工具副作用路径）的连接，运行明确失败（不是静默丢数据）。在 worker 中这会作为可重试错误重新执行。残余风险：同步存储路径对暂时性错误无自动重试。
* D-070：组合场景 `poisoned` 计数为 6（实际 1 个毒性操作），因为暂时性错误导致同一批次重新二分时重复计数；已修复为按操作去重，复测见 `writer_faults.json`（修复前数据 `writer_faults_before_D070.json`）。

## 8. 并发跨租户安全
`p1_tenancy.py`：3 个 worker 进程以非超级用户 `mao_app`（NOSUPERUSER NOBYPASSRLS，随机密码只存在于内存/子进程环境）运行，每个引擎连接池 1+1，迫使连接在租户之间频繁复用；3 个租户各 50 个 `run_task`（`evaluate_after` 异步评测作业），随后每个租户提交 20 个指向他租户 trace 的恶意 `evaluate` 作业及 5 个本租户对照作业。
* 首次运行无效：实验准备只以 owner 建了主 schema，未建 ground-truth 表，`mao_app` worker 启动时 `CREATE TABLE` 权限被拒、从未取件；恶意插入探针用了 33 位 id（DataError 而非 RLS 拒绝）。两处均为实验脚本缺陷（D-068 同类），已修正，原结果保留为 `tenancy_INVALID_setup_D068.json`。
* 复测（`tenancy.json`）：150/150 `run_task` succeeded、150/150 `evaluate` succeeded；60 个恶意评测作业全部 `failed`（permanent，“trace not found in this tenant”），成功 0；15 个对照作业全部成功。
* owner 侧核对：trace 租户与工作项租户不一致 0；评测成功但 trace 属于他租户 0；孤儿 span 0；每租户 50 条 trace。
* `mao_app` 侧（按租户设置 `mao.tenant_id`）：每个租户只看到自己的 50 条 trace 和自己的工作项；经 join 或按 id 访问他租户 span 均为 0；以本租户上下文插入他租户 trace 被拒（RLS WITH CHECK）；无上下文时 traces/spans 可见 0（失败即关闭）。
* **跨租户越权成功次数：0。** API 层跨租户矩阵沿用安全专项（168/168，`docs/rc2/SECURITY_SCAN_REPORT.md`），本次未重跑。

## 9. Trace 丢失与重复检测
* 正常与写入故障路径：第 7 节对账（预期 = 已持久化 + 明确拒绝；重复由唯一主键吸收并计数；未出现计入分母之外的“消失”事件）。
* 进程崩溃路径：崩溃前已被 TraceWriter 接收但未提交的操作随进程丢失（耐久性契约：只有 `flush_trace` 屏障通过后工作项才 succeeded），对应工作项因租约过期被重新执行。实测 120 个工作项 → 121 条 completed trace：其中 1 条来自被取代的尝试（该尝试在屏障之后、`complete` 之前被杀），即 at-least-once 可见的重复执行；按 `work_item_id` + `work_attempt` 属性可区分。统计口径：按工作项去重的完整率 120/120；原始 trace 数 121。
* OTLP 路径：M1 中 36000 个被接收的 span 全部入库（`x-mao-ingested` 对账）。

## 10. 过载背压与恢复
`p1_api.py`：单个 API 进程，`MAO_API_MAX_INFLIGHT=32`；基线 4 客户端 15 s → 过载 400 客户端 30 s（10% 请求 50 ms 后客户端放弃）→ 恢复 4 客户端 15 s；探针持续轮询。
* PASS：过载期间 936 个请求被 503 拒绝且全部带 `Retry-After`；非 503 的 5xx 为 0；API 进程存活；过载后 `mao_api_inflight_requests` 回到 0（取消的请求被释放）；恢复阶段 P95 14.0 ms（基线 14.2 ms），无 503。
* PASS：队列深度背压——每租户上限 50 时 80 次入队 50 成功、30 次 `QueueFull`，其他租户仍可入队。
* INCONCLUSIVE：过载期间被接纳的请求 P95 16.1 s / P99 24.9 s，探针 P95 958 ms（探针豁免在途限制，但共享事件循环）。负载生成器本身是单进程 Python（400 协程），过载阶段客户端总吞吐只有 105 req/s（基线 309），无法把延迟归因于服务端还是客户端；需要服务端直方图或多进程压测机复测。
* 内存：首次运行采样到 Windows venv 启动器进程（恒为 3.5 MB，无效，保留为 `overload_run1_rss_wrong_pid.json`）；复测采样实际服务子进程（`overload.json`）：基线 98–100 MB，过载 100–107 MB，恢复 106–107 MB —— 有界，过载后未回落到基线（+6 MB，单次观察，不足以判断是否泄漏，需浸泡测试确认）。复测其余结论与首次一致：942 个 503 全带 `Retry-After`，非 503 5xx 0，探针失败 0，被接纳请求 P95 14.0 s（同样 INCONCLUSIVE），恢复 P95 13.9 ms。

* **2026-11-30 复测（`p1_overload_mp.py`，`raw/overload_mp.json`，原始数据 `raw/logs/overload_mp_20261130T103919/`）**：压测端改为 8 个进程 × 50 个协程（400 客户端），在三处测量延迟：被压客户端（附带自身事件循环滞后与 CPU）、独立空闲参照探针、服务端处理耗时直方图增量。同一服务端上，另用 400 客户端的单进程配置做对照。
  * 对照组（复现首次配置）：被接纳的 list 请求 P95 12.96 s，但客户端事件循环滞后 P99 457 ms、最大 3.9 s；同期独立参照探针 P50 仅 12.4 ms，服务端处理耗时 P95 ≤ 0.2 s。**结论：首次的 14–16 s 主要是压测端饱和造成的，不是服务端延迟。**
  * 多进程压测（客户端事件循环滞后 P99 ≤ 6 ms、CPU 占用 20–26%，未饱和）：单个 API 进程在约 2572 req/s（约 25 倍基线）下，68 034 个请求被拒绝，全部是 503 并带 Retry-After；非 503 的 5xx 为 0；健康、就绪、指标探针 36/36 成功；RSS 100–107 MB。被接纳请求客户端 P50 357 ms、P95 751 ms、P99 1013 ms，服务端处理耗时 P95 ≤ 0.5 s、P99 ≤ 1 s，与客户端一致，说明这是服务端真实耗时：单个事件循环每秒还要处理约 2400 个拒绝请求。过载结束后在途数归 0，恢复阶段 P95 16.6 ms。
  * 冻结的 P95 ≤ 200 ms 目标针对 100% 冻结负载（M1 已 PASS），不适用于 25 倍过载。过载场景的验收项（不崩溃、内存有界、明确拒绝并带 Retry-After、探针可用、可恢复）全部满足，**第 10 项改判 PASS**。残余风险：严重过载时被接纳请求延迟升至秒级，在应用层拒绝请求本身也要消耗事件循环。可选优化是在更早的层级（uvicorn `limit_concurrency` 或入口网关）拒绝，未实施。

## 11. 横向扩容
同一负载（600 个 `run_task`，空库，每进程 c=8），1/2/4 个 worker 进程：吞吐 20.3 / 37.5 / 64.3 任务/s，加速比 1.84× / 3.16×；执行重叠峰值 8/16/32（= 进程数 × 8）。瓶颈：单进程 CPU（见第 2 节），多进程近线性扩展；4 进程时效率 79%，PostgreSQL 尚未成为瓶颈（运行后连接数回到 1）。限制：单机 32 线程，worker 与 PG 同机；不代表多节点扩容。

## 追加核验
### 模型配额是否跨 worker 生效（D-066）
桩模型记录真实同时在途请求数；48 个 `diag.model` 工作项 × 3 次调用，`MAO_MODEL_MAX_CONCURRENCY=4`，每进程 c=16。

| 范围 | 1 进程 | 2 进程 | 3 进程 |
|---|---|---|---|
| process（默认） | 4 | **8** | **10** |
| global（新增） | 4 | 4 | 4 |

结论：默认配额只在进程内有效，不是全局配额（已在 `providers/limits.py` 文档与本报告中如实标注）。新增 `global` 范围（PostgreSQL advisory lock 槽位）后跨进程严格为 4；持槽 worker 被硬杀后，存活 worker 6 s 内拿到全部 4 个槽位，工作项全部完成。注：该表测量于 D-065 修复前，墙钟时间含 D-065 开销，峰值并发不受影响。
### evaluate 作业
幂等（相同键 → 同一工作项；相同键不同负载 → `IdempotencyMismatch`；`evaluate-after:<trace>` 只产生 1 次评测运行）；排队中取消 → `cancelled`、0 条评测；未知 trace → `failed`（permanent，不重试）；跨租户见第 8 节；数据库暂停 8 s → 4 个作业全部恢复完成。**重试路径未被触发**（作业在暂停时未处于执行中，attempts 均为 1），重试语义由通用 worker 测试覆盖。未完成 trace：评测照常运行，`termination` 指标给出 `trace_closed=false`；本次起作业结果额外带 `trace_status`、`trace_final` 与 `warning`。
### trace 超限（D-067）
`MAO_MAX_SPANS_PER_TRACE=10`：trace 在第 10 个 span 处停止，trace `failed`，终止事件原因 `span_limit_exceeded: ... reached the span limit (10)`。修复前工作项为 `succeeded`（`span_limit_before_D067.json`），修复后为 `failed`/`span_limit_exceeded`（`span_limit.json`）。

## 残余风险与未完成
* ~~第 10 项过载延迟归因 INCONCLUSIVE~~ 已于 2026-11-30 用多进程压测端复测并归因（见第 10 节）；残余：严重过载时被接纳请求 P95 约 0.75 s。
* 同步存储路径（工具副作用、评测读取经线程）对暂时性数据库错误无自动重试，依赖 worker 级重试。
* 所有结论为单机、单次运行；不能代表多节点或生产 HA。
* OTLP P50 小幅回退未归因。

## 回归证据（本次修复后）
| 检查 | 结果 | 产物 |
|---|---|---|
| 全量测试（Windows） | 275 passed / 2 skipped | `experiments/rc2/async/full_suite_p1.txt` |
| PostgreSQL 套件 | 14 passed（含新增 global 模型配额 2 项） | `experiments/rc2/async/pg_suite_p1.txt` |
| 阻塞审计 | worker 路径与 11 条 API 路由同步语句均为 0 | `experiments/rc2/async/audit_blocking_after-p1.json` |
| R3 变异 | 7/7 | `experiments/rc2/async/mutation_check_r3_p1.txt` |
| P0 变异 | 6/6 KILLED | `experiments/rc2/async/mutation_check_p0_p1.txt`、`mutation_p0_p1.json` |
| ruff | 干净 | — |
注：变异脚本需 `PYTHONUTF8=1`（Windows 下子进程输出按 cp936 解码失败时 `stdout` 为 None）；脚本恢复文件时写成 CRLF 并覆盖已提交的 `mutation_p0.json`（D-071，已用 git 恢复原文件，新结果另存）。
