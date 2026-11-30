# 交接文档（rc.2 进行中，2026-11-30 第二次会话后更新）

## 1. 断点
| 项 | 值 |
|---|---|
| 工作目录 | `E:\AI\mao-v13`（git worktree），分支 `feature/v2.0-production-release` |
| 最新提交 | 见 `git log -1`（本次会话 47207e2…e3c69a8：D-071/D-072/D-073、第 10 项复测；P1 = `46a6523`）；P0 = `8e9726a`；rc.1 标签 `v2.0-rc.1` = `bce6473` 未移动 |
| 工作区 | 仅 `AGENTS.md` 为用户未提交修改（V3，保留不动，不要提交）；其余已提交 |
| 远端 | 从未推送，任何分支/标签都未推送 |
| Python 环境 | `E:\AI\multi-agent-observability\.venv`，在 worktree 中运行时需 `PYTHONPATH=src` |
| 工具 | `E:\AI\.tools\kind.exe` v0.29.0、`helm.exe` v3.18.4（已核对官方 SHA-256）；扫描镜像 trivy / syft / gitleaks / zap-stable 已拉取 |

## 2. 当前架构（ADR-003，`docs/architecture/adr-003-async-concurrency.md`）
* 关键 I/O 路径使用异步驱动：`storage/aio.py`（AsyncEngine，PG 为 psycopg async，SQLite 为 aiosqlite 且单连接），每个事务按 contextvar 设置 RLS 租户。
* `telemetry/writer.py` TraceWriter：按租户分区的有序批量写入、`ON CONFLICT DO NOTHING` 幂等、有界缓冲 + `admit()` 背压、暂时性错误指数退避重试、确定性错误二分隔离、`flush_trace()` 完成屏障。只有屏障通过后任务才会被标记成功。
* 同一套事务逻辑供同步/异步两种驱动使用：`storage/dual.py`（事务生成器）。队列（`queue/store.py`：`QueueStore` / `AsyncQueueStore`）、OTLP 入库（`telemetry/ingest_tx.py`）、令牌认证（`security/identity.py`）共用。
* Worker（`queue/worker.py`、`cli.py`）：异步取件/心跳/结算；TraceWriter 压力超过高水位时停止取件；`--processes N`；每租户运行上限 `MAO_TENANT_MAX_RUNNING`。
* API：认证、审计、OTLP、任务入队/查询/取消/列表、trace 列表走异步驱动；评测、回放、反事实经 `ThreadedStore` 在线程中执行；基准作业在独立线程的事件循环中运行。
* 事件循环阻塞检测：`observability/loopguard.py`（`SyncDbOnLoopDetector` 严格模式、`LoopLagMonitor`）。

## 3. 已完成（均有证据）
| 项 | 结果 | 证据 |
|---|---|---|
| 安全扫描 | 生产镜像 Trivy High 54 → **0**（改用 Alpine、移除 pip）；pnpm audit 1 High + 8 Moderate → 0；pip-audit 运行时 0；Gitleaks 全历史 47 提交 0；Bandit 0；ZAP 0 FAIL；授权矩阵 168/168 通过 | `docs/rc2/SECURITY_SCAN_REPORT.md`、`experiments/rc2/security/` |
| 同步阻塞审计 | 每个任务在事件循环上的同步 SQL **72 → 0**；API 11 条路由均为 0 | `experiments/rc2/async/audit_blocking_{before,after}.json` |
| 基线测量 | M0（rc.1，空库）与 M0b（rc.1，v1.6 累积库 16.7k traces / 392k spans）冻结 SLO **全部 PASS**（100% 负载 P95 25–40 ms，完整率 1.0） | `experiments/rc2/perf/runs/m0-rc1-fresh`、`m0b-rc1-on-v16-data` |
| 测试 | Windows 262 passed / 2 skipped；PostgreSQL 12 passed；R3 变异 7/7；rc.2 变异 3/3；ruff 干净 | `experiments/rc2/async/*_handover.txt` |
| P0 背压与配额 | 编排器 `call_tool` / `llm.call` 的 `await tel.admit()`（慢写入 + 20 并发：缓冲峰值 198/860，去掉 admit 为 780/860）；单 trace span 上限（SDK `SpanLimitExceeded` → 运行以 `span_limit_exceeded` 失败；OTLP `over_limit`）；API 在途上限（503 + `Retry-After`，探针豁免）；模型级并发（每 provider/base_url/model 每事件循环信号量，mock 不限）；评测作业 `evaluate` + `evaluate_after` + `as_job`（202） | `tests/unit/test_rc2_quotas.py`（10 项）；P0 变异 **6/6**（`experiments/rc2/async/mutation_p0.json`）；全量 **272 passed / 2 skipped**；PG **12 passed**；R3 变异 **7/7**；阻塞审计仍为 0（`audit_blocking_after-p0.json`） |

| P1 异步并发专项 | 11 项：1/2/3/4/5/6/7/8/9/11 PASS（8 首轮实验准备无效已复测），10 部分 PASS + 延迟归因 INCONCLUSIVE；追加：模型配额默认仅进程内（D-066，新增 `MAO_MODEL_CONCURRENCY_SCOPE=global`），evaluate 作业 PASS（重试路径未触发），trace 超限修复后 PASS（D-067）；修复 D-065（模型调用在事件循环上重建 SSLContext）、D-069、D-070 | `docs/rc2/ASYNC_CONCURRENCY_REPORT.md`、`docs/rc2/DEFECTS_RC2.md`、`experiments/rc2/async/p1/raw/`；全量 275 passed / 2 skipped，PG 14 passed，R3 7/7，P0 6/6，阻塞审计 0 |
| P2 M1 | rc.2 镜像 `mao:rc2-async` 冻结 profile 全部 SLO PASS；step_100 控制面 P95 13–22 ms（M0 25–40），burst_300 P95 19–38 ms（M0 61–91），语句调用 −36%；OTLP P50 小幅回退（27 vs 22 ms，未归因）；单次运行 | `experiments/rc2/perf/runs/m1-rc2-async/`、`runs/compare_m0-rc1-fresh_vs_m1-rc2-async.md` |
## 4. 关键结论与根因
* **v1.6 的性能 FAIL 无法复现**：同代码、同数据、同冻结负载下全部 PASS。数据库规模已被对照实验排除；具体环境因素未能确定 → 结论为 **INCONCLUSIVE**。v1.6 的原始 FAIL 记录保留不改。
* py-spy（M0 worker）：55.5% 的时间在 `psycopg wait`，47% 在逐 span 同步写入 → ADR-003 改造的依据。
* 本轮缺陷（均已修复并有回归测试）：
  * D-055：Alpine 镜像 / 移除 pip
  * D-056：生产环境关闭 API 文档
  * D-057：NUL 字符 → 400，补充安全响应头
  * D-058：Helm chart 无法渲染（已重写，lint 通过，**尚未部署**）
  * D-059：压测脚本项目名错误（首个 M0 无效，已保留）
  * D-060：Windows ProactorEventLoop 与异步 psycopg 不兼容
  * D-061：加固中间件请求挂起
  * D-062：时间戳相同时重试顺序随机
  * D-063：中断的变异运行截空了 gateway 文件（已用 git 恢复，脚本加锁、原子写、恢复校验）
  * D-064：PG 套件每次运行都会覆盖已提交的 v1.3 演练证据 `experiments/v1.3/logs/pg_*.json`（测试类缺陷）。已用 git 恢复原文件；测试改为默认写到系统临时目录，需要记录时设置 `MAO_PG_DRILL_LOG_DIR`

## 5.000 最终断点（2026-11-30 rc.3 收尾）—— 先读这一节
* 标签：`v2.0-rc.1`=bce6473、`v2.0-rc.2`=5c7ee0a、`v2.0-rc.3`=本轮最终提交（本地）。
* 交付物：`docs/rc2/RELEASE_REPORT_RC3.md`（发布报告）、`docs/rc2/KUBERNETES_REPORT.md`、`docs/v2.0/GATE_MATRIX.md`（rc.3 一节）、`docs/rc2/DEFECTS_RC2.md`（D-065–D-081）。
* 用户指令（2026-11-30）：第 7 次 kind 验证为本轮最后一次；之后不再改业务代码、不再重建镜像、不再扩大测试范围；以 RC 交付；完成发布后停止开发。
* 未解决：D-076（未复现、未归因）。NOT RUN：168 h 浸泡（用户暂缓）、第三方安全审查（暂缓）、远端 CI、真实外部告警渠道、异地 WAL 归档、多节点 HA、真实试点。
* 资源状态：kind 集群已删除；`mao-pg-test` 运行中；`mao-perf` 等测试栈已清理；本轮下载的镜像 `kindest/node:v1.33.1`、`prom/prometheus:v3.4.1`、`prom/alertmanager:v0.28.1` 保留在本机；无后台进程。
* 环境风险：Docker 数据目录（junction → `E:\AI\DockerDesktopWSL`）和本仓库都在 E: USB 移动硬盘上，今天掉线过 3 次。

## 5.00 最新断点（2026-11-30 第二次会话收尾）—— 先读这一节
* 已完成（提交 e15195d → 本节所在提交）：
  * 容器扩容 1/2/4 = 3.72/7.21/14.72 个/秒（`docs/rc2/P2_PERF_FOLLOWUP.md` 第 6 节）；
  * PITR PASS（`docs/rc2/DR_REPORT.md`）；迁移检查 PASS；
  * 浸泡运行器真实栈自检 PASS（修复 D-074）；
  * 独立审查子 Agent（D-075/D-075b 已修复）；
  * pip-audit 0 / Trivy 0；最终回归：全量 294/2，PG 16，变异 6/6、7/7；
  * 门禁矩阵已更新 rc.2 一节。
* 等待用户决定：
  1. 是否打本地标签 `v2.0-rc.2`：G-ENG PASS，无未修复的阻断或 Critical/High 问题，与 rc.1 打标签时的门禁状态相同或更好；
  2. 是否同意从 Docker Hub 下载 `kindest/node`（kind v0.29 对应版本）、`prom/prometheus`、`prom/alertmanager`，用于 P4 的 kind 与告警验证；
  3. 168 h 浸泡需要专用机器或明确授权占用本机一周（Docker 数据盘在 USB 移动硬盘上，不适合长跑）。
* 已知：本会话因检查 Trivy 缓存，未经询问拉取过一次 `alpine:latest`（官方最小镜像），已向用户说明。
* 运行资源：`mao-pg-test` 运行中；`mao-perf`、`mao-pitr`、`mao-migcheck` 均已清理；没有后台进程。

## 5.0 本次会话（2026-11-30 第二次）新增状态 —— 先读这一节
* Docker：上午数据盘 I/O 错误导致崩溃；经用户授权已用 `docker desktop restart` 恢复（引擎 29.5.2）。`mao-pg-test` 在运行；mao-perf 栈未启动。
* 已完成（提交 47207e2 → e3c69a8）：
  * D-071：变异脚本修复。
  * D-072：全局模型槽位泄漏与断连时响应丢失。已在真实 PG 上验证：修复前断连丢失 3/3 个响应，修复后全部保留。
  * D-073：OTLP P50 回退的根因是批量插入每个请求都重新编译；改回 executemany 后 HTTP 层 21.4 → 16.8 ms（rc.1 15.0）。
  * P1 第 10 项：多进程复测完成，改判 PASS。
  * 本地 CI 复刻：不需要 Docker 的部分全部通过。
  * 浸泡运行器机制修复。
  * 全量 289 通过 / 2 跳过，PG 16 通过（14 项 + 新增 2 项配额释放测试）。
* **用户于 2026-11-30 要求暂停**。暂停前完成：
  * 镜像 `mao:rc2-d073`；
  * M1 复测 3 次，与 M0 同环境交替 2 次，全部 SLO PASS，并更正了此前的性能收益结论（`docs/rc2/P2_PERF_FOLLOWUP.md` 第 5 节）；
  * PITR 脚本加入卷身份核验和不覆盖输出（未运行）；
  * 容器扩容对照 `container_scale.py` 只完成 1 个 worker（600 个任务，156.6 s，3.83 个/秒，`experiments/rc2/perf/scale-container-20261130.log`），2/4 未跑，运行时被主动停止。
  * 当前 mao-perf 栈已 down -v，无后台进程。
* **2026-11-30 约 11:37 Docker 数据盘第二次变为只读**：恢复后重跑扩容对照时，在创建网络一步失败（`local-kv.db: read-only file system`），日志见 `experiments/rc2/perf/scale-container-20261130b.log`。
  * 时间对应：Win32k 700/701（显示器/电源状态）事件在 10:08 和 11:37 出现，与两次只读时间重合；`docker_data.vhdx`（位于 `C:\Users\ZhuanZ\Documents\DockerDesktopWSL\disk`）最后写入时间为 11:37:28；09:58 E: 盘（三星 T7 USB 移动硬盘）出现 11 次 Event 51 分页错误。
  * 推测：系统息屏或睡眠打断了 Docker VM 的磁盘 I/O（推断，未证实）。
  * 本会话未再次重启 Docker，等待用户决定。
  * 建议：长时间实验前开启防睡眠（本应用提供 keep-awake），并检查 USB 移动硬盘的电源管理设置。
* **根因已确认（2026-11-30 12:40，第三次只读之后）**：`C:\Users\ZhuanZ\Documents\DockerDesktopWSL` 是 junction，实际指向 `E:\AI\DockerDesktopWSL`，Docker 数据盘 `docker_data.vhdx` 位于 **E: = 三星 T7 USB 移动硬盘**。
  * E: 今天至少掉线两次：09:23:52 NTFS 140“设备不存在”；12:33:29 NTFS 140“卷已卸载”，卷号 Volume8 → Volume22，说明硬盘断开后被重新识别。09:58 还有 11 次 Event 51 分页错误。
  * 每次掉线后，Docker VM 磁盘出现 I/O 错误并变为只读。“睡眠导致”的推测不成立：第三次发生时防睡眠已开启，且没有睡眠事件。
  * 第三次只读发生在开启防睡眠、重启 Docker（含 `wsl --shutdown`）之后约 10 分钟。扩容对照只完成 1 个 worker：600 个任务，157.4 s，3.81 个/秒（`experiments/rc2/perf/scale-container-20261130c.log`），与上午的 156.6 s 一致。
  * 已停止本项目的压测进程。`mao-perf-*` 容器因 Docker 只读无法停止，仍显示 Up。
  * 本项目仓库 `E:\AI\mao-v13` 同样在这块硬盘上。
  * **需用户处理**：检查 USB 线和接口（尽量直连主板接口）、关闭 USB 选择性暂停 / 硬盘节能；对 E: 做磁盘检查（chkdsk）并备份。硬盘连接稳定后再重启 Docker 继续。
* 恢复时的下一步（按顺序）：
  1. 重跑 `container_scale.py --image mao:rc2-d073 --items 600 --out experiments/rc2/perf/runs/scale-container-<新标签>.json`（1,2,4,2,1）。
  2. P3 `pitr_drill.py`。
  3. `migration_check.py`。
  4. kind 与告警：需要先征得用户同意，从 Docker Hub 拉取 `kindest/node`、`prom/prometheus`、`prom/alertmanager`（本地没有）。
  5. 浸泡自检。
  6. P6 审核与门禁矩阵。
* 原定下一步（已部分完成，保留供参考）：
  1. 重建镜像：`docker build --target app -t mao:rc2-d073 .`（包含 D-072/D-073）。
  2. M1 复测 ≥2 次：`perf_run.py --image mao:rc2-d073`，与 M0 冻结口径一致。
  3. 容器内 1/2/4 worker 对照。
  4. P3 `experiments/rc2/dr/pitr_drill.py`。
  5. `migration_check.py`，只对隔离实例运行。
  6. `kind_verify.py`（独立集群 `mao-kindv`）。
  7. 告警验证。
  8. 浸泡自检：`--hours 0.05 --segment-minutes 1`，对 mao-perf 栈。
  9. P6 审核与门禁矩阵。
* 证据与分析：`docs/rc2/P2_PERF_FOLLOWUP.md`、`docs/rc2/DEFECTS_RC2.md`（D-065–D-073）。

## 5. 未完成（按优先级）
| # | 事项 | 验收标准 |
|---|---|---|
| 1 | ~~编排器背压点、span 上限、API 在途上限、评测作业化~~ **已完成**（见第 3 节 P0 行；另补模型级并发配额） | — |
| 2 | ~~11 项专项验证~~ **已完成**（见第 3 节 P1 行）：事件循环阻塞、真实并发、阶梯负载、1000 在途（区分排队与执行）、连接池耗尽、Worker 崩溃恢复、批量写失败与重试、并发跨租户、trace 丢失/重复、过载背压与恢复、横向扩容收益 | 每项有脚本、原始数据、结论；写入 `docs/rc2/ASYNC_CONCURRENCY_REPORT.md` |
| 3 | M1 已完成 1 次（含 150%/300% 阶段）；1/2/4 进程扩容已在 P1 宿主机测得。**剩余**：M1 重复运行（≥2 次）、容器内 1/2/4 worker 对比、OTLP P50 回退 profiling、P1 第 10 项用多进程压测端复测延迟 | 前后对照数据；冻结目标不得修改 |
| 4 | WAL/PITR 演练（脚本已写好，未运行） | `pitr_drill.json`：时间点恢复与快照完全一致；实测 RPO ≤ 300 s，RTO ≤ 3600 s |
| 5 | kind 集群部署 Helm chart：滚动更新、worker drain、探针、迁移、资源限制、回滚 | `docs/rc2/KUBERNETES_REPORT.md` |
| 6 | 本地 Prometheus + Alertmanager + webhook 接收端：告警触发、投递、去重、恢复 | 告警报告；真实外部投递标记 NOT RUN |
| 7 | 168 h 浸泡运行器：`experiments/rc2/soak/soak_runner.py` **已写、未自检**（分段、断点续跑记录中断、STOP 文件安全停止、5xx/完整率/磁盘守护） | 对 mao-perf 栈做 `--hours 0.05 --segment-minutes 1` 自检 |
| 8 | 新 CI（`.github/workflows/ci.yml` 已扩展）的 Linux 本地复刻；`experiments/rc2/ci/migration_check.py` **已写、未运行**（会 DROP 目标库 schema，只能对隔离实例运行）；`experiments/rc2/k8s/kind_verify.py` **尚不存在** | 复刻全部作业通过 |
| 9 | 独立审核、门禁矩阵更新（保留历史）、外部资源清单、打 `v2.0-rc.2` 标签 | 不修改门禁标准 |

| 10 | D-071：变异脚本覆盖已提交 `mutation_p0.json`、恢复文件写 CRLF；运行需 `PYTHONUTF8=1` | 输出路径参数化、`newline=""` |

## 6. 运行中的资源与恢复
* 容器：`mao-pg-test`（127.0.0.1:55432，PG 测试库）在运行；`mao-perf` 栈（M1 用，项目 `mao-perf`，随机密码，测试数据）状态以 `docker ps` 为准。`mao-sec-*` 已停止；`mao-jaeger` 是旧的已停止容器。用户自己的 Dify / FastGPT / starbucks 容器（共 24 个）**不要动**。
* 数据卷（均为测试数据，保留未删）：`mao-prodtest_pgdata`（v1.6 累积数据，M0b 用过）、`mao-prodtest_pgarchive`、`mao-bringup_pgdata`、`mao-bringup-stg_pgdata`、`mao-sec_pgdata`、`trivy-cache`。
* 没有后台实验任务或宿主进程在运行。Ollama 未运行：用户需从托盘重启 Ollama 应用；我之前启动的临时 `ollama serve` 已停止。
* 密钥文件（只记录位置，不记录值）在 scratchpad `C:\Users\ZhuanZ\AppData\Local\Temp\claude\d279cdcff0a26baf\211b334e-579a-4956-94e8-e0da066d11ef\scratchpad\`：`pgtest_pw`、`prod_pg`、`prod_app_pw`、`sec_pg`、`sec_app`、`*_admin_tok`。重启后可能被清理：`pgtest_pw` 丢失时需重建 `mao-pg-test`；其余测试栈可 `down -v` 后用新密码重建（属于测试数据）。

## 7. 恢复命令
```powershell
cd E:\AI\mao-v13
# Docker Desktop 必须在运行
$env:PYTHONPATH="src"; ..\multi-agent-observability\.venv\Scripts\python -m pytest -q -p no:cacheprovider tests/
```
```powershell
# PostgreSQL 套件（需 mao-pg-test 与密码文件）
$env:MAO_TEST_PG_URL="postgresql+psycopg://mao:<pgtest_pw>@127.0.0.1:55432/mao_test"; $env:MAO_TEST_PG_CONTAINER="mao-pg-test"; ..\multi-agent-observability\.venv\Scripts\python -m pytest -q -m pg tests/
```
```powershell
# 阻塞审计（应全部为 0）与变异检查（应为 7/7、3/3）
..\multi-agent-observability\.venv\Scripts\python experiments/rc2/async/audit_blocking.py --label check
..\multi-agent-observability\.venv\Scripts\python experiments/v1.6/mutation_check_r3.py
..\multi-agent-observability\.venv\Scripts\python experiments/rc2/async/mutation_check_p0.py   # 应为 6/6（先 $env:PYTHONUTF8="1"；会覆盖 mutation_p0.json，D-071，跑完 git checkout 恢复）
# P1 实验（隔离 PG；密码文件路径放环境变量）
$env:MAO_PGTEST_PW_FILE="<scratchpad>\pgtest_pw"; powershell -File experiments/rc2/async/p1/run_all.ps1 [-Only "scale,crash"]
```
```powershell
# 改造后性能 M1（构建镜像后，与 M0 同一流程）
docker build --target app -t mao:rc2-async .
..\multi-agent-observability\.venv\Scripts\python experiments/rc2/perf/perf_run.py --image mao:rc2-async --label m1-async --pyspy
```

## 8. 注意事项
* 补丁脚本用 Write 工具写文件，不要用 bash heredoc 传含 `\n` / `\\` 的 Python 字面量（D-031、D-063 已出过问题）。
* 变异脚本运行期间不要中断；如需中断，先确认没有残留 python 进程，再检查 `git status`、空文件和 `MUTATION` 标记。
* 门禁结论（rc.1：G-ENG PASS / G-SEC INCONCLUSIVE / G-OPS FAIL / G-ALG FAIL / G-PILOT NOT RUN）在 rc.2 结束前不更新；更新时保留历史。
* 所有面向用户的说明与报告使用中文。
