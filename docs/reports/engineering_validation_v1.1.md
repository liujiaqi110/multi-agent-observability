# v1.1 工程验证记录（P5）

日期 2026-11-26，Windows 11 主机 + Docker Desktop 29.5.2。以下结果均为实际执行的输出摘录；未执行项单列。

| 项目 | 命令 / 方法 | 结果 |
|---|---|---|
| 浏览器自动化 E2E | `pytest -m browser tests/e2e/test_ui_browser.py`（Playwright 1.65 驱动本地缓存的 Chromium 149，服务端开启 API token） | **1 passed**。覆盖：输入 token → 选择样本并运行 → 拓扑节点 ≥5 → 时间线 canvas → 评测表 → 归因（真值行高亮）→ 记录回放 → 其余页面渲染；页面与控制台 0 个错误（排除预期的 401 资源日志）。首次运行发现 D-017 并修复 |
| Ollama 真实模型 | `pytest -m real_model tests/e2e/test_real_model.py -k ollama`（qwen2.5:7b，本地） | **1 passed**：travel → `plan`；RAG → `answered`，且 founded 与知识库一致；所有 LLM span 记录了 `qwen2.5:7b@<digest>` 与真实 token |
| DeepSeek 真实模型 | `pytest -m real_model -k deepseek` | **1 passed**（v1.0 已有；v1.1 未改动该路径） |
| 外部 OTLP 平台兼容 | Jaeger all-in-one 1.62.0（Apache-2.0）容器；`pytest -m docker tests/e2e/test_external_otlp.py` | **1 passed**：全部 span ID、父子关系、`mao.agent_id`/`mao.operation` 标签、消息 span link（作为额外 reference）、事件数（logs）经 Jaeger 自身查询 API 读回一致 |
| 外部平台：Langfuse / Phoenix | — | **NOT RUN**（未部署；Jaeger 作为第三方 OTLP 后端代表） |
| 并发稳定性（SQLite） | `tests/integration/test_concurrency.py`，N=40 与 N=150 | 40 并发 5.97 s、150 并发 22.16 s；全部 trace 完整有效、相互隔离、0 持久化失败、0 重复导出 |
| 并发稳定性（PostgreSQL / Docker） | 40 个并发 `POST /api/runs`（dev2 混合工作流与故障） | `{"http_200": 40, "valid_traces": 40, "workflow_match": 40, "wall_s": 5.42, "persistence_failures": 0}` |
| 认证 | 单元测试 + Docker 实测 | 无 token → 401；Bearer / X-API-Key 正确 → 200；`/api/health` 免认证；OTLP 接收端同样需要 token |
| 端口暴露 | `docker compose ps` | `127.0.0.1:8000->8000/tcp`（只绑定回环地址） |
| 数据留存 | `test_retention_blanks_or_deletes_old_traces`；CLI `mao retention --days N --mode payloads|delete`；启动时按 `MAO_RETENTION_DAYS` 执行 | payloads 模式清空输入输出与消息载荷、保留结构；delete 模式级联删除 |
| 持久化任务队列 | `test_jobs_survive_restart` | 进程“死在”运行中的任务在重启后重新入队并完成（attempts=2）；超过 2 次标记 failed |
| 数据库迁移 | 在 v1.0 的 PostgreSQL 卷上启动 v1.1 | 增量迁移成功：`traces.workflow` 列与 `jobs` 表已创建，30 条旧 trace 保留 |
| Docker E2E | `MAO_E2E_BASE_URL=http://127.0.0.1:8000 MAO_E2E_TOKEN=… pytest tests/e2e/test_end_to_end.py` | **4 passed**（针对容器内的 PostgreSQL 实例） |
| CI 工作流检查 | GitHub Actions **未运行**（按授权边界不推送远端）。改为在全新克隆上用干净容器执行 `ci.yml` 中 `test` 任务的步骤 | `python:3.12-slim`：ruff 通过；`142 passed, 2 skipped, 3 deselected`（跳过：未构建前端时的 UI 托管测试、容器内无法访问 Jaeger）；`audit` 与 `audit2` 均 passed。`node:22-alpine`：`pnpm install --frozen-lockfile && pnpm build` 成功。Linux 下的浏览器 E2E 步骤与 `regression-gate` 任务：**NOT RUN**（需要联网安装 Playwright 浏览器 / 远端 main 分支） |
| YAML 结构 | `yaml.safe_load(.github/workflows/ci.yml)` | 2 个 job（test 8 步、regression-gate 4 步） |

## 未完成 / 阻塞

- GitHub-hosted CI：需要推送到远端，未获授权 → NOT RUN。
- 多用户权限（角色、按项目隔离）：未实现；当前只有单一共享 token。
- 留存策略只有天数阈值，没有按数据类别的精细策略，也没有加密存储。
