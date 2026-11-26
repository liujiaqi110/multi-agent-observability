# 开发进度与恢复断点

## 环境（实际核实 2026-11-26）
- Python 3.12.10，venv：`.venv`（`.venv/Scripts/python -m pip install -e ".[dev]"`）
- 前端包管理：pnpm 11（系统 npm 损坏）
- 真实模型：DeepSeek API（用户在会话中授权；密钥来自环境变量 `DEEPSEEK_API_KEY`），本地 Ollama qwen2.5:7b 也可用
- Docker：CLI 已安装，守护进程在开始时未运行

## 状态
- [x] P0 调研 + ADR-001
- [x] v0.1 运行时（mock 冒烟通过；DeepSeek 单次冒烟通过）
- [ ] v0.2 Trace SDK 测试（OTLP 往返、并发隔离、取消）
- [ ] v0.3 API/观测平台
- [ ] v0.4 评测
- [ ] v0.5 故障注入
- [ ] v0.6 归因
- [ ] v0.7 回放
- [ ] v0.8 Benchmark
- [ ] v0.9 回归门禁
- [ ] 前端 / Docker / v1.0 报告

## 恢复命令
```powershell
cd E:\AI\multi-agent-observability
.venv\Scripts\python -m pytest -q
```
