# rc.2 P2 性能对照后续（2026-11-30 会话）

状态：**部分完成。** 下列需要 PostgreSQL / Docker 的实验因 Docker Desktop 故障（见第 4 节）尚未运行。脚本已写好，原始数据为空，结论只写到证据允许的程度。

## 1. OTLP P50 回退（M0 约 20–22 ms → M1 约 26–27 ms）

### 1.1 已有证据（只读已提交的 M0/M1 原始产物，无新运行）

| 阶段 | M0 P50 / P95 / P99（ms） | M1 P50 / P95 / P99（ms） |
|---|---|---|
| step_25 | 20.0 / 24.8 / 31.6 | 25.8 / 30.5 / 62.4 |
| step_50 | 21.3 / 28.8 / 33.9 | 26.2 / 30.7 / 33.3 |
| step_100 | 22.1 / 34.0 / 52.5 | 26.9 / 34.4 / 60.8 |
| step_150 | 24.9 / 60.7 / 78.1 | 27.1 / 34.2 / 68.4 |
| burst_300 | 30.8 / 91.2 / 126.7 | 28.6 / 37.6 / 76.4 |

来源：`experiments/rc2/perf/runs/{m0-rc1-fresh,m1-rc2-async}/loadtest.json`。

* 在 25 rps 时差值已经是 +5.8 ms，并且不随负载增长：150% 和 300% 时 M1 的 P95/P99 反而更好。**结论：这是每个请求的固定开销，不是争用。**
* `statements.json`（pg_stat_statements）中，OTLP 路径每个请求的语句：
  * M1 多出 1 条 `SELECT spans.trace_id, count(*) … GROUP BY`。共 1800 次调用，正好每个 OTLP 请求一次，数据库执行时间合计 35 ms（约 0.02 ms/次）。这就是 P0 新增的 trace span 上限查询。
  * 其余 OTLP 语句两版相同：trace 查询、span id 查询、占位 trace 插入、多行 span 插入、savepoint。
  * 数据库执行时间本身不能解释这 5 ms。
* **更正：** P1 报告曾推测原因是“按 trace 的 advisory 事务锁”。这不成立：冻结负载的 `otlp_batch(20)` 不含 event，`tx_ingest_batch` 只在 event 没有 sequence 时才加锁，这条负载路径从不加锁（见 `src/agent_observability/telemetry/ingest_tx.py`）。
* M0 的 py-spy 样本只有 3 行（采样失败），M1 也只有 62 行，无法用它们比较。

### 1.2 候选原因与待做的消融

| 编号 | 候选 | 依据 |
|---|---|---|
| F1 | P0 span 上限查询多了 1 次网络往返 | 语句统计：每请求 +1 |
| F2 | 异步驱动每次往返的 Python 开销（SQLAlchemy greenlet + psycopg async + 事件循环唤醒），对比 rc.1 的“同步驱动在线程池中执行” | 每个 OTLP 请求约 9–10 次往返 |
| F3 | protobuf 解析与脱敏（`_prepare`）改在事件循环上执行；rc.1 在线程池中执行 | 代码对比：rc.1 `bce6473` 的 `ingest_otlp` 整体经 `run_in_threadpool` 执行 |

消融脚本 `experiments/rc2/perf/otlp_ablation.py`：
* 在隔离 PG 中进程内运行，不经 HTTP，使用冻结负载载荷。
* 各变体按轮次交错执行，以消除漂移。
* 变体：仅 `_prepare`；当前异步路径；异步路径关闭 span 上限查询；同一事务体在同步驱动 + 线程中执行（开启/关闭上限查询，后者即 rc.1 等价）；`SELECT 1` 单次往返（异步 / 同步 + 线程）。
* 同时统计每请求的语句数。

**状态：NOT RUN（Docker 故障）。根因暂未确认**，在消融数据出来之前不做任何代码修改。

## 2. P1 第 10 项复测（多进程压测端）

脚本：`experiments/rc2/async/p1/p1_overload_mp.py`。

* 服务端配置、请求比例和 10% 客户端取消，与首次运行（`raw/overload.json`）相同。
* 负载：8 个客户端进程 × 50 个协程 = 400。
* 在三处测量延迟，用于区分瓶颈在哪一端：
  1. 被压客户端的端到端延迟，以及每个客户端进程自身的事件循环滞后和 CPU 占用；
  2. 独立空闲进程作为参照探针，每 200 ms 发一次 `/api/traces?limit=20`；
  3. 服务端 `mao_http_request_duration_seconds` 直方图在每个阶段的增量。
* 另有对照组：同样 400 个客户端放在单个进程中（复现首次配置），连接同一服务端。

**状态：NOT RUN（Docker 故障）。第 10 项延迟归因仍为 INCONCLUSIVE。**

## 3. 其余待运行（脚本状态）

| 项 | 脚本 | 状态 |
|---|---|---|
| 全局模型配额：崩溃、取消、数据库断连后槽位释放（生产配置） | 扩展 `p1_workers.py model_quota`（崩溃释放已在 P1 测过；取消与断连未测） | NOT RUN |
| M1 重复运行（≥2 次） | `experiments/rc2/perf/perf_run.py --image mao:rc2-async` | NOT RUN |
| 容器内 1/2/4 worker 对照 | 同上，加 worker 进程数参数 | NOT RUN |

## 4. 外部阻塞：Docker Desktop 故障

* 现象：`docker version` 返回 `Docker Desktop is unable to start`；WSL 发行版 `docker-desktop` 为 Stopped。
* VM 日志（`%LOCALAPPDATA%\Docker\log\vm\init.log`）记录：2026-11-30 02:08 UTC，Docker 数据盘（`sdd`）出现 `EXT4-fs warning … I/O error` 和 `Buffer I/O error`，文件系统变为只读（`read-only file system`），随后 dockerd 退出。
* 这块数据盘同时存放用户其他服务（Dify、FastGPT 等）的镜像与数据卷。修复或重启 Docker 存储属于用户决定，本会话**未做任何操作**：没有重启 Docker、没有 fsck、没有迁移数据盘。
* 受影响的工作：本文第 1–3 节、P3 PITR、P4 kind 与告警、P5 浸泡自检对栈的部分，以及 PG 测试套件与迁移检查。
