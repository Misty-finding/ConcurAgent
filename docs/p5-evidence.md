# P5 证据契约：从插桩结果到缺陷确认

> [当前模块送测技术方案](module-intake.md) 统一规定开发顺序。沿用本页的证据门槛。直接线程样例的确认只适用于该次 JVM；未触达、采集无效、引擎失败不能计为未复现。

设计版本 v1。下列类型、逻辑文件名和示例是协议及验收目标，是否已产出以具体运行的原始工件为准。P4 已有 Anchor、Bundle、Observation、Sample、Result，能说明源码位置、构建摘要、MARK 和业务状态；尚无 JVM 变换清单、完整同步事件或 RAPID 结果。不得把历史 MARK 补写成内存访问事件。

这些证据用于核对[授权测试范围内的 Java 并发正确性](diagnostic-scope.md)。实验以合法测试输入和固定断言为准；原始快照、预置缺陷夹具、仅观察和时序扰动分开归档。单个探针命中或人工对照不能归因为原业务缺陷。

## 1. 身份与工件链

每条记录携带 `schema_version, kind, producer/version, project_id, run_id, snapshot, created_at, input_refs, status, reason_codes`，适用时带 `contract_hash, plan_hash, trial_slot, job_id, epoch, attempt_id, seed, scope, variant, toolchain_hash`。variant 区分原始输入、受信观察变体、调度扰动、独立对照和人工注入；实验副本另记 derived_snapshot，禁止覆盖原 snapshot。每个输入的相对路径、摘要与派生关系可查。

ArtifactRef 包含内容 SHA-256、媒体类型、长度、访问范围和保留类。摘要针对原始字节计算；清单引用内容，摘要不嵌入被哈希的自身。下表是逻辑名，实际字节放内容寻址存储；SQLite 存小型索引、状态和引用。每个阶段都发布成功、失败或未执行及原因。没有运行的阶段不可伪造空成功。

| 阶段 | 结构化产物 | 必备内容 |
|---|---|---|
| 入口与候选 | ProjectProfile、SourceRef、RiskCandidate、Hypothesis | 模块、入口、符号与版本、资源身份、并发前提、待证命题、支持/反对引用、替代解释与证伪条件 |
| 工程理解 / 计划冻结前 | ConcurrencyStructure、ProbeCatalog | 风险访问、合法语句、原始位置、允许动作、未解边及排除依据 |
| 计划冻结 / T03 / E01–E03 | ScenarioContract、InstrumentationPlan、SchedulePlan、TrialPlan、AdmissionReceipt | 受信不变量、允许响应、输入、观察键、覆盖条件、每变体选点和矩阵摘要、实际授权范围与上限 |
| E04–E06 | BuildResult、FixtureReceipt、BaselineResult | 原始构建、工具链与镜像、独立初态、后台隔离、合法串行与等量对照结果 |
| E07 | **InstrumentationResult**、locmap.json | 按冻结引用重读目录与选点，记录应用/跳过/拒绝、前后字节摘要、逐点行映射、受控差异引用 |
| E08–E10 | BuildResult、**TransformResult**、ProbeHitReport、ScheduleResult | JAR 验证、目标 JVM 真实加载与转换、命中线程和时序、请求关联、计划与实际调度偏差 |
| E09–E12 | TrialResult、Observation、AssertionResult | 初态、请求及响应清单、业务键、主库和缓存实值、复制状态、重叠及完整性、期望与实测、反例引用 |
| E11 / E13 前 | **TraceManifest、TraceQuality** | 事件块、位置表、完成标志、丢失与未建模边、按命题/算法列出的适用性 |
| E13 | **ProjectionManifest、RapidAnalysisResult、Witness** | 原事件与算法输入映射、引擎身份、退出与解析状态、候选及可定位的冲突证据 |
| E14 | CleanupReceipt、JobResult | 容器和作用域归属、逐资源清理或待对账、完整与缺失工件清单、唤醒记录 |
| V01–V04 / R11 | EvidenceIndex、ReviewResult、Finding、RunReport | 命题、规则版本、原始证据、反证与裁决、未解决缺口、适用范围、复现实验配方、预算和追踪引用 |

**交付形态**：模型只收到少量候选、裁决、缺口和有界证据页；人可读 Markdown；JSON 清单面向离线复核。报告必须能从 Finding 沿输入引用反查至观测或原始事件及源码。原始文件受限，导出包另做脱敏清单；若缺少复算所需原件，明确标为仅供阅读。

## 2. 插桩有四份不同的结果

### 插桩前的文件接口（先生成，再消费）

完整协议见[插桩前选点与多 seed 试验](p5-instrumentation.md)。源头是 `concurrency-structure.json`。每个变体单独选点，`trial-matrix.jsonl` 区分客户端 `driver_seed` 与服务端 `cct_seed`，同时绑定采集开关、重复号和串行/并发配对。选点与矩阵在审批前封存，E07 不临时生成或替换。扰动明细 `cct-decisions.jsonl` 在运行后另存。

工程理解阶段先产出 `probe-catalog.jsonl`，一行一个可插入的完整 Java 语句位置。在受信目录内按场景和目的选择后冻结 `instrumentation-plan.jsonl`，一行一个选中点，含 site_id、相对路径、声明类和方法、原始行、源码与锚点摘要、插入方向、热度、目的和受信动作。程序先落盘并记录 SHA-256，插桩器按摘要重读，逐项对照原始目录、来源版本和模板白名单，整批检查通过后才改一次性副本。拒绝重复 ID、路径穿越、错版本、半条语句、任意 Java 表达式和不在目录中的位置。插桩后另存位置映射和差异，执行日志不能替代计划。

按变体 × seed × 重复序号生成试验槽。保留无插桩、只观察和有界扰动等可比变体；建议 seed 17、41、83。构建键包含源码、模板和选点计划，同一构建切换运行期 seed 无需重编。每次尝试使用独立初态、作用域和收据，归档实际参数、命中与扰动决策；种子复用随机策略，不保证 OS 交错相同。运行时的 MARK/扰动记录和 JVM 事件流分离，前者不能送入 RAPID 冒充访存。

旧 ConcurFlow 的 `cct/catalog.py`、`cct/contracts.py` 与 `workflow/nodes/entry.py` 使用 JSON 目录和结构化计划，运行时另写 JSONL。这次把插桩前的选点显式升级为 JSONL 接口，沿用位置映射、热度、次数和时延预算思路。

### 执行结果

1. **应用**：`instrumentation.json` 逐项列出 site_id、目的、类型、模块、类、方法描述符、操作位置、锚点摘要、模板版本、计划/实际数量、拒绝原因。源码变换记录 source_before/after、插入范围、原语句移动位置、diff_ref；多点按文件累计偏移，生成行标 synthetic，漂移或额外文件变化则整批拒绝。
2. **构建**：`build.json` 记录基线与各变体独立缓存键、验证后的 JAR、内嵌类摘要、驱动和配置摘要、构建时间与诊断。仅运行时字节码增强允许使用相同应用 JAR，但必须区分启动配方、采集 JAR 与实际加载类。
3. **加载**：`transform.json` 由目标 JVM 报告进程身份、类加载器、类名、原始/变换后类摘要、实际增强位置、失败和跳过原因。只允许受信 Java Agent 和类白名单；不把 Maven、客户端或采集器自身事件混入被测应用。源码 MARK 不需要字节码增强时明确 not_applicable。
4. **命中**：`probe-hits.json` 按 attempt、probe、请求/业务键和线程记录事件引用、计数、时间范围与丢失；区分“未安装”“已安装未命中”“已命中但质量不足”。仅有 JAR 中的字符串不能证明运行时命中。不得根据 MARK 推断加锁成功、读写顺序或具体交错。

**协议片段，虚构 ID，省略公共字段**。原语句第 49 行之前插一行后，生成行 49 不是原业务行；原语句移至 50。

```json
{
  "kind": "InstrumentationResult",
  "plan_ref": "plan:demo",
  "variant": "observation",
  "source_before": "source:a",
  "source_after": "source:b",
  "diff_ref": "overlay:1",
  "sites": [
    {"site_id":"lock.before","type":"MARK","status":"applied","original_line":49,
     "generated_lines":[49],"mapped_statement_line":50,"anchor_ref":"anchor:7"}
  ],
  "requested": 1, "applied": 1, "skipped": 0, "rejected": 0
}
```

## 3. JVM 轨迹和 RAPID 逐步留证

- **采集计划**：固定应用、类与方法、区域、对象 ID 策略、事件种类、最大事件数/字节/时长和输出位置。Docker 只读挂载源码、应用和采集器；每个 attempt 使用独立、限额、可导出目录。取业务终态后限时优雅停机，让 shutdown hook 排空，核验清单再回收。强停保留残片和原因。禁止把只读 /trial 或容器删除即丢失的 /tmp 当长期证据。
- **原件与质量**：保留 `jvm-events.jsonl` 分块、`jvm-locations.json`、`jvm-collector.json`。事件带 event_id、线程内序号、JVM/线程/对象身份、访问种类、字段声明类和描述符或锁/区域 ID、位置和操作结果。清单记录各块字节、摘要、首尾序号和完成标志。检查断号、重复、线程与对象身份、可映射性、锁/区域配对、丢失数、线程交接与同步覆盖。按用途输出 eligible / incomplete / not_applicable 和原因；时间戳及文件顺序不构成 HB。
- **投影**：`projection.json` 绑定原清单、规则版本、算法、投影输入哈希及 `event-map`。保留每个原事件对应零/一/多行、反向映射、过滤原因、合成边、损失说明。旧适配器使用 race.std 和带 BEGIN/END 的 trace.std，先验证实际格式与引擎版本。失败 CAS 不算成功写，失败 tryLock 不算获取，超时 join 未确认终止不加结束边。相关同步无法准确表示时禁止强判。
- **执行**：`rapid-result.json` 绑定算法与实现摘要、依赖、镜像、参数、投影、原轨迹、分析作业和资源限制。记录启动/结束、退出码、终止摘要、标准输出与错误引用、截断、解析版本、候选数量和候选引用。分析容器禁网、非 root、无实验室凭据。缺引擎、无声明区域、超时、执行错误、解析失败、截断与合格零候选分别编码。执行不完整时总数为 null，不用 0 代替未知。
- **独立复核**：`witness.json` 记录原事件对或区域环、两端源码、对象和线程、相关同步边及来源、投影差异、反证与限制。用独立于 RAPID 输出解析器的程序从原始事件重建相关顺序。旧引擎若只返回一个位置或布尔值，不编造另一端；无法恢复完整证据时保留候选。SHB 预测不得冒充已观测执行，算法一致票数不决定结论。

**示意：引擎正常结束却只有单点告警。** 以下是协议片段，不是本机运行成绩。短 ID 代替工件引用。

```json
{
  "kind":"RapidAnalysisResult","engine":"HB","engine_ref":"engine:demo",
  "trace_ref":"trace:1","quality_ref":"quality:1","projection_ref":"projection:1",
  "status":"completed","exit_code":0,"termination_verified":true,"truncated":false,
  "stdout_ref":"out:1","stderr_ref":"err:1","candidate_count":1,
  "candidates":[{"id":"c1","reported_location":"loc:12","witness_ref":null}]
}
```

```json
{
  "kind":"Finding","claim_type":"jvm_data_race","candidate_id":"c1",
  "status":"candidate","support_refs":["rapid:1"],"counterevidence_refs":[],
  "missing":["conflicting_event_pair","independent_hb_check"],
  "rule_version":"race.v1","scope":"one_jvm_one_attempt"
}
```

## 4. 从观察到确认

任务状态、试验有效性、业务断言、采集质量、算法执行、缺陷结论、清理状态分别保存。初始状态缺失、超时、取消、执行失败和待对账均有独立错误码。一个运行可以正常完成且未复现，也可以有业务证据而 JVM 分析不适用。

**所有确认项**必须绑定原快照、明确命题、可回查的支持与反对证据、审证规则版本、复现条件及局限。V01 核验引用、版本与适用性；V02 有缺口才补证；V03 独立复算并逐条处理替代解释；V04 只按对应规则签发。关键证据缺失、独立复核冲突或清理待对账，先保留观测，暂停正式确认。复核可以用程序完成，模型文字 PASS 不能代替证据。

| claim_type | confirmed 的最低条件 |
|---|---|
| business_concurrency | 已审契约与有效输入，独立且等价的初态，同一构建、请求总数、键和参数，仅改变调度；串行合法，并发请求实际重叠且违反不变量，完整权威观测排除输入、后台任务、复制延迟与读错。至少两个独立干净并发 attempt 出现同一违反，其中至少一次去除人为调度和诊断插桩，保留独立的服务端重叠证据。仅客户端栅栏、多线程或非成功业务码不足 |
| jvm_data_race | 同一实际 JVM 执行、不同线程、同一共享位置（实例身份 + 声明字段，静态字段含加载器）、普通冲突访问且至少一写；双方原始事件和源码可回映。相关同步与线程交接覆盖闭合，排除外层锁、volatile 等排序，独立重建 HB 后两者互不可达。缺关键外部同步时不能通过“没采到锁”证明无锁 |
| atomicity_violation | 已批准的原子区域及语义约束，BEGIN/END 完整，独立复核可回映原始读写的跨区域依赖环，能证明违反该声明的原子性；只有预测或无法定位冲突边时不确认。无声明区域则不适用 |

若仅受控扰动触发，记录该条件下的事实并保留候选；不声称自然复现。预置缺陷可以按规则在样例自身范围内确认，必须标明 control，禁止升级为原工程发现。来源未标明的输入不可签发原工程结论。

| Finding.status | 何时使用 |
|---|---|
| candidate | 静态风险、单点告警或已有部分支持但不足以确认的可核实命题 |
| confirmed | 对应证据链完整且通过独立复核；确认后停止该命题 |
| refuted | 有明确反证排除这条具体假设，如对象 ID 不同；不等于项目安全 |
| not_reproduced | 预定有效试验及覆盖已完成，未观察到被测违反；不能以超时、无命中或算法不适用代替 |
| inconclusive | 无有效试验、证据冲突、质量不足、范围不清或资源耗尽，列明缺口与未执行项 |

**回放与保留**：固定原始字节和 schema 版本。按引用遍历、核验哈希与作用域，从小型对象和流式事件块离线重算断言、见证和 Finding，不重启应用、重跑算法或调用模型。运行新算法生成新分析版本，不能改写旧结论。GC 标记活动、未收取、待恢复、待对账、历史报告和证据依赖的传递引用。按保留期清理无引用块；缺块明确标 incomplete。
