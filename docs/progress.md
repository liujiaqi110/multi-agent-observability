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

## v1.1 断点（2026-11-26，因用量上限中断）

已完成：
- v1.0 打标签 `v1.0`；独立 reviewer 子 Agent 审核完成 → `docs/reports/independent_review_v1.0.md`（21 项：2 high / 11 medium / 8 low，**尚未修复**）
- 通用故障算子 `fault_injection/operators.py`、model_error 注入（LLM 输出钩子）
- 场景框架 `scenarios/`（travel/rag/code/data/approval），运行器按 workflow 分发，DB 增量迁移
- 语义归因 `attribution/semantic.py`（含消融）、新基线 `attribution/baselines.py`、LLM 归因 `attribution/llm_attr.py`
- v2 数据集生成器 `benchmark/datasets_v2.py`（dev2=150、cal2=50 已生成），runner `benchmark/runner_v2.py`

进行中 / 下一步（按顺序）：
1. 修 `scenarios/code.py` 第 122-128 行 bulk 折扣正则（"bulk discount for orders of N"），并修 `run_tests` 容差（期望值四舍五入到 4 位，容差应为 0.005）
2. 确认 `scenarios/base.py::find_numbers` 正则已改为排除 ID 内数字；重跑 `$TEMP/rundev2.py dev2` 检查干净样本误报
3. 逐项修复 independent_review 发现（先 IR-001 反事实需挂注入器、IR-002 invalid_args 参数别名、IR-007 门禁按任务配对、IR-008 用 Clopper-Pearson/Wilson CI、IR-015 认证）
4. 写测试 → 冻结（算法+gates_v2.yaml+预注册假设）→ 之后再写 `datasets_v2_eval.py`（新模板/实体/机制，500 任务）→ 运行 Mock + DeepSeek LLM 基线
5. P5：Playwright UI E2E、Ollama 测试、Jaeger OTLP 兼容、认证/留存/持久队列/并发
6. P6 报告

恢复：`cd E:\AI\multi-agent-observability; .venv\Scripts\python -m pytest -q`（v1.1 WIP 提交前最后一次全量为 73 passed）
