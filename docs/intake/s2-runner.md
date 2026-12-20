# S2｜用人工计划验证第二个 Java 小模块

**用途与前置：** 验证测试团队能否复用同一套本地功能测试流程。只用仓库自有的两个 Java 17 小样例，材料来自 [S1](s1-contracts.md)。S2a、S2b 默认只读归档、临时文件与测试替身；写接入代码不代表获准执行。只有 S2c 的最后一项验收需要实际运行，使用现有审批、受信工具链和禁网容器。未实跑就标记待验，不能从模拟结果推算实测结论。

[路线图](../module-intake.md) · [实验范围](../diagnostic-scope.md) · [下一步 S3](s3-planner.md)。下文 `C/` 为 `src/concuragent/`，`D/` 为 `C/domains/concurrency/`，`I/` 为 `D/intake/`。已有实现和实测缺口见 [S1–S3 状态](s1-s3-status.md)。

## S2a｜第二个样例与离线覆盖判断

**按顺序写：**

1. 新增 `tests/fixtures/intake/ScoreBook.java`。单类、无依赖的本地计分样例，字段 `points:I`、更新方法 `recordPoint`；提供顺序执行、两名工作线程使用同一计分对象、同一对象且由外层共同锁保护、分别使用不同对象等已登记入口。测试预期放评分端，不通过入口名告诉模型答案。首版限定直接线程及已知同步，场景不满足就拒绝强判。
2. 新增 `tests/fixtures/intake/scorebook.json`，只放 S1 的模块描述。源摘要、快照从该文件实际字节和只含该源码的测试工作副本计算。另用测试夹具提供人工提案，不让程序按模块名称推断目标。旧 [ThreadCase](../../src/concuragent/domains/concurrency/jvm/ThreadCase.java) 原样保留。
3. 新增 `I/coverage.py`：`assess_coverage(plan, module, verified_events) -> Coverage`。只接收已经完成来源和质量核验的事件。按声明字段和实例分组，统计实际线程数与访问种类。输出 `covered` 或 `not_covered`，附原因、计数与事件引用。若采集不可用，上层标 `not_checked`，不调用此函数。程序从事件计算，不读样例标签。
4. 新增 `tests/unit/test_intake_coverage.py`，使用合成事件验证：单线程、不同实例、同一实例两个线程、两个线程持同一把锁、没有目标访问。相同字段名的不同声明类不能合并。查看 [现有归档测试](../../tests/integration/test_jvm.py) 的临时对象目录用法。

**判定边界：** 两线程访问目标同一实例字段、至少一写才算覆盖本轮共享读写目标。覆盖不等于数据竞争；同一把锁保护的对照可以覆盖且无竞争见证。源码未加载或位置表损坏属于证据无效，不能报“入口没覆盖”。

## S2b｜用回放和测试替身打通执行器

**先写新路径，旧入口只做显式版本分派。** 旧 [trace.validate](../../src/concuragent/domains/concurrency/jvm/trace.py) 认识 `sample/ThreadCase`、指定程序语句和七种固定对照；旧 [analysis.inspect](../../src/concuragent/domains/concurrency/jvm/analysis.py) 还检查整批用例顺序。保留二者及原有断言。

| 文件 | 实现范围 |
|---|---|
| 新 `I/review.py` | `review_attempt(objects, plan, module, receipt)`。重读运行所属原件，核对计划、attempt、真实类、构建摘要、字段声明、位置、事件连续性和同步范围，再调用 S2a。将当前验证器与样例无关的通用检查提取为小函数供两条路径使用，不能只删除旧检查 |
| 新 `I/runner.py` | `run_pair(folder, job, plan_ref, scope, check)`。按 S1 重新读取；复用受信模板、现有 [JVM 工具](../../src/concuragent/domains/concurrency/jvm/tools.py) 与 [封存函数](../../src/concuragent/domains/concurrency/jvm/capture.py)。同构建、同入口、分开控制和采集两次运行，区分 attempt。保留原件后再派生结论，异常路径也保存已得回执与清理结果 |
| 新 `tests/integration/test_intake_replay.py` | 工具替身只读本地夹具。检查错快照、错类、缺原件、截断、未核实交接、重复收取和未完成清理。重放时将引擎调用替换成直接失败的哨兵，证明重放只读。合成输入只能用于契约测试 |
| 现有 `D/jvm/trace.py`、`D/jvm/analysis.py` | 在检查新事件格式适配后复用 `projection`、`independent`、`alerts`，仅取 HB 分析。若无法证明采集范围闭合或对应见证无法回到两端，保持未决。不要把事件文件的先后当成线程同步关系 |

**两条路径必须分开测：** 执行路径可以产生观察、投影和引擎输出；回放路径从引用读取这些对象，重新核对投影、映射和原事件。旧样例只测试历史兼容；要证明通用路径，两个样例也要走新流程。对真实执行未能支持的语义，不得以模拟器结果代填。

```powershell
uv run --offline --locked pytest -q tests/unit/test_intake_coverage.py tests/integration/test_intake_replay.py tests/integration/test_jvm.py
```

## S2c｜接入已有审批、作业、报告

这一张可以分两笔。先做接口与审批拒绝测试，再路由到执行器和回放。不要同时改业务矩阵或 TUI。

1. **受理与批准。** 在 `C/contracts/agent.py` 增加可空的模块引用，未启用时从序列化结果排除。检查 `experimental`、默认目标和 `check_domain`：只允许 diagnose，和 counter、business、matrix 等旧目标互斥。`C/runtime/start.py` 只复制登记的样例，绑定当前项目、快照、运行和真实工具链清单。`C/app/agent_cli.py` 注册本地送测入口，逻辑放新 `C/app/intake.py`；人工计划从受信本地清单取得，通过与 S3 共用的提案校验。用已有离线 provider 回填原生调用，不伪造账本、批准或模型用量。
2. **执行与复核。** `C/runtime/agent.py` 在 T02 首次冻结计划；`C/policy/approvals.py:identity` 新路径必须计入计划摘要；T04 前 `D/plugin.py` 复核同一计划与批准后用 `JobStore.submit` 提交，按 `kind=intake` 和版本分派。`C/execution/worker.py` 在当前租约下重读并交给 runner。`C/reports/diagnosis.py` 为新类型调用独立回放，回执绑定、来源校验和审批校验继续生效。`C/storage/gc.py` 保留新报告所需引用。新增 `tests/integration/test_intake_job.py`，覆盖待批不启动、批准过期、已执行但无效、双收取、回放及清理。

**通过条件：** 现有 P5 测试及新离线测试先通过。真实验收另用两个已登记样例，分别核对实际构建、控制与采集回执、原件复算结果；第二个模块只变描述和测试代码，不新增按类名分派的运行逻辑。未获批准、镜像或引擎缺失时只记录缺项。S2 只证明人工计划链路，不能算模型自主选例。

```powershell
uv run --offline --locked pytest -q tests/integration/test_intake_job.py tests/integration/test_diagnosis_permissions.py tests/integration/test_jobs.py tests/integration/test_gc.py -m "not docker and not live and not jvm"
```

### 真实验收清单

[S2 人工清单](s2-acceptance.json) 固定仓内两个样例的六个已登记入口：两个同实例对照、两个共同监视器对照、一个顺序对照、一个不同实例对照。每项只安排一对控制和采集，以 4096 事件为采集上限，使用同一受信 Java 17 镜像。清单没有补测提案，也没有模型配置。截断路径继续用离线合成原件回归，不向真实清单加入未登记入口。

先运行 `concuragent intake-batch check docs/intake/s2-acceptance.json`。六项已在临时目录完成 `advance` 预览，均待审批，作业数为 0。实际验收须在本机 Docker Linux 引擎启动后，确认本地镜像 `concurflow-cct:java17-live` 及其 ID，并核对插桩 JAR、RAPID 及依赖来源。在另一个临时状态目录使用 `advance s2-local-acceptance --manifest docs/intake/s2-acceptance.json --execute-samples`，逐轮核对冻结计划并批准，再通过 `advance` 推进。工具使用禁网容器、不拉取镜像，只挂载本轮暂存目录；按 attempt 归属核对清理，保留状态库、Run 工件和原始报告。完整操作见 [批次手册](s5-batch.md#本地操作)。

验收时用原件检查两组使用相同构建与入口、各自独立的运行和清理回执、字段与事件回映，以及报告离线复算。无锁同实例样例要找到可回映的冲突证据；共同监视器对照不可确认竞争；顺序和不同实例对照应报告未覆盖。未取得真实回执前，这些是待核对的预期。
