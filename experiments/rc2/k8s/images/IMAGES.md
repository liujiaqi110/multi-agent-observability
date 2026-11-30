# P4 测试基础设施镜像清单（2026-11-30）

用户授权从官方镜像仓库下载以下三个镜像，固定版本，不使用 latest。它们**只用于本机隔离的 kind / 监控验证环境**，不属于产品交付物，不对外暴露。

| 镜像 | 来源 | 选择理由 | digest | 大小（解压后） | 镜像创建时间 |
|---|---|---|---|---|---|
| `kindest/node:v1.33.1` | Docker Hub `kindest/node`（kind 官方） | kind v0.29.0 默认节点镜像，digest 与 kind v0.29.0 发布说明中固定的一致 | `sha256:050072256b9a903bd914c0b2866828150cb229cea0efe5892e2b644d5dd3b34f` | 451.8 MB | 2025-05-21 |
| `prom/prometheus:v3.4.1` | Docker Hub `prom/prometheus`（Prometheus 官方） | 3.x 稳定版，兼容仓库中的告警规则格式 | `sha256:9abc6cf6aea7710d163dbb28d8eeb7dc5baef01e38fa4cd146a406dd9f07f70d` | 119.9 MB | 2025-05-31 |
| `prom/alertmanager:v0.28.1` | Docker Hub `prom/alertmanager`（Prometheus 官方） | 与 Prometheus 3.x 兼容的稳定版 | `sha256:27c475db5fb156cab31d5c18a4251ac7ed567746a2483ff264516437a39b15ba` | 35.0 MB | 2025-03-07 |

## 安全扫描（Trivy，本地缓存漏洞库 2026-11-29，未联网更新）

原始结果：`trivy_kindest_node.json`、`trivy_prometheus.json`、`trivy_alertmanager.json`。

| 镜像 | CRITICAL | HIGH | MEDIUM | LOW | 构成 |
|---|---|---|---|---|---|
| kindest/node:v1.33.1 | 30 | 755 | 1122 | 349 | Debian 12.11 软件包：CRITICAL 10（2 个无修复）、HIGH 237（122 个无修复）；Go 二进制（kubelet、containerd 等）：CRITICAL 20、HIGH 518（2 个无修复） |
| prom/prometheus:v3.4.1 | 4 | 106 | 127 | 11 | 全部在 Go 依赖中；HIGH 中 4 个无修复 |
| prom/alertmanager:v0.28.1 | 2 | 95 | 116 | 6 | 全部在 Go 依赖中，全部有修复版本 |

结论与风险：
* 这些是约一年前发布的上游版本，用较新的漏洞库扫描，结果偏高属正常现象。**这些版本不得用于生产。** 生产环境的 Kubernetes 节点、Prometheus、Alertmanager 由运维方负责，应使用打过补丁的当前版本。
* 本轮只把它们用作本机隔离测试环境：kind 集群只监听 127.0.0.1，没有对外端口。
* 它们不计入产品镜像 `mao:rc2-*` 的安全门禁；产品镜像本身是 0 漏洞（`experiments/rc2/security/trivy_rc2_d073.json`）。
