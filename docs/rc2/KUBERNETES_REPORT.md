# rc.3 Kubernetes / Prometheus / Alertmanager 验证报告（2026-11-30）

脚本：`experiments/rc2/k8s/kind_verify.py` + `kind_extra.py`。每次运行使用独立的一次性 kind 集群 `mao-kindv`，只监听 127.0.0.1，结束后自动删除。
测试基础设施镜像（固定版本、digest、Trivy 扫描结果）见 `experiments/rc2/k8s/images/IMAGES.md`。kind v0.29.0，节点镜像 `kindest/node:v1.33.1`（Kubernetes v1.33.1），Helm v3.18.4。
**单节点 kind 只做功能验证，不等于生产高可用。**

## 运行记录（全部保留，不覆盖）

| 运行 | 镜像 | 结论 | 说明 |
|---|---|---|---|
| r1 | `mao:v2.0-rc.2` | 未开始 | `kind load` 加载 postgres 失败（D-077b，测试工具问题） |
| r2 | `mao:v2.0-rc.2` | **FAIL** | API 崩溃循环 → **D-077** |
| r3 | `mao:v2.0-rc.2` | 中断 | 测试脚本误判 `/metrics` 返回 401（实际是有意的鉴权）；安装、安全上下文、连接预算 PASS |
| r4 | `mao:rc3-dev` | 11 PASS / 2 FAIL | 发现 **D-078**、**D-079**、**D-080**；租户隔离 FAIL 是脚本用了不允许通过 API 提交的任务类型 |
| r5 | `mao:rc3-dev2` | 12 PASS / 2 FAIL | 回滚 FAIL 为脚本误判（等待了正在终止的旧 Pod）；告警 FAIL 是故障注入方法错误（用 `psql -d mao` 执行管理命令） |
| r6（聚焦） | `mao:rc3-dev2` | 回滚 PASS，告警 FAIL | 发现 **D-081**：数据库一断，未就绪的 Pod 不再出现在抓取目标中 |
| **r7（聚焦，本轮最后一次）** | `mao:rc3-dev2` | **全部 PASS** | 告警全流程验证通过 |

镜像 `mao:rc3-dev2` 构建自提交 `2bf2160`。该提交之后 `src/` 没有变化，D-081 只改了 chart 和告警规则，所以 r7 验证的就是 `v2.0-rc.3` 的代码。

## 验收项与证据

| 验收项 | 结论 | 证据（运行 / 数据） |
|---|---|---|
| 实际部署与启动 | PASS | r5/r7：Helm 安装 14–22 s；迁移 Job 成功；PostgreSQL、API、worker 全部 Ready |
| 非 root、只读根文件系统、能力集、seccomp | PASS | r5/r7：从运行中的 Pod 读取 UID 10001；向根文件系统写入失败（只读）；`capabilities.drop: [ALL]`；seccomp 为 `RuntimeDefault` |
| 资源限制 | PASS | 每个容器都有 requests/limits（API、worker 上限为 2 CPU / 2 Gi） |
| 数据库连接预算 | PASS | 预算 api 2×2×(8+4+3) + worker 2×(4+2+3) = 78 ≤ max_connections 200；实际打开 15 个客户端连接 |
| 健康 / 就绪探针 | PASS | health 200、ready 200；匿名访问 `/metrics` 返回 401；`metrics_reader` 令牌读 `/metrics` 200，读 `/api/traces` 403 |
| 网络隔离（NetworkPolicy，kindnet 会实际执行） | PASS | 允许的命名空间 39/39 成功；其他命名空间 0/5 成功（全部被拦截） |
| Worker 横向扩容 | PASS | r5：40 个 2 s 任务，2 个 worker 用 25.5 s，4 个 worker 约 2 倍提速，4 个 worker 都领到了任务 |
| 滚动更新 | PASS | r5：`helm upgrade` 15.2 s，期间连续探测 585 次，失败 0 次 |
| Worker Drain | PASS | r5：删除正在执行 20 s 任务的 worker Pod，20.5 s 内退出，任务成功且未被重复执行（attempts 1） |
| Pod 异常终止与恢复 | PASS | r5：强杀（grace 0）一个 API Pod，替代 Pod 约 5 s 就绪，期间探测 0 失败；强杀持有任务的 worker，租约过期后任务被接管并成功完成 |
| 回滚 | PASS | r6/r7：`helm rollback` 后配置恢复（保留天数 30），Deployment 滚动完成 |
| 多租户隔离（真实 Service、令牌鉴权、PostgreSQL RLS） | PASS | r5：A 读自己的任务和 trace 均为 200；B 读 A 的任务、trace 均为 404，列表中看不到 A 的 trace，取消 A 的任务返回 404；B 向 A 的 trace 写 OTLP 被拒（写入 0、拒绝 1）；无令牌请求返回 401 |
| Prometheus 指标采集 | PASS（需显式配置） | r7：两个 API Pod 目标均为 up，11 条规则全部加载，使用 `metrics_reader` 令牌（存放在 Secret 中）。**chart 默认 NetworkPolicy 下抓取会被阻断**（r4–r7 均有 `prometheus_scrape_default_policy` 记录），需要设置 `networkPolicy.metricsFromNamespaceLabel`（D-079） |
| 告警触发 | PASS | r7：数据库拒绝连接，60 s 时两个 Pod 的 `mao_db_up` 均为 0，`MaoDatabaseDown` 在 105.7 s 时投递 |
| 告警投递 | PASS | 集群内 webhook 接收端收到 Alertmanager 的通知 |
| 去重 / 分组 | PASS | 条件持续 275.7 s，只发出 2 次 firing 通知；两个 Pod 的告警合并在同一条通知里（group_by alertname，repeat 2 m） |
| 恢复 | PASS | 恢复连接后 41.8 s 收到 resolved 通知；API 重新就绪；故障期间没有误发 `MaoApiScrapeFailing` |

## 本轮发现并修复的缺陷（详见 `docs/rc2/DEFECTS_RC2.md`）

* **D-077（高）**：chart 用空卷覆盖了 `/tmp/prom`，Kubernetes 下 API 崩溃循环。rc.1/rc.2 的 Helm 部署都不可用，rc.1 以来从未真实部署过。
* **D-078（高）**：抓取指标只能使用平台管理员令牌。新增 `metrics_reader` 角色。
* **D-079（中）**：默认 NetworkPolicy 阻断 Prometheus。新增可选放行配置，默认关闭。
* **D-080（高）**：`/metrics` 鉴权依赖数据库，数据库宕机时 `MaoDatabaseDown` 无法触发。新增可选的抓取令牌哈希（不查库），并增加 `MaoApiScrapeFailing` 告警。
* **D-081（高）**：未就绪的 Pod 会从抓取目标中消失。新增 `publishNotReadyAddresses` 的指标 Service，并增加 `MaoApiTargetsMissing` 告警。

## 限制

* 单节点 kind，不验证多节点调度、节点故障、生产存储和高可用 PostgreSQL。
* 告警只实测了 `MaoDatabaseDown` 一条规则的端到端流程；其余 10 条规则只验证了加载和结构，没有逐一触发。
* 只投递到隔离的 webhook，没有向真实外部渠道（邮件、IM、PagerDuty）投递，属于 NOT RUN。
* 测试基础设施镜像存在已知 CVE（见 IMAGES.md），只用于本机隔离环境。
* 由于 E: 移动硬盘的问题，Docker 在本轮多次只读（见 HANDOVER），kind 验证是在硬盘恢复后完成的。
