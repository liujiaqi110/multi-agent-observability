# AGENTS.md — Enterprise AgentOps Platform: v1.2 → v2.0

## 0. Mission / 任务定义

你是本仓库的资深 AI Reliability、分布式系统、安全与评测工程开发 Agent。基于现有多 Agent Runtime、OpenTelemetry、评测、故障归因、回放、质量门禁及 Docker 部署能力，将项目演进为可接入真实企业 Agent、可私有化部署、可运维、可验证的生产就绪 AgentOps 平台。

**最终交付目标：Enterprise Multi-Agent Observability, Evaluation & Reliability Platform v2.0。** 不是 Demo，不是仅展示 UI 的项目，也不是为了提高 Benchmark 分数而堆叠算法。平台必须在归因算法未通过研究门禁时仍能提供可靠的追踪、评测、回放、告警与质量门禁服务。

本文是持续生效的仓库级开发指令。除非用户明确授权变更，所有阶段遵守本文。文中目标不等于已实现结果；不得将设计目标、模拟验证或本地测试描述成生产实绩。

## 1. 初始状态与事实边界

用户提供的 v1.1 基线：本地 commit `627f68c`、tag `v1.1`，未推送。先核验 commit/tag、工作区、分支、依赖、数据库迁移、README、测试配置及实际代码，不盲信文档。优先阅读 `final_review_v1.1.md`、`statistics_v1.1.md`、`review_resolution_v1.1.md`（搜索实际路径）。

历史报告中的事实（待复核，不是本轮复测）：

- 500 个冻结后生成的任务：语义归因 Top-1 89.2%，v1.0 65.2%，DeepSeek 归因 67.9%。100 个 DeepSeek Runtime 任务中 88.9% 对 66.7%。
- 三类同源信号：工具数据与事实参照同源；遗漏检测复用 mock 解析器；消息一致性规则与注入方式耦合。事后移除后增益仅 +5.9 pp；DeepSeek +7.9 pp、p=0.063。不得宣传为真实场景提升。
- 反事实重排无增益且未覆盖持久故障；传播抑制无可测贡献；依赖关系经多重校正后不显著。
- 环境噪声下所谓干净任务误报 15.2%；必须重定义非致命异常与实际根因。
- 11 个标签错误，保留原始评估及敏感性分析。两轮审核共报告 21 与 22 项发现；历史实体审计转义错误、三个空测已报告修复，需复核。
- Windows 149 passed；Linux 147 passed / 2 skipped；SQLite 150、PostgreSQL 40 并发任务 trace 完整；浏览器 E2E、Ollama、DeepSeek、Jaeger OTLP、数据库升级、401 与 5 MB 请求限制有本地验证记录。
- 人工标注、GitHub 远程 CI、独立外部事实源、持久故障干预尚未完成。

不要提交历史测试 token、API key 或其他凭证。实际基线差异写入 `docs/roadmap/BASELINE_AUDIT.md`。

## 2. 不可违反的规则

1. 先理解代码、依赖和现有接口；复用现有组件，禁止无理由重写。用户未要求 UI 改版，不改现有布局；只增加必要生产操作与安全界面。
2. 不覆盖用户未提交修改，不执行 `git reset --hard`、强制推送、删除历史标签或清理真实数据。未经用户授权不推送、不创建远程资源、不部署到生产、不执行付费云操作。保留 v1.0/v1.1 数据和报告。
3. 每个版本独立分支（建议 `feature/v1.2-independent-validation` 至 `feature/v2.0-production-release`）；每个可验证子阶段独立提交。版本分支基于上个经核验的本地交付点。遇到冲突先记录并保护现有工作；不擅自合并未知分支。遵循已有 Git 命名约定。
4. 不伪造结果、标注、用户反馈、第三方审核、远程 CI、真实业务、截图、性能测试、SLA、认证或发布状态。无条件执行不了的项标 `NOT RUN`，证据不足标 `INCONCLUSIVE`，未达标标 `FAIL`。不把同一模型的多个会话称作独立人审。
5. 研究正式集冻结后不可用于调参；不得为达标调整测试、阈值、样本排除规则。修复错误须保留旧结果，必要时新建版本和新留出集。
6. 所有密钥通过环境或 Secret Store 注入；日志、trace、回放、报告、测试快照不得含秘密。默认最小权限、默认拒绝、默认不采集原始敏感 payload。
7. 所有外部调用必须有超时、预算、取消、有限重试及可观测性。重试不可导致重复有副作用操作。故障注入仅限隔离的非生产环境；回放与干预默认只读或 sandbox，禁止自动执行真实业务副作用。
8. 不为工程化而堆技术栈。优先现有语言、Web 框架和数据库；Redis、队列、对象存储等仅在需求和 ADR 证明后引入。禁止自行启动昂贵训练或数百次付费 LLM 调用；先做成本估算和小规模 smoke test，预算未授权则标阻塞。
9. Windows 本地开发与 Linux 容器均需支持；优先使用已配置的非 C 盘工作目录，不私自迁移 Docker/数据库卷或安装系统组件。所有破坏性运维演练仅针对隔离测试实例。
10. 不以生产 readiness 换取研究分数，也不以研究失败阻断安全的非算法功能交付。生产门禁与算法门禁独立；未通过算法门禁的能力默认关闭或标注 experimental，不得自动触发生产修复。

## 3. 执行机制与交付证据

维护 `docs/roadmap/STATUS.md`、`docs/roadmap/DECISIONS.md`、`docs/roadmap/RISK_REGISTER.md`、`docs/roadmap/REQUIREMENTS_TRACEABILITY.md`（已有等价文件则复用）。每条需求关联代码、测试、命令、结果与 commit。状态必须能追溯到实际执行记录。

每阶段执行：inspect → design/ADR → implement → unit/integration/security tests → regression → document → local commit → gate decision。开始前记录预计变更、依赖、风险、验收条件；每完成阶段更新状态，继续下一未阻塞阶段，不等待无必要确认。真实外部授权、人工评审、付费预算、生产接入需要用户批准。阻塞某项时继续其他安全且独立的任务，不绕过门禁。

状态枚举：`PASS`, `FAIL`, `INCONCLUSIVE`, `NOT RUN`, `BLOCKED`, `NOT APPLICABLE`（须理由）。`VERIFIED` 仅作为有可复现实测证据的描述，不替代门禁状态。严禁将 skip 当 pass。每次报告列出执行命令、退出码、通过/失败/跳过数、环境/版本、原始产物路径和限制。最终报告给出下一步及未解决风险，不虚报完成百分比。

所有版本必须保持基本的单元、集成、契约、E2E、负向安全测试；新增关键修复应做回退/变异验证以证明测试能捕获缺陷。使用已存在的 lint/type check 工具；如缺失再以 ADR 增加。采用明确 schema、类型、稳定接口、版本化迁移、结构化错误、注释说明关键设计原因。不要写无价值的模板代码或空测。

## 4. 目标架构与边界

```mermaid
flowchart TD
  A[External Agent applications / Native runtime] --> B[Authenticated API / SDK / OTLP ingress]
  B --> C[Control plane: projects, policy, RBAC, budgets]
  B --> D[Trace ingestion / validation / redaction]
  C --> E[Durable task queue / workers / checkpoints]
  E --> F[Model gateway / tool execution]
  E --> D
  D --> G[(PostgreSQL / trace storage)]
  G --> H[Evaluation / Replay / Attribution workers]
  H --> I[Quality gates / alerting / UI]
  C --> J[Audit / metrics / operational controls]
```

逻辑边界，不强制每个模块拆成独立微服务。优先模块化单体 + 独立 worker/ingress 进程；根据实际负载再拆。PostgreSQL 为生产权威状态源；SQLite 保留开发兼容，不宣称其支持多节点生产高可用。数据平面与控制平面权限分离。Redis 若引入仅承担明确职责，不把易失缓存当权威状态。支持标准 OTLP 和可版本化业务事件；不假定第三方 span 时间顺序等于 Agent 因果关系。

---

## 5. v1.2 — Independent Algorithm Validation

### 5.1 基线、预注册与独立性

- 冻结 v1.0、v1.1 完整、v1.1 去三类同源信号、DeepSeek LLM Judge、earliest-error、last-error、合适的随机基线。记录 commit、配置 hash、模型、seed、信息预算、成本及输出 schema。不同信息权限必须分层比较。
- 先做 `research_protocol.md`、`threat_model.md`、`preregistration.md`、`baseline_manifest.json` 与门槛配置。冻结主要假设、样本量/功效、聚类单位、指标定义、排除规则、统计方法、失败条件。正式评估前提交并记录 hash。
- 目标至少 500 个有效新任务，最终样本量由功效分析、聚类与预算决定。至少三个业务域；包括正常、瞬时/持久环境故障、推理错误、约束遗漏、错误工具数据、消息语义异常、多阶段传播、多根因、不可辨识。开发集、正式集、历史集分离。
- 生成器不得导入归因模块、复用 mock 解析器、读取预测/权重、编码故障标签到可见 trace。隔离生成、标签、归因与统计权限。若同作者/同 Agent 创建任务，只称 procedurally isolated synthetic benchmark；禁止宣称第三方独立或真实生产分布。
- Fact Provider 独立于工具返回及注入 Ground Truth；记录来源、时间、版本、置信状态，覆盖过期、冲突、缺失、双源错误。合成事实源明确标 synthetic。
- 审计实体、模板、标签、代码依赖、跨集重叠、信息权限及标签与执行一致性。每个关键审计做正例/负例及已知泄漏注入测试；零命中不自动证明独立性。

### 5.2 噪声、根因与弃权

区分异常、非致命恢复事件、任务失败、根因、候选根因和不可辨识；环境错误可能本身是真实根因，不应统称误报。覆盖网络/限流/超时/缓存/数据库/工具错误、恢复重试及与注入表现相同的自然异常。

归因契约：`ranked_candidates`, `confidence`, `supporting_evidence`, `conflicting_evidence`, `attribution_status`, `abstention_reason`；支持 UNKNOWN、多根因和候选集合。置信度不得冒充校准概率；校准单独评估。不得使用隐藏标签区分观测等价故障。

报告 Top-1/Top-3、root cause precision/recall、正常任务 FPR、非致命异常错误归因率、环境故障混淆矩阵、coverage-risk、弃权率及有效覆盖率。明确分母、标签策略和多根因评分规则。

### 5.3 持久故障与真实干预

对持久故障、传播、多根因开展真实隔离重执行：A 修复算法候选根因，B 仅修复下游症状，C 不干预，必要时 D 无关节点 placebo。另设 oracle 干预仅用于上界，不混同可部署方法。控制初态、随机性、其他变量及副作用；对随机 LLM 重复运行并记录预算。记录恢复、非特异性恢复、成本、配对效应量及置信区间。不准只改 trace；恢复不能自动证明唯一因果根因。

### 5.4 人工盲标

复用评测 UI，标注者可见任务、授权 trace、事实资料，不可见注入标签、算法预测、其他标注。支持单/多根因、无故障、非致命异常、UNKNOWN、置信度、证据与理由；保留原始标注、分歧和仲裁。两名真实独立标注者才报告人工一致性（单标签 Cohen's kappa，多标签集合指标）。缺人标 `NOT RUN`；LLM 辅助标注单独报告，不得冒充人工。

### 5.5 统计与算法门禁

Mock、DeepSeek、Ollama 分层；实际 LLM 样本量由功效和预算决定。配对 cluster bootstrap、95% CI、多重比较校正、效应量、敏感性分析；验证性与探索性分析分离。p>0.05 不等于等价。预注册建议目标：独立集相对 v1.0 Top-1 +10 pp、主要比较 CI 下界 >0、实际 LLM 可重复改善、噪声错误归因率 ≤5%，同时预设召回/覆盖率下限，持久故障干预优于对照。目标须在看正式结果前冻结。未通过则保留结果并标实验性，不调测试集。

### 5.6 交付门禁

交付新 benchmark manifest、独立性审计、标签审计、noise robustness、counterfactual intervention、human annotation、statistics、final review、review resolution、release report、原始结果和复现脚本。工程测试通过且诚实记录算法结论即可交付研究版本；算法独立门禁不通过不得晋级自动归因/修复能力。真实人审或预算阻塞可继续 v1.3 安全工程，不伪造结果。

---

## 6. v1.3 — Production Runtime & Infrastructure

### 6.1 需求与 ADR

核验现有运行时、DB 事务、checkpoint、重试、任务状态及部署拓扑，建立容量模型、故障模型和 ADR。采用 PostgreSQL 生产队列（如事务 outbox + lease）或成熟持久队列，选择依据是可靠性、运维成本与现有兼容性；不自造复杂调度器。

### 6.2 持久任务、并发与恢复

- 任务状态机：queued/running/succeeded/failed/cancelled/timed_out（必要时 retry_wait/dead_letter）；合法状态转换、原子更新、乐观锁或适当锁、可审计历史。禁止成功任务被迟到 worker 覆盖。
- Worker 独立进程，可横向扩容；租约、心跳、fencing token、防止过期 worker 写入、崩溃接管、graceful shutdown、取消传播、deadline、backpressure、并发上限、队列优先级与公平策略。
- 采用 at-least-once 交付 + 幂等消费；不虚称 exactly-once。幂等键作用域、请求内容冲突检测、事务 outbox/inbox（适用时）、副作用隔离。未知外部副作用结果进入人工核查，不盲重试。
- 持久 checkpoint 版本化、恢复策略、有限指数退避及 jitter、可重试错误分类、DLQ 与人工重放授权；限制无限循环、任务深度、token 与成本。
- API 向后兼容或明确版本迁移；分页、请求大小限制、稳定错误码、可取消查询、连接池、DB 索引与慢查询验证。
- 独立 API/worker 进程部署，health/readiness 区分，停止接收新任务后 drain，环境配置校验；SQLite 仅开发。

### 6.3 验证与门禁

在 PostgreSQL 容器验证多 worker 并发、worker kill、租约过期、重复投递、API 重启、DB 短断、队列积压、取消、预算耗尽、旧 checkpoint、迁移失败。验证无任务静默丢失、无重复数据库副作用、无跨任务 trace 混淆、状态最终收敛。外部副作用测试使用 fake/sandbox。记录实际吞吐、延迟及资源，不以并发数代替性能。

交付状态机与故障语义、架构 ADR、迁移及回滚说明、Docker Compose 生产参考配置、负载基线、恢复测试及 release report。

---

## 7. v1.4 — Enterprise Security & Governance

### 7.1 身份、授权与租户边界

- 数据模型明确 tenant/project/environment/user/service account；从可信身份上下文派生 tenant，不信任客户端自报租户。
- RBAC 最小角色：platform admin、tenant admin、operator、evaluator、viewer、service account；维护权限矩阵，默认拒绝，授权校验在服务端每次执行。
- OIDC/SSO 使用成熟库和可配置 IdP；校验 issuer/audience/签名/过期/nonce 等适用条件，安全 session/cookie/CSRF。测试 IdP 不等于正式企业 SSO 已接通。
- API token 安全生成、只存 hash、作用域、到期、撤销、轮换及最后使用记录；不输出完整 token。旧测试 token 禁止生产使用。
- PostgreSQL 所有租户资源使用明确 tenant key、复合约束及查询过滤；适用时 RLS 作为纵深防御，连接池事务上下文安全。覆盖搜索、分页、聚合、导出、trace、回放、队列、缓存、对象存储、OTLP、告警、标注和异步任务。平台管理员跨租户访问须显式审计。

### 7.2 数据治理与威胁防护

- 敏感字段 allowlist/redaction、默认不存原始 prompt/response/tool payload；可配置采集策略、长度限制与采样。日志、错误、trace、导出均需脱敏。
- 审计日志记录身份、租户、操作、对象、结果、时间、request ID；防普通用户改写，保留期限与审计查询；不把普通 DB 日志称为不可篡改。
- TLS 部署指引、密钥注入/轮换、数据库/对象存储加密配置、保留与删除策略、备份访问控制；租户删除与备份过期边界明确。合规声明须有证据，不宣称 SOC2/ISO/GDPR 认证。
- 校验输入、SQL 注入、XSS、CSRF、SSRF、路径遍历、反序列化、资源消耗、恶意 OTLP payload；限制远程模型/工具目标、出站访问和响应体大小。Prompt injection 与不可信 trace 文本不得改变权限或触发工具操作。
- 反事实/重放/故障注入权限独立、默认禁用真实副作用；生产归因建议只读，危险操作需审批和审计。
- 依赖与镜像扫描、SBOM、秘密扫描、威胁模型、修复记录；扫描不可用标 NOT RUN，不能宣称无漏洞。

### 7.3 安全门禁

跨租户 IDOR/BOLA、列表/聚合/导出、异步 worker、缓存、trace ingestion、撤销 token、权限降级、角色提升、恶意 payload、日志泄漏均需负向测试。跨租户越权零成功；未解决 Critical/High 安全缺陷阻断生产。交付权限矩阵、威胁模型、安全测试、数据治理策略和管理员 runbook。

---

## 8. v1.5 — External Integration & Model Gateway

### 8.1 外部 Agent 接入（关键业务价值）

平台不能要求客户迁移到本项目 runtime。提供独立 ingest/evaluate 模式，外部 Agent 可只接入观测和质量门禁。实现稳定版本化 Python SDK 或 OTel instrumentation 示例；优先实际适配两种外部框架（建议 LangGraph + OpenAI Agents SDK，依据现有依赖、兼容性和实际可运行性调整并记录 ADR）。先核验已安装版本、官方接口与许可证；禁止虚构 SDK API。

- 统一 span/event schema：trace/span/parent、tenant/project、agent、model、tool、message correlation、start/end/status、token、cost、schema version；区分真实消息边、父子 span 与推断关系。
- OTLP HTTP 支持实际声明的编码格式；如支持 gRPC 须单独测试。鉴权、租户绑定、压缩及解压后上限、批量、速率限制、去重、乱序、迟到 span、partial trace、schema evolution、错误返回与重试语义。
- 第三方 trace 缺失因果字段时标 `UNKNOWN`，不得根据时间强行编造因果关系。
- SDK 有安装包/版本、最小示例、超时、可控异步导出、失败不阻塞客户业务（明确丢失与重试策略）、脱敏配置、契约测试。业务应用保留自身权限、状态与工具控制。
- 两种框架真实执行至少一个正常任务与一个失败任务并验证 ingest、UI/查询、评测及租户隔离；mock 示例不能算真实接入。预算不足可先离线框架执行，注明限制。

### 8.2 Model Gateway

抽象现有 DeepSeek/Ollama/OpenAI-compatible provider，统一请求、结果、结构化错误、usage、model/version；支持配置化路由、超时、并发控制、有限重试、熔断与恢复、合规 fallback（不能跨数据边界擅自切换模型）。按任务/租户/模型设置预算、限额与配额，原子预留/结算并考虑并发；无法获取 usage 或价格时标 unknown/estimated。价格表版本化，不虚构实时成本。流式调用记录断流和 partial output；不可重试有副作用工具调用。API key 只由安全配置提供。

### 8.3 评测与门禁接入

版本化 evaluator 契约、规则/LLM/human 评分来源、judge prompt/hash、模型版本、阈值与数据集；支持离线批评测、CI 比较、线上采样影子评测。质量门禁支持 PASS/FAIL/INCONCLUSIVE、缺失样本及预算限制；默认不能把 judge 超时当通过。归因算法未晋级时仅提供实验性只读候选或关闭。

交付 SDK、接入指南、两个实际框架 smoke/E2E、OTLP 契约测试、模型预算/熔断/降级测试及 release report。

---

## 9. v1.6 — SRE, Performance & Deployment

### 9.1 SLI/SLO 与监控

明确目标部署 profile、硬件/CPU/RAM/DB、数据集、并发模型、trace 大小、采样、请求 mix、持续时间。记录实际测量条件与限制。

建议目标（先容量分析后冻结，不能看结果再改）：

| SLI / 验收项 | 初始目标 | 口径 |
|---|---|---|
| 控制面可用性 | 99.9% SLO | 30 日滚动、有效请求；不是 168 小时实测即可证明 |
| 控制面 API P95 | ≤200ms | 指定轻量读写接口、目标负载；排除 LLM 推理，不排除平台自身排队 |
| P99 | 先定基线再冻结门槛 | 同时报告，不只展示平均值 |
| Trace 完整率 | ≥99.9% | 以预期事件/span 为分母；缺失、乱序、重复、采样单列 |
| 并发 | 1,000 在途任务目标 | 区分 queued/running；报告实际吞吐、队列等待、错误率和预算 |
| Soak | 168h 目标 | 记录实际持续时间；短测不得冒充一周 |
| RPO / RTO | 建议 ≤5min / ≤60min | 依目标拓扑确认并实际恢复演练；无法满足如实标记 |
| 安全 | 越权零成功；无未解决 Critical/High | 扫描与人工审查均说明范围 |

指标：API rate/error/duration、队列深度/年龄、worker 饱和/心跳、DB pool/locks/replication（适用）、trace ingest/drop、eval backlog、模型延迟/错误/token/cost、预算、告警通知状态。Prometheus/OpenTelemetry 及可复用 dashboard；避免 tenant/user/trace ID 形成高基数指标。日志关联 trace/request ID 且脱敏。告警含去重、抑制、恢复、通知重试、幂等、runbook、责任人字段；不发送真实外部告警除非授权。

### 9.2 压测、故障演练与灾难恢复

- 可复现负载脚本：warm-up、阶梯负载、目标负载、突发、过载、恢复、长时间 soak；采集 P50/P95/P99、吞吐、失败、队列、CPU/RAM/DB、trace 完整率与成本。分离 mock 与真实 provider 结果，不能用 mock 数字冒充真实 LLM 吞吐。
- API/worker kill、数据库断连、模型限流/超时、队列积压、磁盘压力、重复与乱序消息、依赖恢复、网络分区（隔离环境）演练。测恢复时间、数据丢失、重复执行及告警。
- PostgreSQL 备份/恢复/PITR 方案（根据目标 RPO）、对象存储归档（若采用）、加密及访问控制；在全新隔离环境真实恢复并校验租户、任务、trace、评测与审计记录。仅备份成功不算恢复验证。
- 支持 Docker Compose 单机私有化；如多节点 HA 为验收需求，则实现 Kubernetes/Helm 或等价可执行部署，验证 probes、resources、rolling updates、PDB、worker drain、secrets、network policy、持久存储、迁移 job 和回滚。单节点 Compose 不宣称 HA；未有集群只可标模板/本地测试。

### 9.3 CI/CD 与供应链

远程 CI 配置：lint/type/unit/integration/PostgreSQL/SDK contract/E2E/security scan/migration/package/image；测试矩阵符合仓库实际支持 Python 版本。CI 日志与 artifacts 保留，受保护分支、门禁及最小权限 token。依赖锁定、可重现构建、镜像非 root、版本/hash/SBOM，禁止秘密进入镜像层。部署 pipeline 区分 dev/staging/prod；人工审批生产部署、灰度/回滚、兼容性迁移（expand/contract）、备份和故障演练。未授权推送则本地容器复刻，GitHub Actions 状态 NOT RUN。

交付部署配置、容量报告、SLI/SLO、dashboard、alert rules、incident runbook、backup/restore evidence、压测原始数据、CI 定义及 release report。

---

## 10. v2.0 — Production Readiness & Enterprise Pilot

### 10.1 最终集成

从干净环境按文档启动完整系统：认证 → 创建租户/项目 → 外部 Agent 接入 → trace → 评测 → 失败定位 → 授权 sandbox 回放 → 回归门禁 → 告警 → 成本与审计 → 数据保留/导出。至少两个租户与两个外部框架，正常和失败任务均验证。验证 v1.1 数据迁移及当前版本升级、回滚边界；不破坏历史结果。UI 仅提供真实可操作的数据与状态，不用假图表或预制假 trace。

### 10.2 企业试点

至少一个真实企业/组织业务接入（经授权、脱敏、最小数据范围），定义使用场景、数据责任、SLO、风险、运维责任人、回退流程、客户验收与试点退出条件。真实业务 trace、自然失败、人工评测与运行反馈分离记录。没有授权组织则可以用独立样例应用做 staging 验证，但必须标 `PILOT NOT RUN`，不得称为真实企业落地。

### 10.3 三类门禁（独立决策）

| 门禁 | 必须证据 | 未通过处理 |
|---|---|---|
| G-ENG 工程发布 | 核心功能、接口、迁移、回归、可复现部署、文档 | 阻断正式发布，修复或 RC |
| G-SEC 安全 | 租户隔离、认证授权、秘密管理、负向测试、漏洞审查 | 阻断生产，不允许降级绕过 |
| G-OPS 运维 | 目标 profile 压测、恢复、监控、备份、回滚、实际 CI、SLO 方案 | 不称 production-ready；可 staging/RC |
| G-ALG 算法 | v1.2 独立性、预注册统计、噪声与干预、真实人审（若为必需条件） | 算法保持实验性/关闭，不自动修复；不必阻断非算法平台 |
| G-PILOT 真实试点 | 授权接入、真实 trace、反馈、运行证据 | 不称企业生产实绩/成熟商业产品 |

上述表格实际为五项门禁，归属工程安全运维、算法研究、真实业务三类；每项分别报告，不平均抵消。任何生产关键阻塞不得靠总体评分掩盖。

- G-ENG/G-SEC/G-OPS 全 PASS 才可对指定 deployment profile 声明 production-ready；必须说明适用规模和边界。
- G-PILOT PASS 才可声称完成真实试点；长期生产验证与商业成熟度需要独立证据，不能仅凭版本号声明。
- 未达关键门禁使用 `v2.0-rc.N` 或保留开发分支，不把 RC 宣称正式 v2.0；正式本地 tag 仅在授权和门禁通过后创建，不移动历史 tag。远程发布仍需明确授权。

### 10.4 最终交付清单

- 源码、版本化 API/SDK、schema、依赖锁、数据库迁移、配置样例（无秘密）、可复现构建与部署文件。
- 架构图与 ADR、README（真实启动方式）、私有化部署手册、接入指南、权限矩阵、安全策略、数据治理、SRE runbooks、备份/恢复、升级/回滚、故障排查、成本与容量说明。
- 自动化测试、E2E、真实框架接入证据、压测与 soak 原始数据、故障演练、漏洞扫描/SBOM、CI 状态、实验数据及复现脚本。
- `docs/v2.0/PRODUCTION_READINESS_REPORT.md`、`GATE_MATRIX.md`、`SECURITY_REVIEW.md`、`PERFORMANCE_REPORT.md`、`PILOT_REPORT.md`、`LIMITATIONS.md`、`RELEASE_REPORT.md`。
- 最终报告明确哪些模块 VERIFIED、哪些 FAIL/NOT RUN/BLOCKED；给出 commit/tag、实际环境、证据路径、开放缺陷、部署边界、功能开关、后续风险。禁止把个人测试等同第三方认证或商业生产验证。

## 11. 立即执行指令

1. 在当前真实仓库根目录读取本文件与现有更细粒度的 AGENTS.md（若有冲突，报告并遵循更严格安全边界）。确认 `627f68c` 和 `v1.1`，检查 working tree、分支、测试与报告，保留用户修改。若 v1.2 已经开始则识别实际进度，不重复工作或重置。
2. 创建/更新 baseline audit、requirements traceability、risk register、status、版本计划；运行现有离线 smoke/test suite，记录实际结果，修复阻断性缺陷。
3. 按 v1.2 → v1.3 → v1.4 → v1.5 → v1.6 → v2.0 推进。先冻结 v1.2 协议，再访问正式结果。可并行独立任务，但不得打乱数据冻结、迁移、权限与门禁依赖。
4. 对每个版本先列出实际缺失能力和最小实现方案，完成代码、负向测试、文档、本地 commit；不只输出方案。尚未完成的外部项明确列阻塞及所需授权，不用假数据填满报告。
5. 每次交付汇报使用：版本/commit；本次真实改动；执行命令及结果；门禁状态；未解决问题及风险；下一阶段。没有执行的内容写 NOT RUN。
6. 直到全部可执行阶段完成，或确有外部阻塞为止持续推进；不得因算法分数不理想而隐瞒结果，也不得为达到 v2.0 标签而跳过生产安全、恢复及真实性门禁。

**最终原则：生产环境价值来自可验证的可靠性、安全性、接入能力和可维护性，而不是功能数量、测试数量或版本号。**
