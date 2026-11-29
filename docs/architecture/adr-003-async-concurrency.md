# ADR-003：全链路异步并发架构（rc.2 强制架构要求）

状态：已采纳（2026-11-29）。取代 v1.3–v1.6 的"同步驱动 + 线程池包裹"做法。

## 1. 背景与证据

| 证据 | 来源 |
|---|---|
| 改造前，一个 mock 任务在 worker 事件循环上执行 **72 条同步 SQL**（span 结束逐条写入 50、消息收发 10、检查点 8、trace 起止 2、副作用 2） | `experiments/rc2/async/audit_blocking_before.json`（`SyncDbOnLoopDetector` 实测） |
| 100% 负载下 worker 主线程 **55.5%** 的采样停在 `psycopg wait`，47% 在 `StoreSpanProcessor.on_end → insert_span` | `experiments/rc2/perf/runs/*/pyspy_worker.txt` |
| 每个任务约 48 个数据库事务，每个事务都要额外 `set_config`（RLS）和一次 WAL fsync | 语句计数、`pg_stat_statements`、等待事件（`IO:WALSync`） |
| worker 的"并发 2"实际上串行：同步 I/O 阻塞了同一个事件循环 | 上述三项共同说明 |
| API 热路径已在 D-046 中移出事件循环，但仍是线程池里的**同步驱动**（线程池 40 线程、GIL 竞争） | 审计：API 路径事件循环上 0 条，但全部经 `run_in_threadpool` |

## 2. 决策

### 2.1 数据库访问：真正的异步驱动 + 异步连接池（关键 I/O 路径）
* SQLAlchemy 2 `AsyncEngine` + psycopg 3 的异步模式（`postgresql+psycopg`），连接池为 `AsyncAdaptedQueuePool`；开发/测试用 SQLite 时为 `aiosqlite`。
* RLS：异步引擎在每个事务开始时仍执行 `set_config('mao.tenant_id', …, true)`（挂在 `sync_engine` 的 `begin` 事件上，在 greenlet 中执行，不阻塞事件循环）；租户来自协程本地的 `contextvar`，并发协程之间互不串扰。
* 关键路径（必须全异步）：worker 的取件 / 心跳 / 结算 / 回收、Trace 写入管道、任务执行中的副作用存储、API 的认证、审计写入、OTLP 入库、任务入队 / 查询 / 取消、Trace 列表。
* 非关键路径（管理、标注、基准、报表等低频操作）保留同步驱动，但只允许在线程池中执行；由 `SyncDbOnLoopDetector` 在测试中强制验证"事件循环上 0 条同步 SQL"。

### 2.2 Agent 执行与 Trace 持久化解耦：`TraceWriter`
* span 结束、事件、消息发送/接收、检查点、trace 起止，全部作为**写操作**进入进程内的 `TraceWriter`，执行链路不再等待单条写入。
* **按租户隔离的批量写入**：写操作按租户分区，每个租户一个有序队列；一个批次 = 一个事务，事务内设置该租户的 RLS 上下文，PostgreSQL 的 `WITH CHECK` 策略保证一个批次不可能写入别的租户的数据。
* **顺序**：同一租户内按入队顺序写入（trace 行先于 span，消息插入先于"已接收"更新）；事件序号在产生时就由 telemetry 分配（每个 trace 单调递增），与写入时机无关。
* **幂等去重**：span、事件、消息、检查点都按主键 `INSERT … ON CONFLICT DO NOTHING`；重试或重复导出不会产生重复行，重复数被计数。
* **有界缓冲与背压**：全进程待写操作数有上限（`MAO_TRACE_BUFFER_MAX`）。超过高水位时：(1) worker 停止取新任务；(2) 执行中的任务在 `await tel.admit()`（编排器每一步、每次工具调用前）挂起，直到缓冲回落。任何情况下都**不丢弃**数据。单个 trace 的 span 数有上限（任务级配额），超限的任务以 `span_limit_exceeded` 失败，防止单任务撑爆缓冲。
* **重试**：数据库暂时不可用（连接错误、超时）时，批次保留在缓冲中，按指数退避重试；期间背压生效。
* **毒数据隔离**：确定性错误（如违反约束）时将批次二分，定位到具体行，记入失败列表与指标，其余行正常写入；涉及的 trace 在完成屏障时报告不完整。
* **完成屏障与崩溃恢复**：任务处理函数返回前 `await writer.flush_trace(trace_id)`，**只有该 trace 的全部写操作都已提交，任务才会被标记为成功**。进程在此之前崩溃：任务的租约到期，被重新执行（至少一次语义，ADR-002），未完成的那次尝试由回收器标记为 `abandoned`（D-050）。因此"已成功的任务 ⇒ trace 完整持久化"，无需额外的磁盘溢写文件或消息中间件。

### 2.3 Worker：多进程 + 单进程多协程
* `mao worker --processes N --concurrency C`：N 个独立进程（各自的事件循环、连接池、TraceWriter），每个进程同时执行 C 个任务协程。
* 取件、心跳、结算全部异步；心跳与任务执行在同一事件循环上，因此必须且已经保证无阻塞调用。

### 2.4 与核心执行链路解耦
* 评测：任务完成后可选地入队 `evaluate` 作业（`payload.evaluate_after=true`），由 worker 异步执行，不在任务执行链路内。
* Benchmark：独立的作业类型，部署上用 `--kinds benchmark` 的独立 worker 池，与 `run_task` 池互不抢占。
* 回放：仍由 API 发起，但只在线程池/独立协程中执行，与任务 worker 无共享状态。
* 告警：由 Prometheus 规则评估 `/metrics`，不在任何请求或任务路径内。

### 2.5 并发控制与资源配额
| 层级 | 机制 |
|---|---|
| 全局 | API 进程在途请求上限（超出 503 + `Retry-After`）；worker 进程数 × 协程数；连接池上限（D-047 预算） |
| 租户 | 每租户排队上限（已有）；**每租户同时执行上限**（取件时排除已达上限的租户）；每租户 OTLP 速率（已有） |
| 模型 | 网关按路由的并发信号量（同时调用数上限）+ 已有的预算与熔断 |
| 任务 | 截止时间（已有）；每 trace 的 span 数上限；单任务控制预算（已有） |

**实现状态（rc.2 P0，2026-11-29）**
| 机制 | 位置 | 配置 | 测试 |
|---|---|---|---|
| 生产端背压：每次工具调用尝试前、每次 LLM 调用前 `await tel.admit()` | `runtime/orchestrator.py` `call_tool`、`runtime/llm.py` `call` | 写入器 `max_pending`（默认 20 000，高水位 80%） | `tests/unit/test_rc2_quotas.py`：慢写入 + 20 并发下缓冲峰值 198/860（去掉 admit 时为 780/860） |
| 单 trace span 上限（SDK） | `telemetry/core.py` `Telemetry.span` → `SpanLimitExceeded`，运行以 `span_limit_exceeded` 明确失败 | `MAO_MAX_SPANS_PER_TRACE`（默认 5000，0 = 关闭） | 同上 |
| 单 trace span 上限（OTLP 入库） | `telemetry/ingest_tx.py`：已有行 + 本批按顺序计数，超出部分结果为 `over_limit`（计入 rejected 并单独报告，响应头 `x-mao-over-limit`） | 同上 | 同上 |
| API 在途请求上限 | `api/inflight.py`（纯 ASGI，最外层；探针与 `/metrics` 豁免；503 + `Retry-After: 1`） | `MAO_API_MAX_INFLIGHT`（默认 512，0 = 关闭） | 同上 |
| 评测作业化 | `queue/handlers.py` `evaluate` 作业；`run_task` 的 `evaluate_after`（幂等键 `evaluate-after:<trace>`）；`POST /api/traces/{id}/evaluate` 的 `as_job=true` 返回 202；`POST /api/v2/work` 支持 `kind=evaluate`（`eval:run` 权限，trace 归属校验，`expected` 由服务端推导、不信任客户端） | — | 同上（含跨租户拒绝） |

变异检查：`experiments/rc2/async/mutation_check_p0.py` → `mutation_p0.json`。

### 2.6 不引入 Kafka / Redis 的理由
* 现有容量瓶颈在**单任务事务数和同步阻塞**，不是消息吞吐；PostgreSQL 的 `SKIP LOCKED` 队列在实测负载下无锁等待（`max_lock_waiters = 0`）。
* 可靠性要求（成功任务 ⇒ trace 完整）由"完成屏障 + 租约重试"满足，不需要外部持久化日志。
* 引入中间件会增加一个需要高可用、备份、监控、鉴权的组件，而当前单主机参考部署没有这个容量需求。
* 重新评估条件：单 PostgreSQL 主库的写入成为瓶颈（WAL 写入或 CPU 持续饱和），或需要跨地域投递。

## 3. 验证方式（全部为实测，结果见 `docs/rc2/ASYNC_CONCURRENCY_REPORT.md`）
事件循环阻塞检测（严格模式下事件循环上 0 条同步 SQL + 循环延迟监控）、多任务真实并发、阶梯负载、1000 在途任务（区分排队与执行）、连接池耗尽、worker 崩溃恢复、批量写入失败与重试、并发跨租户安全、trace 丢失与重复检测、过载背压与恢复、横向扩容收益。
