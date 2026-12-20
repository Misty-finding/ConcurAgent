# S3｜让 Agent 从登记用例中选择入口

**任务边界：** 测试团队希望少花时间手选已有 Java 用例。只处理 [S1](s1-contracts.md) 的已登记样例和 [S2](s2-runner.md) 的受限执行链。默认使用虚构入口、固定模型回执和已保存的观察结果。离线单测不启动新试验，也不向模型服务发送材料。

[路线图](../module-intake.md) · [下一步 S4](s4-follow-up.md)。`C/` 为 `src/concuragent/`，`I/` 为 `C/domains/concurrency/intake/`。离线协议验证与模型实测状态见 [S1–S3 状态](s1-s3-status.md)。

## S3a｜先让模型能看见做选择所需的材料

| 文件 | 写法与验证 |
|---|---|
| 新 `I/views.py` | `entry_view(module, sources)` 返回入口 ID、可定位的调用方、入口相关行区间和未解关系。每轮一小页。入口的源码分支应有可核查的映射；不能从名字推导答案。无法确定映射时列出待补资料 |
| `C/context/compact.py` | 先分派送测路径。给目标、可用 ID、允许范围、已读窗口和最近调用配对；去掉旧计数器与锁单专用指令。不给场景真值、参考计划、预期判定和原始环境。保留 `store=False`、`parallel_tool_calls=False` |
| `C/runtime/start.py`、`C/runtime/agent.py` | 首版送测不自动带入旧会话答案、项目笔记或评测标签。预算不足先减少可选历史，保留任务与必要引用；材料不可用时返回具体缺口 |
| 新 `tests/unit/test_intake_context.py` | 同一源码两个候选入口、跨轮引用和短上下文。断言提示中没有评分答案，必要引用可回查，旧场景上下文仍可还原 |

**取舍：** 首版单类，不新建索引服务。已有 `study` 属于业务矩阵；用送测专用视图和已有 `read / recall` 即可。入口多到放不下时再加分页工具。盲测用无暗示的第二样例；原 `ThreadCase` 的测试选项名可读，只作回归。

## S3b｜只提交一份提案

- `C/contracts/plan.py`：为 `Experiment` 增加可选提案，复用 S1 的 `Proposal`。若领域类型引入循环依赖，把纯提案类型单独置于 `C/contracts/intake.py`，由 S1 类型模块导入，勿复制两份。旧请求不含该字段时序列化字节保持原样。只向送测场景暴露该参数，旧场景明确拒绝。`C/model/plan.py:tool_call` 接收 JSON 对象后仍需严格校验；仅在受限字段边界将 JSON 数组转为严格模型使用的元组。
- `C/domains/concurrency/plugin.py:check/freeze/submit`：人工计划用登记时冻结的提案，模型计划用当前原生调用中的提案，不可同时提供两份。校验引用属于本轮已读文件与版本，范围已读、入口已登记、字段与声明一致；缺材料先查证。拒绝越界的引用或任意执行参数。只有控制端可附带 scope、预算与审批。
- `C/runtime/agent.py`：复用 T01–T06、R12 与原生 call_id。保留数据与指令边界。选得不合理可返回一次结构化纠正；没有合法入口直接交接。模型输出的解释不得替代证据复核。
- 新 `tests/integration/test_intake_selection.py`：用固定响应覆盖读代码 → 提出入口 → 停等审批，不给批准时不得调用 Worker。测试引用未读、越界、重复原生调用、旧入口带新提案、没有可用入口。沿用 [调用校验](../../src/concuragent/model/plan.py) 和 [审批检查](../../src/concuragent/policy/approvals.py)。

**离线示例：** 从 [JSON](s1-example.json) 只取 `proposal` 作为模拟提案值。`expected`、`scope`、完整原始清单均不属于模型输出。对照人工基线时使用相同的 S1 冻结函数和 S2 执行器。

```powershell
uv run --offline --locked pytest -q tests/unit/test_intake_context.py tests/integration/test_intake_selection.py tests/unit/test_context.py tests/integration/test_diagnosis_permissions.py -m "not docker and not live and not jvm"
```

**完成标准：** 能解释选哪个入口、引用哪几行、为什么预计覆盖；程序能拒绝无来源计划。另行获得模型与数据范围授权后，才记录真实选例成功数、实际用量和错误样本。只跑固定回执时写“协议通过，模型增益未测”。
