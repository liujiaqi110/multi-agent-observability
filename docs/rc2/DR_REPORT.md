# rc.2 P3 WAL 归档与时间点恢复（PITR）演练报告

日期：2026-11-30。脚本：`experiments/rc2/dr/pitr_drill.py`，复用 `deploy/dr/` 中的 `pg-start.sh`、`archive-wal.sh`、`base-backup.sh`、`restore-pitr.sh`。
原始结果：`experiments/rc2/dr/pitr_drill_20261130T130418.json`；日志：`pitr_drill_20261130.log`。
环境：独立 compose 项目 `mao-pitr`，生产 profile，PostgreSQL 16，当前提交的代码，单台 Windows 宿主机 + Docker Desktop。演练结束后，项目自己的容器和卷已全部清理。

## 结论：PASS（单机演练范围内）

| 项 | 目标 | 实测 | 结论 |
|---|---|---|---|
| 连续 WAL 归档 | 开启 | `wal_level=replica archive_mode=on archive_timeout=60`，归档命令为 `mao-archive-wal` | PASS |
| 全量备份 | 可用 | 1.7 s，5.3 MB（`/archive/base/20261130T050330Z`） | PASS |
| 误删后恢复到误删前时间点 | 与快照完全一致 | 两个租户（dr-a、dr-b）的 work_items、traces、spans（524）、evaluations（132）、audit（85），数量和内容哈希全部与快照 S1 相等；恢复 + 重放 6.0 s，promote 2.6 s | PASS |
| 数据丢失（主库容器和数据卷被销毁）后恢复到最新状态 | RPO ≤ 300 s，RTO ≤ 3600 s | RPO 14.5 s（写入的标记 20 个，恢复到 8 个，丢失 12 个，每秒写 1 个），RTO 19.2 s（数据库恢复 + 重放 5.3 s，到 API 就绪共 19.2 s） | PASS |
| 销毁前核验 | 卷身份与备份可恢复 | 卷 `mao-pitr_pgdata` 的 compose 项目标签为 `mao-pitr`；第一次时间点恢复成功之后才执行销毁 | PASS |

逐租户核对：
* 误删阶段删除了租户 dr-b 的 traces 和 work items。时间点恢复后 dr-a、dr-b 都完整（各 26 条 trace、6 个任务）。
* 恢复到最新状态后只有 dr-a，这与恢复点位于误删之后一致，误删操作本身也被重放了。
* 审计日志 85 条，哈希与误删前一致。

## 限制（不能据此推出更强结论）

1. **RPO 只有一次采样。** 归档间隔为 60 s，理论最坏情况约 60 s 加上归档复制耗时，仍低于 300 s，但最坏值没有被实测。
2. **归档与数据库在同一台宿主机、同一块磁盘上**（Docker 数据盘位于 E: USB 移动硬盘，见 HANDOVER 第 5.0 节）。本演练模拟的是“容器 + 数据卷丢失”，**不是整台宿主机丢失**。生产环境必须把归档复制到异地（`docker-compose.prod.yml` 注释中已说明），而异地复制在本次 NOT RUN。
3. 单机 Docker，不是生产 HA，不涉及备库切换。
4. 数据量较小（数百个 span），恢复耗时不能按比例外推到大库；大库的 RTO 需要用生产规模的数据实测。

## 对门禁的影响

G-OPS 中“RPO 5 min 未满足 / WAL 归档与 PITR 未验证”一项，在单机 profile 下更新为 **PASS**（有上述限制）。异地归档仍为 NOT RUN。
