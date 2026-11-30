# rc.2 P2 性能对照后续（2026-11-30 会话）

状态（2026-11-30 更新）：Docker 已由本会话按用户授权重启恢复。OTLP 回退**已归因并修复（D-073）**；第 10 项**已复测并改判 PASS**；全局配额释放**已在真实 PG 上验证（D-072）**。M1 重复运行与容器内 1/2/4 worker 对照仍未运行（第 3 节）。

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

**结果（`runs/otlp-ablation-20261130.json`，进程内、P50）**：`_prepare` 0.34 ms（F3 可忽略）；异步当前 14.7、关闭上限 13.7、同步+线程关闭上限（rc.1 等价）13.3 ms。数据层合计只多约 1.4 ms（F1 约 1.0、F2 约 0.4）。

**HTTP 层对照（`runs/otlp-http-ab-20261130.json`，同机同库，ABAB 两轮）**：rc.1 14.7 ms 对当前 21.4 ms，复现了回退；服务端处理耗时同样多出约 7 ms。cProfile（`runs/otlp-profile-head-20261130.txt`）显示 SQL 编译占大头：`_extend_values_for_multiparams`、512 个绑定参数、psycopg `_query2pg_nocache`。

**根因（D-073）**：rc.2 把 OTLP 批量插入从 executemany 改成了 `insert().values([...])`，每个请求都重新编译。改回 executemany 后（`runs/otlp-http-ab-after-d073.json`）P50 为 16.8 ms，rc.1 为 15.0 ms。剩余约 1.7 ms 已归因：P0 span 上限查询约 0.75 ms（有意的配额检查），异步驱动约 1 ms。容器内 M1 复测尚未进行。

## 2. P1 第 10 项复测（多进程压测端）

脚本：`experiments/rc2/async/p1/p1_overload_mp.py`。

* 服务端配置、请求比例和 10% 客户端取消，与首次运行（`raw/overload.json`）相同。
* 负载：8 个客户端进程 × 50 个协程 = 400。
* 在三处测量延迟，用于区分瓶颈在哪一端：
  1. 被压客户端的端到端延迟，以及每个客户端进程自身的事件循环滞后和 CPU 占用；
  2. 独立空闲进程作为参照探针，每 200 ms 发一次 `/api/traces?limit=20`；
  3. 服务端 `mao_http_request_duration_seconds` 直方图在每个阶段的增量。
* 另有对照组：同样 400 个客户端放在单个进程中（复现首次配置），连接同一服务端。

**结果**：已运行（`raw/overload_mp.json`），归因完成，第 10 项改判 PASS，详见 `ASYNC_CONCURRENCY_REPORT.md` 第 10 节。

## 3. 其余待运行（脚本状态）

| 项 | 脚本 | 状态 |
|---|---|---|
| 全局模型配额：崩溃、取消、数据库断连后槽位释放 | 崩溃：P1 `model_quota.json`；取消与断连：`tests/integration/test_rc2_model_quota_release_pg.py` | **PASS**（D-072） |
| M1 重复运行（≥2 次） | `experiments/rc2/perf/perf_run.py --image mao:rc2-async` | NOT RUN |
| 容器内 1/2/4 worker 对照 | 同上，加 worker 进程数参数 | NOT RUN |

## 4. Docker Desktop 故障记录（已恢复）

* 恢复：用户授权后执行 `docker desktop restart`，引擎 29.5.2 恢复；用户的 24 个容器按各自的重启策略自动启动；重启后未见新的 I/O 错误；`mao-pg-test` 已手动启动，可正常读写。数据盘出现 I/O 错误的根本原因（宿主磁盘或 VHDX）未查明，建议用户关注。


* 现象：`docker version` 返回 `Docker Desktop is unable to start`；WSL 发行版 `docker-desktop` 为 Stopped。
* VM 日志（`%LOCALAPPDATA%\Docker\log\vm\init.log`）记录：2026-11-30 02:08 UTC，Docker 数据盘（`sdd`）出现 `EXT4-fs warning … I/O error` 和 `Buffer I/O error`，文件系统变为只读（`read-only file system`），随后 dockerd 退出。
* 这块数据盘同时存放用户其他服务（Dify、FastGPT 等）的镜像与数据卷。修复或重启 Docker 存储属于用户决定，本会话**未做任何操作**：没有重启 Docker、没有 fsck、没有迁移数据盘。
* 受影响的工作：本文第 1–3 节、P3 PITR、P4 kind 与告警、P5 浸泡自检对栈的部分，以及 PG 测试套件与迁移检查。
