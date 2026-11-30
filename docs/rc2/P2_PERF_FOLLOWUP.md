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

## 5. 同环境 M0 / M1 复测（2026-11-30，冻结负载 `configs/v1.6/slo.yaml` 不变）

原因：昨天的 M0（`m0-rc1-fresh`，11-29 18:57）与 M1（`m1-rc2-async`，11-29 23:57）不在同一时段测量，之后 Docker 又崩溃重启，不能再直接比较（AGENTS.md P2：证据不可比时重跑并说明）。
今天在同一宿主机、同一个 Docker 会话里交替运行：先 D-073 镜像跑两次（r1、r2），再按 M0 r1 → M1 r3 → M0 r2 的顺序运行。
镜像为 `mao:rc1-app`（rc.1）和 `mao:rc2-d073`（含 D-072/D-073）。用户的其他 24 个容器在运行，但基本空闲（合计 CPU 约 6%）。

| 运行 | OTLP P50 step_25 / step_100 / burst_300（ms） | step_100 P95 list / get / enqueue（ms） | burst_300 P95 list / get / enqueue / OTLP（ms） | 排空（s） | 全部 SLO |
|---|---|---|---|---|---|
| M0 r1（rc.1） | 20.8 / 20.8 / 26.5 | 16.5 / 17.7 / 27.9 | 26.8 / 25.2 / 32.5 / 37.6 | 0.16 | PASS |
| M0 r2（rc.1） | 21.6 / 22.4 / 26.2 | 16.3 / 19.3 / 24.4 | 26.6 / 24.1 / 27.8 / 37.2 | 0.15 | PASS |
| M1 r1（D-073） | 24.9 / 23.5 / 27.4 | 19.6 / 20.1 / 25.3 | 25.8 / 24.3 / 32.3 / 40.1 | 0.15 | PASS |
| M1 r2（D-073） | 26.4 / 26.4 / 27.2 | 19.7 / 23.5 / 30.1 | 27.3 / 27.0 / 36.1 / 42.4 | 0.16 | PASS |
| M1 r3（D-073） | 25.7 / 24.2 / 27.5 | 17.0 / 16.3 / 26.6 | 27.7 / 28.3 / 33.4 / 45.0 | 0.18 | PASS |

原始数据：`experiments/rc2/perf/runs/{m0-rc1-20261130-r1,m0-rc1-20261130-r2,m1-d073-r1,m1-d073-r2,m1-d073-r3}/`。所有运行的 OTLP 完整率均为 1.0（36000/36000），任务全部完成（1800/1800）。

**结论与更正：**
* **更正 P1 报告与 M1 首次对照**：昨天 M0 的控制面 P95 为 25–40 ms、排空 5.36 s，今天同一个 rc.1 镜像在同环境下只有 16–28 ms、0.15 s。之前“控制面 P95 约减半、排空 5.36 → 0.16 s”主要是两次测量的环境差异造成的，**不能归功于 rc.2 异步改造**。同环境下 rc.2 的控制面延迟与 rc.1 基本持平（step_100 P95 相差 −1 到 +4 ms），burst_300 的 OTLP P95 慢 3–8 ms。
* 两版都满足冻结 SLO（控制面 P95 ≤ 200 ms、OTLP P95 ≤ 500 ms、5xx 0、完整率 ≥ 99.9%），差异远小于目标值。
* OTLP P50 在容器内仍比 rc.1 慢约 2–4 ms（D-073 修复后）。同机 HTTP 对照中剩余约 1.7 ms 已归因（span 上限查询约 0.75 ms + 异步驱动约 1 ms）；容器内另外多出的约 1–2 ms 未进一步归因（多进程 uvicorn、容器网络等），**记录为未归因的残余**，不影响任何门禁。
* rc.2 的收益要从其他方面看，而不是 100% 冻结负载下的延迟：在途上限、背压、配额、单进程多任务并发、横向扩容（P1 第 2、4、10、11 项）。

## 6. 容器内横向扩容对照（2026-11-30，`mao:rc2-d073`）

脚本：`experiments/rc2/perf/container_scale.py`。结果：`runs/scale-container-20261130d.json`，日志 `scale-container-20261130d.log`。

方法：
* 生产 compose 栈（隔离项目 `mao-perf`），每档都从空数据卷重建；每个 worker 容器 `--concurrency 2`，连接池配置同 `docker-compose.prod.yml`。
* 冻结负载不会让 worker 饱和（M1 中 worker CPU 只有 9–14%），因此改用积压负载：通过 API 灌入 600 个 `run_task`（mock 模型），测量全部进入终态的时间。
* 按 1、2、4、2、1 的顺序运行，用来检查漂移。
* 同一宿主机、同一镜像；用户的其他容器在运行，但基本空闲。

| worker 容器数 | 用时（s） | 吞吐（个/秒） | 相对 1 个 | 排队等待 P50（s） | 单任务执行 P50 / P95（ms） | worker CPU（每容器） | 数据库 CPU | PG 客户端连接峰值 |
|---|---|---|---|---|---|---|---|---|
| 1 | 161.1 | 3.72 | 1.00× | 80.2 | 135 / 191 | 19% | 18% | 28 |
| 2 | 83.2 | 7.21 | 1.94× | 39.3 | 140 / 188 | 19–20% | 29% | 34 |
| 4 | 40.8 | 14.72 | 3.94× | 18.2 | 131 / 182 | 18–21% | 53% | 42 |
| 2（复测） | 81.5 | 7.36 | 1.98× | 39.0 | 138 / 194 | 20% | 31% | 36 |
| 1（复测） | 159.8 | 3.76 | 1.01× | 78.6 | 130 / 180 | 19% | 17% | 29 |

结论：
* 600/600 全部成功，没有任务被执行两次以上；来回顺序复测偏差 ≤ 2%，没有漂移。
* **1 → 2 → 4 个容器近似线性扩展（3.94×）**，单任务执行时间保持不变（约 135 ms），说明扩容没有带来争用。
* 瓶颈分析（未归因）：每个 worker 容器的 CPU 只有约 20%。按并发 2、单任务约 0.135 s 估算，理论上限约 14.8 个/秒/容器，实测只有约 3.7 个/秒/容器。限制更可能来自任务领取或轮询环节，而不是 CPU。
* 数据库 CPU 随 worker 数线性增长，4 个容器时达 53%，**继续扩容时数据库会先成为瓶颈**。连接数 42 在预算之内。
* 中断记录：`scale-container-20261130{,b,c}` 三次运行因 E: 盘掉线导致 Docker 只读而中断，原始日志保留。
