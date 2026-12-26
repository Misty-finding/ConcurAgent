# S5｜批量汇总与测试人效对照

**目的：** 让测试工程师看到整批模块哪些测到了、哪些需要接手。开发时只用本地清单、临时数据库、合成回执及归档回放，不连接实际业务系统。前置：[S4](s4-follow-up.md) 已支持按送测项恢复。[返回技术方案](../module-intake.md)。

路径 `C/` 为 `src/concuragent/`。第一版只做单机顺序处理和两种报告，复用已登记模块，清单中不接受外部地址、命令、凭据或隐含授权。

## S5a｜清单只管索引，报告仍由原件复算

| 文件 | 新增或修改内容 |
|---|---|
| 新 `C/app/intake_batch.py` | `parse_batch` 校验批次 ID、送测项 ID、登记模块、目标和运行上限；`advance_batch` 按输入顺序逐项推进，记录等待、阻断和完成，等待批准的项不占 Worker；取消停止新调度，继续收取已发生结果 |
| `C/app/agent_cli.py` | 只做命令注册与分派。先交付本地清单检查和报告视图，真正推进仍按 S2–S4 的计划批准与预算约束执行。尚无该命令时不要在 README 中把草案写成用法 |
| `C/storage/intake.py` | 同批次同条目只认领一次；重启按稳定 item_id 和原 Run 恢复。同键换输入提示冲突，不能创建两个外部动作。保留失败项，不能只拉取已完成 Run |
| 新 `C/reports/intake_batch.py` | `summarize_item` 从每轮 `report` 复核结果取值；`render_batch` 生成结构化 JSON 与 Markdown。只按受信索引访问有权查看的同项目记录，不接受用户给的跨项目工件引用 |
| 新 `tests/integration/test_intake_batch.py` | 混合成功、等待、无效、未覆盖、未决和重复提交；首项失败后其余项仍可见，断线回放不调用模型、引擎或执行器 |

**建议展示（合成示例，非实测）：**

| 送测项 | 已发生的事 | 目标场景 | 给人的下一步 |
|---|---|---|---|
| A | 首轮单线程，第二轮有效，已清理 | 已覆盖，本次未复现 | 查看入口、目标、原件与范围 |
| B | 已返回，采集截断，已清理 | 无法判断 | 检查缺失记录，不计有效完成 |
| C | 尚待批准 | 尚未执行 | 核对计划，不能计入通过 |

开发者单项卡列快照、入口、来源、真实运行条件、支持与反对证据、结论范围。测试团队批次卡还要显示未启动和待对账项。禁止把几个不同实例或版本的证据凑成同一次见证。

## S5b｜独立计算，不靠模型评分

新 `evals/intake.py`，参考 [旧评分器](../../evals/p5.py)，不在旧报告里追加默认值。按实验组、批次、送测项和轮次逐行保存。人工耗时由计时表录入，缺失写 null，不用 Worker 耗时替代。评分端持有预期结果，模型看不到标签。新 `tests/eval/test_intake.py` 用以下例子验证分母和失败路径：

- 计划 3 项，A 补测后有效，B 未决，C 未启动。若全组人工实际投入 30 分钟，则有效完成 1/3、每人工小时 2 项。A 初测和补测不重复计数。人工时间未知或为零时人效不可计算。
- 同一组用例分别走人工、固定脚本和 Agent，给相同机器预算、入口、停止条件与判定规则。首次接入、重复送测分列；记录人工准备、审核、纠错、复核，另计等待和机器耗时。
- 对已知正例漏检、已知保护对照误确认、未决、需人工接手分别计数。只测了模拟工具就写模拟；没有真实模型结果就不报模型增益。

```powershell
uv run --offline --locked pytest -q tests/integration/test_intake_batch.py tests/eval/test_intake.py
```

**验收：** 批次清单与结果数对得上，原件能回查，整批重放零新执行。对比三组的有效模块数、人工小时和质量数据，保留未通过的项目和原因。

## 本地操作

从仓库根目录执行。以下使用 [ScoreBook 清单](s5-example.json) 和临时状态目录，只准备人工计划供审核。

```powershell
$batchState = Join-Path ([IO.Path]::GetTempPath()) ("concur-batch-" + [guid]::NewGuid())
uv run --offline --locked concuragent intake-batch check docs/intake/s5-example.json --json
uv run --offline --locked concuragent intake-batch advance scorebook-demo --manifest docs/intake/s5-example.json --state-dir $batchState --json
uv run --offline --locked concuragent intake-batch report scorebook-demo --state-dir $batchState
```

`check` 校验清单结构；`advance` 在仓库中核对登记材料并冻结计划；`report --json` 回读单项原件并列出各轮的计划、回执、用量、等待和机器时间。Markdown 视图包含待批票据、所选入口、来源区间和原件摘要。重启后沿用批次 ID 与状态目录，不需要重复提交清单。同键改清单会产生冲突。状态目录及其原件保留到报告与评测核完为止。

需要跑已授权的登记样例时，首次 `advance` 必须明确传 `--execute-samples` 并准备已核对的工具链；预览状态不能转成执行凭证。审核 `approval.intake` 后对该轮运行 `concuragent approve <Run ID> <action_hash> --state-dir <状态目录>` 或使用 `deny`。对批次，批准命令只保存票据；下一次 `intake-batch advance <批次>` 才推进。有第二轮时再次审核。Agent 组需要显式可信模型配置；后续推进仍使用原方案中的模型配置和上限。相关运行条件见 [诊断范围](../diagnostic-scope.md)。

使用 `intake-batch cancel <批次>` 撤销待批票据并阻止新动作。之后可以用 `report` 看当时的状态；仍有旧作业待收取时，再用 `advance` 收取。清理或用量未知的项仍归为待对账。

## 三组复算

准备三个不同批次 ID，分别使用 `manual`、`script`、`agent` 组。三份清单的送测项、目标、预算、入口集合、快照及首接/复测标识要一致。脚本和 Agent 清单省去人工计划与补测提案。评分设计文件只交给评分端，例如：

```json
{
  "schema_version": 1,
  "evidence": "synthetic",
  "truth": {"shared-points": "positive"},
  "arms": [
    {"group": "manual", "batch_id": "manual-demo", "timing": []},
    {"group": "script", "batch_id": "script-demo", "timing": []},
    {"group": "agent", "batch_id": "agent-demo", "timing": []}
  ]
}
```

`timing` 每条包括 `item_id`、`round`、`preparation`、`approval`、`correction`、`review`。单位为秒；第 0 轮可记运行前的人工准备，也用于未启动项。实际无耗时填 0，未知填 null；空计时表仍能复算质量和状态，人效为 null。

```powershell
uv run --offline --locked python evals/intake.py --state-dir $batchState design.json
uv run --offline --locked python evals/intake.py --state-dir $batchState --jsonl design.json
```

默认输出各组、各阶段的有效数与人工小时，以及人工接手、漏检、误确认和未决数。`--jsonl` 导出按送测项和轮次拆分的记录，供独立核对。

## S4–S5 验收记录

修复后 Windows 全仓离线回归：445 项通过，12 项按 Docker、真实模型和 JVM 标记排除；含分支覆盖率 90.22%，达到 90.01% 门槛。Ruff、Black、mypy strict 和文件大小检查通过。新增回归涵盖前轮原件在启动、领取作业和已完成后的缺失，以及引擎清理失败。批次 CLI 已验证清单检查、计划预览、票据留存、报告回读与取消；评分器已从三份匹配批次复算 JSON 和逐轮 JSONL。

```powershell
uv run --offline --locked pytest -q -m 'not docker and not live and not jvm' --cov --cov-fail-under=90.01
```

离线验证使用合成数据、固定响应和执行替身。[真实三组质量对照](live-acceptance-2026-12-20.md)各完成 4/4 项。按本轮验收口径保留人工耗时和提效比例为空。

## 发布候选记录（2026-12-24）

`feat/p5-diagnosis @ 1e477c49e767a6fa89b638ca36ff4f27385e5c74` 已在同一工作树完成离线发布门禁：`484 passed, 12 deselected`，分支覆盖率 `90.47%`，退出码 `0`。Ruff、mypy、Black、行数检查和 `git diff --check` 均通过；行数预警 427/480 未越过 500 行门槛。定向 UI 复验为 `8 passed`。完整边界、CI 可读性、脱敏 Pilot/Core 记录和待真实验收事项见 [`发布候选验收记录`](release-candidate-2026-12-24.md)。
