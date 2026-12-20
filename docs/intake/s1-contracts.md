# S1｜让同一份送测计划能被另一个进程准确读回

**当前任务 S1a 只写数据模型和单元测试。** 用途是本地 Java 功能测试的资料登记。样例取自仓库，操作对象只有 JSON、源码文本和 pytest 临时目录。S1 全程无需启动 Java、Docker、网络、真实模型或业务系统。实际验证状态见 [S1–S3 状态](s1-s3-status.md)。

[返回路线图](../module-intake.md) · [手工样例与预期值](s1-example.json) · [现有测试类](../../src/concuragent/domains/concurrency/jvm/ThreadCase.java) · [下一步 S2](s2-runner.md)

## 先核对环境

以下命令在主仓根目录执行，假设已安装锁定依赖。只在缺依赖时处理环境，不能用跳过断言代替通过。

```powershell
git status -sb
git log -1 --oneline
uv run --offline --locked pytest -q tests/integration/test_jvm.py
```

这条既有测试使用 [归档](../../tests/fixtures/p5-threads.json)。缺少 JVM 子目录、归档或测试时说明工作树不全。先恢复正确版本的开发资料，不要用在线试验补一份“看似相同”的历史结果。

**路径约定：** 下文 `I/` 表示拟新增目录 `src/concuragent/domains/concurrency/intake/`。测试文件均从仓库根写。一次只做一张子卡，验收后再继续。现有 `contracts.py`、审批逻辑、CLI、数据库与 JVM 执行器在 S1 只读。

## S1a｜解析一件送测材料

**只新增三个文件。**

| 文件 | 写什么 |
|---|---|
| `I/__init__.py` | 一句包说明即可。不要在导入时加载 JDK、访问目录或注册工具 |
| `I/contracts.py` | 从 [父包 contracts.py](../../src/concuragent/domains/concurrency/contracts.py) 导入 `Contract`；定义下面的类型和局部校验。跨文件、快照和权限检查放 S1b |
| `tests/unit/test_intake_contracts.py` | 只读取本页相邻 JSON 示例。测试按 `Path(__file__).resolve().parents[2] / "docs/intake/s1-example.json"` 定位；断言用独立的期望和变体，不复制实现逻辑 |

先看 [s1-example.json](s1-example.json)，顶层是**文档测试向量**。分别解析 `module`、`proposal`、`scope`；`expected` 只供测试断言，任何生产入口都不接收该外层对象。除下表嵌套小类型外，每个对象都要求显式 `schema_version: Literal[1]`。所有字段必填，不允许忽略未知字段。

| 类型 | 字段与限制 |
|---|---|
| `Entry` | `entry_id`、`case_key` 均为 1–48 位字母开头的 ASCII 字母数字、下划线或连字符。前者是对外标识，后者是受信登记表中的本地测试选项，模型无权填写 |
| `ModuleSpec` | `module_id` 同 ID 规则；`source` 是单个 Java 文件名，如 `ThreadCase.java`；`source_sha` 与 `snapshot` 是 64 位小写十六进制串；`main_class` 为点分 Java 类名，尾段与文件名一致。`entries: tuple[Entry, ...]` 1–8 项，ID 和本地选项分别唯一。`profile` 仅 `direct-java17-v1`，`max_events` 固定 4096 |
| `Citation` | `start` 和 `end` 是从 1 开始的闭区间，严格整数，`start ≤ end`，每段最多 80 行 |
| `Proposal` | `entry_id`、`field`（首版仅普通实例 int，写成 `value:I`）、`citations: tuple[Citation, ...]` 1–4 段、`reason` 1–300 字且非纯空白。只表达“想选什么以及理由”，没有命令、批准、预算和裁决字段 |
| `Scope` | 由控制端提供 `run_id`（32 位小写十六进制）、`snapshot`、`toolchain_ref`（同摘要规则）。示例的工具链引用是演示占位摘要，不能作为执行凭证 |
| `FrozenPlan` | `scope: Scope`、`module_ref: str`（摘要）、`proposal: Proposal`。计划本身不保存自己的哈希 |

继承 Pydantic 严格类型、只读与禁止额外字段设置。用 `model_validate_json` 解 JSON 数组到元组，别把已经解出的 list 交给 strict 模式的 `model_validate` 后再放宽模型。若上层工具接口提供 Python 字典，在接口边界按此契约序列化再校验。

**验收：** 示例能选出 `t01`，保留两段来源。重复 ID、空入口、错误版本、绝对路径或带目录的文件名、负数/倒置行区间、字符串行号、越权添加批准或运行参数，均抛 `ValidationError`。合法但未登记的 ID 留给 S1b 检查。写完才运行：

```powershell
uv run --offline --locked pytest -q tests/unit/test_intake_contracts.py
```

## S1b｜保存与回读，摘要必须能复算

**前置：** S1a 已通过。新增 `I/plan.py` 和 `tests/integration/test_intake_plan.py`。现成组件：[路径校验](../../src/concuragent/policy/paths.py)、[快照](../../src/concuragent/workspace/copy.py)、[工件](../../src/concuragent/storage/artifacts.py)、[RunError](../../src/concuragent/contracts/run.py)。接口草案：

```python
def validate_inputs(work: Path, scope: Scope, module: ModuleSpec, proposal: Proposal) -> None: ...
def freeze(folder: Path, scope: Scope, module: ModuleSpec, proposal: Proposal) -> str: ...
def load_frozen(folder: Path, scope: Scope, plan_ref: str) -> FrozenPlan: ...
```

- 测试用 `tmp_path / scope.run_id` 作 `folder`，预建 `work/` 和 `objects/`。只把上述 Java 文件原始字节拷贝到 `work/ThreadCase.java`。禁止拿整个仓库或真实业务目录当这个样例的工作区。`folder` 由可信调用者提供，不能从提案传入。
- 依次检查：目录归属与 scope；`resolve_source(work, module.source)`；`materialize(work)` 与 scope、module 的快照相同；文件原字节摘要；入口 ID 在登记表中；引用末行不超出 UTF-8 源码行数。首版登记的工作副本只有这一个源码文件。行号在界内只能证明**可定位**，字段语义由 S2 核验。
- 对 `model_dump(mode="json")` 使用 `json.dumps(..., ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)`，不追加换行，不重排数组。可对照 [catalog.encode](../../src/concuragent/domains/concurrency/study/catalog.py)，不要让新契约依赖业务场景。
- `put(folder / "objects", canonical(module))` 返回 `module_ref`；再构造 `FrozenPlan(schema_version=1, scope=scope, module_ref=module_ref, proposal=proposal)` 并同法保存。返回的 `plan_ref` 是计划索引，不是批准。先校验完再写，失败不发布计划索引。
- 回读取决于当前运行的可信 scope 和已登记引用。用 `get` 读取、验证两个对象，检查反序列化后的版本及规范化摘要、运行归属和工具链，重跑输入校验。不能只拿到一个哈希就去其他运行目录搜。审批票据在 S2 接线。

**对照方法：** 示例的 `source_sha` 是 Java 文件字节摘要，`snapshot` 是包含相对路径的工作目录指纹。两者本来就不同。首个 `module_ref` 以 `2d349a70` 开头，`plan_ref` 以 `c600f6eb` 开头，完整值见 JSON。工具链占位值等于 `digest(b"docs-only-no-execution")`。实际执行必须换成经核验的工具链清单摘要。换行、路径或输入版本变化时先解释哪个输入变了，不能只把预期值改成实测值。

| 变体 | 预期 |
|---|---|
| 同一快照与计划，换 JSON 键顺序 | 同一摘要；换成另一已登记入口产生不同摘要 |
| 未登记入口 / 引用超出文件 | `entry_not_registered` / `citation_out_of_range`，不发布计划 |
| 更换运行 / 源码变化 / 工具链变化 | `scope_mismatch` / `source_drift` / `toolchain_drift` |
| 原件缺失 / 字节不匹配 | 沿用 `missing_artifact` / `corrupt_artifact`；禁止默认值补齐后继续 |

```powershell
uv run --offline --locked pytest -q tests/integration/test_intake_plan.py
```

## S1c｜保留失败回执

**前置：** S1b 可以从磁盘回读。新增 `I/receipts.py` 和 `tests/unit/test_intake_receipts.py`。只处理手工构造的收据。沿用 `Contract`，单独定义 `AttemptReceipt`，不要给旧 `Receipt` 或旧 JVM 归档补字段。

- 关联字段：`schema_version=1`、`run_id`、`job_id`、`attempt_id`、`plan_ref`、`entry_id`、`mode=control|capture`。前三类身份由受信执行端分配，摘要和入口按 S1a 规则校验。
- 结果字段：`execution=not_started|started|returned|unknown`、`quality=not_checked|eligible|invalid|incomplete`、`coverage=not_checked|covered|not_covered`、`cleanup=pending|done|failed`、`reason`、`raw_ref`（可空，非空即同运行的原件摘要）。S2 才填真实事件。收据只记事实，不提供 `confirmed` 输入。
- 写纯函数 `classify(receipt) -> Literal["reconcile", "handoff", "control_ok", "gap", "review"]`，从上到下首个命中即返回。校验 `returned` 且声称 `eligible` 必有原件；控制组不允许填写并发覆盖结果。按运行与计划重读原件的环节在 S2，单靠收据不签结论。

| 条件 | 返回值 |
|---|---|
| 执行中、结果未知或回收未核清 | `reconcile`，不提交另一轮 |
| 未启动、无效、截断或质量未核实 | `handoff`，保留原因及已有原件 |
| 有效控制组返回，且清理完成 | `control_ok`，不参与缺陷判定 |
| 有效采集、目标未覆盖 | `gap`，只是可评估补测的信号 |
| 有效采集、目标已覆盖 | `review`，交程序复核 |
| 其余情况 | `handoff` |

**必须通过的反例：** 已返回但观测无效仍显示已运行；只看到单线程且轨迹截断时优先 `handoff`；回收未核清优先 `reconcile`。每类至少一条边界样例。S1 完成后再运行下列组合，提交记录列出实际文件、命令、结果和未验证项。

```powershell
uv run --offline --locked pytest -q tests/unit/test_intake_contracts.py tests/integration/test_intake_plan.py tests/unit/test_intake_receipts.py tests/integration/test_jvm.py
```

S1 到此结束。无论离线结果如何，都没有因此启动实验或取得动态执行授权。
