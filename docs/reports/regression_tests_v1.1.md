# v1.1 回归测试报告

最终代码 commit `8a50b15`（之后只有文档提交）。

| 套件 | 环境 | 命令 | passed | failed | skipped | 未运行（deselected） |
|---|---|---|---|---|---|---|
| 离线全量（unit + integration + e2e，mock） | Windows 本机 | `python -m pytest -q` | 149 | 0 | 0 | 3（real_model、browser、docker 标记的测试，另行运行） |
| 离线全量 | Linux 容器 `python:3.12-slim`，全新克隆 | 同上 | 147 | 0 | 2（未构建前端时的 UI 托管测试；容器内无 Jaeger） | 3 |
| 浏览器 E2E | Windows，Playwright 1.65 + Chromium 149 | `pytest -m browser tests/e2e/test_ui_browser.py` | 1 | 0 | 0 | — |
| 外部 OTLP（Jaeger 1.62） | Windows + Docker | `pytest -m docker tests/e2e/test_external_otlp.py` | 1 | 0 | 0 | — |
| 真实模型 DeepSeek / Ollama | Windows | `pytest -m real_model tests/e2e/test_real_model.py` | 2 | 0 | 0 | — |
| Docker E2E（PostgreSQL，带 token） | 本机 → 容器 | `MAO_E2E_BASE_URL=… MAO_E2E_TOKEN=… pytest tests/e2e/test_end_to_end.py` | 4 | 0 | 0 | — |

## 测试数量变化

v1.0：73 项离线测试 → v1.1：149 项（新增 `test_v11.py`、`test_v111_regressions.py`、`test_concurrency.py` 及 e2e 新用例）。

## 回归测试有效性（变异验证）

`scratchpad_mutate.py` 依次回退修复或重新引入泄漏，再运行对应测试：

| 修复 | 回退后 |
|---|---|
| IR-004（无可删项时不降级） | 测试失败 ✓ |
| IR-011 / R2-011（瞬时错误不被上游值异常抑制） | 测试失败 ✓ |
| IR-017（runner 路径的标签泄漏） | 测试失败 ✓ |
| R2-014（通知幂等比较整个请求） | 测试失败 ✓ |

其余 IR 测试的有效性以二次独立审核的判定为准（IR-002/003/007/008/012/013/020 的测试经审核者回退验证有效）。

## 不稳定测试

全量测试 7 次中出现 1 次未记录名称的失败。单独测量“三个并行检索时间重叠”断言在 300 次运行中失败 2 次（Windows 墙钟粒度），判定为最可能原因，改为基于事件序号的断言（300 次 0 失败），之后连续 4 次全量全绿。无法 100% 证明那次失败就是该用例（D-024）。

## v1.0 历史集回归

v1.1 代码重跑 v1.0 test 集（40 任务 × 3 seed）并与 v1.0 最终运行比较：gate PASS，所有指标差值为 0。
