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

## v1.1 状态（2026-11-26，完成）

全部阶段完成，见 `docs/reports/final_review_v1.1.md`。运行：C0 `bm2-20261126T143110-bc1902`（含 DeepSeek LLM 基线）、C1 `bm2-20261126T143452-4f9490`、C2 `bm2-20261126T143921-8ac332`。冻结 tag `v1.1-freeze`。两轮独立审核：`independent_review_v1.0.md`、`independent_review_v1.1.md`；处理：`review_resolution_v1.1.md`。

重新生成报告：
```powershell
.venv\Scripts\python experiments/report_v11.py --c0 bm2-20261126T143110-bc1902 --c1 bm2-20261126T143452-4f9490 --c2 bm2-20261126T143921-8ac332
.venv\Scripts\python experiments/exploratory_v11.py bm2-20261126T143110-bc1902 --out docs/reports/exploratory_c0_v1.1.md
```
