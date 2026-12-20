# 2026-12-20 模块送测真实验收

验收代码为 `b530bea`，计划与离线记录见 `8422ed0`。本轮仅执行仓库登记的 ThreadCase 与 ScoreBook，未接业务环境。Docker Server 29.8.2（Linux），使用本机 Java 17 镜像 `concurflow-cct:java17-live`，镜像 ID 为 `sha256:f0c2c9500d5173d175034e83aedeb27dd1412911365a7297541071c4f433f8d2`。容器禁网、不拉取镜像。RAPID 为 `2319146d8afa1f44fb849a21cb7c271a1324d596`，使用 HB；插桩 JAR 和引擎包摘要见本地 `toolchain.json`。

**S2 真实链路通过。** [清单](s2-acceptance.json) 的 6 项均完成一对控制和采集。每对使用相同构建和入口，两个 attempt 独立。报告逐对从原件回读，回放没有新增作业。以下“未复现”只针对本次轨迹。

| 样例 / 入口 | 覆盖 | RAPID HB 与程序复核 |
|---|---|---|
| ThreadCase `t01` | 已覆盖 | 确认冲突，`increment` 第 9、10 行 |
| ThreadCase `t02` | 已覆盖 | 共同监视器对照，本次未复现 |
| ScoreBook `e2` | 已覆盖 | 确认冲突，`recordPoint` 第 7、8 行 |
| ScoreBook `e3` | 已覆盖 | 共同监视器对照，本次未复现 |
| ScoreBook `e1` | 未覆盖 | 只有单线程访问 |
| ScoreBook `e4` | 未覆盖 | 两线程访问不同实例 |

截断和清理故障仍由离线替身测试覆盖，真实链路未人为注入故障。

**S3 真实选例通过。** 通过配置的 Responses 端点调用 `gpt-6.2-sol`，只在两份登记样例上选例。四项均先调用源码读取，再提交一份带引用的计划；ThreadCase 的首接、重复项都选 `t01`，ScoreBook 都选 `e2`。四张票据分别核对并批准，四项均确认本次冲突。服务端账本合计 8 次请求、9,826 Token，全部结清。四项都在首轮覆盖，Agent 本轮没有触发补测。

**S4 真实补测通过。** 固定脚本组对 ScoreBook 的首接和重复项均走 `e1 → target_not_covered → e2 → confirmed`。程序用前轮已收取的真实原件触发提案，每个第二轮有独立计划、Run 与审批票据；核对了来源摘要、不同入口、共用期限和剩余额度。重放和重复推进未新增作业。前轮原件缺失和引擎清理失败的异常路径由全仓离线回归验证。

**S5 三组质量对照完成。** 每组同为两份登记样例，各一次组内首测和一次重复；入口集合、目标和预算一致。样例先前已登记，组内首测不代表从零接入新模块。三组共 12 个送测项、14 对观测。在这个小型正例集上，未观察到漏检或未决；共同监视器对照结果单列在 S2，表中不能据此估计三组的误确认率。机器耗时是 Worker 区间之和，模型调用、审批等待与人工耗时均另计。

| 组 | 首接 / 重复有效数 | 总有效数 | 实际轮次 | Worker 耗时 | 模型请求 / Token |
|---|---:|---:|---:|---:|---:|
| 人工提案 | 2/2 · 2/2 | 4/4 | 4 | 12.00 秒 | 0 / 0 |
| 固定脚本 | 2/2 · 2/2 | 4/4 | 6 | 18.04 秒 | 0 / 0 |
| Agent | 2/2 · 2/2 | 4/4 | 4 | 12.75 秒 | 8 / 9,826 |

按约定，人工计时未知，人工小时、每人工小时有效完成数及提效比例留空。两种样例的四项试验不能代表其他模块的自主选例成功率。

本机状态目录：`.concuragent/intake-live-20261220-e077b1f7`（不入 Git）。其中有 `state.sqlite3`、各 Run 原件、`s2-result.json`、`s3-selections.json`、三个 `s5-*-result.json`、`s5-score.json` 和逐轮 `s5-rounds.jsonl`。20 个作业均已终结，20 次 Worker 开始对应 20 次结束；验收后未发现带 `concuragent.attempt` 标签的遗留容器。

离线复算：

```powershell
$intakeEvidence = '.concuragent/intake-live-20261220-e077b1f7'
uv run --offline --locked concuragent intake-batch report s2-local-acceptance --state-dir $intakeEvidence --json
uv run --offline --locked python evals/intake.py --state-dir $intakeEvidence (Join-Path $intakeEvidence 's5-design.json')
```
