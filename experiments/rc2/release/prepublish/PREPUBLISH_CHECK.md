# v2.0-rc.3 公开发布前检查（2026-11-30）

结论：**发布未执行（停止并报告）。** 没有发现真实密钥泄露，但存在发布阻断项和一个未完成的检查项。

## 1. 密钥扫描（Gitleaks，本地已有镜像，默认规则 + 仓库 `.gitleaks.toml`）

| 范围 | 结果 | 原始数据 |
|---|---|---|
| 发布分支 `feature/v2.0-production-release` 的全部 84 个提交 | 39 条发现，逐条核对后**全部为误报** | `gitleaks_history.json` |
| 当前工作区（约 127 MB） | 同样 39 条，全部为误报 | `gitleaks_tree.json` |

逐条核对（generic-api-key 规则）：
* 34 条：ZAP 扫描报告中的 URL `http://api:8000/...`，主机名为 `api`；
* 4 条：kind 日志中 `"api_killed": "<Pod 名>"`，例如 `mao-api-5d49678bcb-h5f75`；
* 1 条：`src/agent_observability/queue/handlers.py:79` 代码中的 `item.tenant_key, ...`。

## 2. 未完成的检查

* “按内容比对本机测试密码 / 令牌文件，确认这些值没有进入任何提交”这一步被本机权限系统拦截（判定为可能泄露敏感信息），**没有执行**，也没有绕过。目前只有 Gitleaks 规则扫描作为依据。是否需要补做，由用户决定。

## 3. 个人信息

* 提交作者：85 个提交全部是 `MAO Dev Agent <dev-agent@localhost>`；仓库中没有用户邮箱。
* Windows 用户名（已替换为 `<user>`） 出现在 4 个文件的本机路径中：`docs/roadmap/HANDOVER.md`（含本机测试密钥文件的存放路径，不含内容）、`experiments/rc2/perf/runs/otlp-profile-head-20261130.txt`、`experiments/rc2/release/full_suite_d075.txt`、`experiments/v2.0/logs/bringup_prod_run1_FAIL.out`。公开发布前是否脱敏，由用户决定。

## 4. 发布阻断项

1. **没有配置任何 git 远端**：本 worktree 与主仓库 `E:\AI\multi-agent-observability` 的 `git remote -v` 都为空，本会话没有可用的“已授权 GitHub 目标仓库”信息。
2. **本机没有安装 GitHub CLI（`gh`）**，无法通过命令行创建仓库或 Release。
3. 创建公开仓库并推送属于公开发布，属于不可撤回的对外操作。需要用户提供或确认：目标仓库地址、仓库可见性、推送范围（建议只推送 `feature/v2.0-production-release` 分支和 `v2.0-rc.1/2/3` 三个标签），以及是否先处理上面第 2、3 节。

## 5. 其他安全状态（来自 GATE_MATRIX rc.3）

产品镜像 pip-audit 0、Trivy 0；没有未修复的 Critical/High 产品缺陷；第三方安全审查 NOT RUN（用户暂缓）。

## 6. 第二轮审核（用户授权公开发布之后，2026-11-30）

* **密钥内容比对**（用户授权，仅在本地执行）：本机 15 个测试密码 / 令牌文件的内容，在 `git rev-list --all` 可达的全部提交中命中 **0** 次，在工作区命中 **0** 次。比对只输出计数，密钥值没有被输出、记录或上传。
* 三个标签 `v2.0-rc.1/2/3` 都是发布分支的祖先，第 1 节的历史扫描（84 个提交）已经覆盖它们。
* 没有超过 20 MB 的大文件；没有提交依赖目录（node_modules、vendor、site-packages、dist）；没有二进制包；源码中没有第三方版权或许可证声明。
* **脱敏**：4 个文件中的 Windows 用户名替换为 `<user>`（共 14 处）。按用户要求**不重写 Git 历史**：这些路径仍然存在于之前的提交中。它们只是本机路径，不含任何凭证。
* 仓库**没有 LICENSE 文件**：许可证选择属于法律决定，不在本次授权范围内，没有添加。没有许可证时，公开代码默认保留全部权利。
* **结论：没有发现阻断公开发布的真实凭证、敏感业务数据或未经授权的第三方源码。**

## 7. 远端 CI 第 1 轮修复（2026-11-30，运行 46375271203，提交 b29137e）

用户通过 GitHub 连接器读取的实际日志：security 与 image 两个作业失败；6 个作业通过；helm 因依赖 image 被跳过。
* **security**：Gitleaks 扫描 87 个提交（59.08 MB），39 条发现，退出码 1。本地用完全相同的镜像 `zricethezav/gitleaks:v8.28.0`，在完整克隆上用完全相同的命令复现，数字一致。
  * 逐条分类：34 条 ZAP 报告 URL、4 条 Pod 名、1 条代码；git 模式与目录模式各 39 条，**未知发现 0 条**；
  * 修复：新增 `.gitleaksignore`，只包含这 78 个精确 fingerprint（git 模式 39 + 目录模式 39），CI 通过 `--gitleaks-ignore-path` 引用；
  * 没有关闭扫描，没有按规则或路径排除，没有改退出码。任何新发现仍会使扫描失败。
* **image**：`.github/workflows/ci.yml` 中依赖清单的备用命令因多层引号转义出现 `SyntaxError`。生产镜像没有 pip（D-055），所以第一条 `pip freeze` 必然失败。
  * 修复：改为 `experiments/rc2/ci/image_freeze.py`，通过标准输入交给镜像里的 python 执行；新增校验：至少 20 行，包含 fastapi / SQLAlchemy / psycopg，不包含项目自身；
  * 本地在干净克隆构建的镜像上验证：46 个包，与此前审核的清单完全一致，pip-audit 无已知漏洞。
  * Trivy 在 CI 上尚未执行到，结论以远端实际结果为准。
* 本地验证时自动下载了 CI 固定版本的 Gitleaks 镜像 `zricethezav/gitleaks:v8.28.0`。
* 推送前本地预跑 security 作业后续步骤：pnpm audit（high）无已知漏洞；Trivy config 命令传入两个目标会报错 `multiple targets cannot be specified`，CI 本来也会在这一步失败。已拆成对 `/src/deploy` 和 `/src/Dockerfile` 各调用一次，本地两次均为 exit 0（本地使用 latest 镜像加缓存的检查规则，CI 使用 0.69.1）。
* helm 作业（第 1 次运行因依赖 image 被跳过）：其中的 kind 部署步骤本身无法运行（`kind_verify.py` 缺少必填参数 `--out`，CI 机器上也没有本地构建的镜像），并且用户已禁止进一步的 Kubernetes 验证。因此收窄为 `helm lint` + `helm template` + 渲染不变量测试（D-077 / D-081），Kubernetes 实测证据以本地 kind r5/r7 为准（`docs/rc2/KUBERNETES_REPORT.md`）。

## 8. 远端 CI 第 2 轮修复（运行 46376911870 / 46376912386，提交 b769683）

* 结果：**security 作业通过**（第 1 轮修复生效：Gitleaks 白名单 + Trivy config 拆分 + pnpm audit）；**unit 作业失败**，image 和 helm 因此被跳过；integration、sdk-contract、postgres、migrations、browser-e2e 通过。
* unit 失败原因：第 1 轮新增的 `experiments/rc2/ci/image_freeze.py` 使用 `%` 格式化，违反 ruff UP031。这是开发者疏忽：写完后漏跑了代码检查。
* 修复：改为 f-string，脚本输出不变（46 个包）。推送前用 `experiments/rc2/ci/local_ci.py` 在本地完整复刻所有非 Docker 作业，10 项全部通过（`experiments/rc2/ci/local-20261130-round2/`）。
* 这是授权范围内的最后一轮修复；之后无论远端结果如何，都按实际状态报告。
