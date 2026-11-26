# 开发进度与恢复断点

最后更新：2026-11-26（UTC+8）

## 环境（实际核实）
- Windows 11，Python 3.12.10，venv：`.venv`（`.venv\Scripts\python -m pip install -e ".[dev]"`）
- 前端：pnpm 11.27.1（`package.json` 中固定 `packageManager`；系统 npm 损坏未使用）
- 真实模型：DeepSeek API（用户在会话中授权使用；密钥仅来自环境变量 `DEEPSEEK_API_KEY`，未写入任何文件）
- Docker Desktop 29.5.2：`docker compose up -d --build` 已验证（PostgreSQL 16 + 独立真值库）

## 阶段状态
| 阶段 | 状态 | 证据 |
|---|---|---|
| P0 调研 + ADR | 完成 | docs/research/open_source_review.md, docs/architecture/adr-001.md |
| v0.1 Runtime | 完成 | tests/integration/test_runtime.py |
| v0.2 Trace SDK | 完成 | tests/unit/test_telemetry.py, OTLP 往返测试 |
| v0.3 观测平台 API/UI | 完成 | tests/integration/test_api_otlp.py, frontend/ |
| v0.4 评测引擎 | 完成（人工校准 NOT RUN：无人工标注） | evaluation/ |
| v0.5 故障注入 | 完成 | fault_injection/, test_isolation.py |
| v0.6 归因 | 完成 | attribution/, docs/reports/benchmark.md |
| v0.7 回放 | 完成 | replay/ |
| v0.8 Benchmark | 完成 | datasets/, benchmark/ |
| v0.9 回归门禁 | 完成 | experiments/gates.yaml, benchmark/gate.py |
| v1.0 交付 | 见 docs/reports/final_review.md | |

## 恢复命令
```powershell
cd E:\AI\multi-agent-observability
.venv\Scripts\python -m pytest -q                 # 离线测试（mock）
.venv\Scripts\python -m pytest -q -m real_model   # DeepSeek 真实模型测试（需密钥）
.venv\Scripts\python -m agent_observability serve # http://127.0.0.1:8000
docker compose up -d --build                      # Docker 部署
```

## v1.1 状态（2026-11-26）

- [x] P0 独立审核（子 Agent，v1.0）→ 21 项全部处理，见 `docs/reports/review_resolution_v1.1.md`；v1.1 二次独立审核已启动
- [x] P1 语义归因 + 5 个工作流 + 通用故障算子
- [x] P2 新基线、LLM 归因、消融
- [x] P3 Benchmark v2：dev2 150 / cal2 50 / eval2 500（冻结后生成，tag `v1.1-freeze` = ba05b39）
- [x] P4 预注册（`docs/reports/preregistration_v1.1.md`）；C0 `bm2-20261126T143110-bc1902`（含 LLM 基线）、C1 `bm2-20261126T143452-4f9490`；C2（DeepSeek 100 任务）运行中/见 statistics 报告
- [x] P5 浏览器 E2E、Ollama、Jaeger OTLP、并发、认证、留存、持久队列、Docker 复验、本地 CI 步骤
- [ ] P6 报告：statistics_v1.1、comparison_v1.0_v1.1、final_review_v1.1（依赖 C2 与二次审核结果）

恢复：`python experiments/report_v11.py --c0 bm2-20261126T143110-bc1902 --c1 bm2-20261126T143452-4f9490 --c2 <C2 run id 见 experiments/v11_c2.log>`
