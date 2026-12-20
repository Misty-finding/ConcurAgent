# S4｜仅在证据充分且目标未覆盖时允许补测一次

**场景：** 仓库自有样例的首个用例只在主线程更新。程序确认采集完整后，另一个已登记入口才有补测价值。这里只设计本地任务状态和对账。使用合成收据、临时 SQLite、离线响应和计数替身；不操作业务服务或真实运行库。

[路线图](../module-intake.md) · [回执规则](s1-contracts.md) · [下一步 S5](s5-batch.md)。`C/` 为 `src/concuragent/`，`I/` 为 `C/domains/concurrency/intake/`。

## S4a｜把判断写成不做 I/O 的函数

新增 `I/decision.py` 与 `tests/unit/test_intake_decision.py`。输入为同一计划的控制组与采集组、已用轮次、当前版本、未用入口、剩余额度、取消状态。输出 `Decision(action, reason, previous_ref)`。先核对归属与两组的构建和入口一致性，再使用 `classify`。按优先级依次判断：

| 首个命中的条件 | 动作 |
|---|---|
| 归属不符、快照或计划变化 | 拒收，不继续执行 |
| 在途、结果未知或清理未完成 | `reconcile`；取消也要收取已有终态，禁止新动作 |
| 已取消、控制组失败、无效或不完整采集 | `stop` 或 `handoff`，保留原始原因 |
| 采集已覆盖 | `review`，交程序复核；无告警不能触发额外试验 |
| 首轮采集有效但未覆盖，仍有不同的已登记入口且额度和时间足够 | `propose_followup`，允许提出新计划，未授权执行 |
| 没有其他入口、已是第 2 轮、额度不足或无输入证据 | `handoff`，列出仍缺的条件 |

覆盖一个组合反例：单线程且采集截断，只能交人工；控制组也不是一次独立补测。重启读取同一对回执，决定不变。

## S4b｜事务内认领轮次，事务外推进

1. 新增 `C/storage/migrations/011_intake.sql`（若编号已用取下一号）。旧迁移有摘要校验，不能改写。建议 `intake_items` 存送测项身份、项目、源快照、初始总预算、期限、取消状态；`intake_rounds` 存 item_id、round_no、来源回执、计划摘要、client_key、run_id、进度。轮次限 1/2，主键 `(item_id, round_no)`，client_key 和已绑定的 run_id 分别唯一。计划摘要是内容约束，不能靠改摘要为同一轮再插一行。
2. 新 `C/storage/intake.py`：`reserve_round` 通过 [transaction](../../src/concuragent/storage/db.py) 原子检查首轮收取、归属、期限与剩余额度，并登记稳定 client_key。重复相同请求返回原行；同轮不同内容拒绝。事务外用 [start_agent](../../src/concuragent/runtime/start.py) 恢复或创建 Run，再条件绑定。崩溃在“创建后、绑定前”时查原 client_key，不能另起一次。不存在已核实结果时不得据此补测。
3. `C/budget/remote.py`、`C/runtime/start.py`：总额度只分配一次，第二轮最多使用第一轮封账后的余额，扣除已用、在途与未知用量；还要减去已使用轮次和经过的时间。未对清的费用保留占用。不能靠恢复、取消或换运行 ID 重置。
4. 新 `C/app/intake_rounds.py`：编排判定、申请第二轮和等待批准。原作业与原回执不可覆盖；新运行有自己的计划和票据。沿用 [JobStore](../../src/concuragent/storage/jobs.py) 和 [单次报告复算](../../src/concuragent/reports/diagnosis.py)，保留每 Run 至多一个 Job。跨轮只通过受信索引读取同项目、同送测项下核验过的来源。
5. 新 `tests/integration/test_intake_rounds.py`：两个调度者同时申请第二轮、重启重复送达、旧批准、取消、余额不足、同轮换计划。计数替身从接收端记录真实调用次数，不能只查表内行数。故障样例证明挂起、对账和恢复不重复调用。

```powershell
uv run --offline --locked pytest -q tests/unit/test_intake_decision.py tests/integration/test_intake_rounds.py tests/integration/test_remote_budget.py tests/integration/test_jobs.py -m "not docker and not live and not jvm"
```

**停止线：** 最多初测、补测各一轮，每轮内部是一对控制/采集观察。上限不等于必须跑满。未知动作只对账，审批被拒即停止，不自动重试。

S4 已接入 [批次命令](s5-batch.md#本地操作)。首轮结果必须经单 Run 报告回读，且已消费原作业收据；同一次构建的完整观测显示 `target_not_covered` 时，程序才检查未用入口、剩余 Token、剩余轮次和共同期限。第二轮有独立的 Run、冻结计划和票据。恢复、启动及 Worker 领取时重核首轮原件与引用；汇总也重新校验链路。原件缺失时保留已发生的第二轮记录，并将送测项标为待对账，不计有效完成。分析引擎清理失败同样待对账，即便观测本身已覆盖目标。人工计划可预先写在清单的 `followup`，也可在报告列出缺口后，通过 `advance <批次> --followup-item <送测项> --followup-proposal <提案 JSON>` 送入。固定脚本选择下一个未用入口；Agent 看到首轮缺口和剩余入口，再自行提出引用。

如果模型调用状态未知，保留账本占用和请求 ID。只有取得供应方用量凭据后才运行 `concuragent reconcile <request-id> <实际-token> --state-dir <状态目录>`；账务对清本身不产生测试证据，也不会重发请求。JVM 轨迹截断、工具缺失和回收未确认仍保留在报告。离线测试用计数替身覆盖了两轮观察、冲突计划、恢复到同一个 Run、过期或旧票据、取消、拒绝及断线对账；真实工具链上，ScoreBook 的首接和重复项已分别完成一次覆盖反馈补测（`e1` → `e2`），见 [实测记录](live-acceptance-2026-12-20.md)。
