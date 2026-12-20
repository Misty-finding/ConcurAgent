# P5 工具目录、记忆和运行 Trace

> [当前模块送测技术方案](module-intake.md) 统一规定开发顺序。本页是能力目录。首版仅取受限源码与入口查询、计划提案、实验回执及复核；当前业务 `study` 不等于通用工程检索。

本文记录诊断模式的接口设计；工具是否可用以当前分支为准。[P5.0 诊断手册](diagnose.md)记录已交付入口，P4 的编辑用于解释历史流程。模型读获准快照、拟实验计划、查询结果；动态执行由隔离环境中的受信执行器消费已批准的固定计划。详见[诊断用途与实验范围](diagnostic-scope.md)。

## 1. 让模型决定查什么，让执行器决定如何安全地查

- **查**：模型可见的只读查询，输入限定到已获准项目、快照或证据范围，返回带引用的小结果。**拟**：模型提交假设和计划草稿，程序校验，不执行副作用。**交**：只允许提交已有批准票据的持久作业。**执**：worker 或受信控制端的内部动作，不作为任意模型调用。**控**：CLI、Core、TUI 直接查询或控制，等待不请求模型。
- 使用一份版本化 ToolSpec：名称、输入/输出类型、阶段、角色、资源范围、副作用、授权、超时、输出上限、缓存键、重试策略、执行器和可见工具族。按当前证据缺口加载必要工具，保留每轮至多一次原生调用；避免把整张目录重复发送给模型。权限取授权、快照、角色和工具能力的交集。
- T01 解析与规范化，T02 资源及授权检查，T03 固定动作摘要和意图，T04 读取或提交，R12 等待，T05 归档，T06 记回执。ToolResult 包含 status、summary、data_ref、source_refs、truncated、next_cursor、reason_code、retry_policy、elapsed_ms。调用记录关联 provider_call_id、内部 call_id、审批摘要、job_id；两种 ID 分开，不破坏原生 function_call 与 function_call_output 配对。
- 只读缓存键包含项目、版本、访问范围、工具版本、规范参数和上游索引摘要。跨项目禁止按相同哈希越权读。读失败可有界重试；启动 JVM、发送请求等外部动作先对账。模型不能提交任意代码、命令、SQL、JVM 参数、容器选项或算法路径。

## 2. 工具与回执

### 工程发现和 Java 语义

| 能力及角色 | 关键输入 → 输出 | 限制 |
|---|---|---|
| 查 `list_directory` / `search_files` | 相对目录、深度、文件名模式 → 模块树 / 有界路径页 | 基于冻结清单，拒绝链接、隐藏目录与私有配置；未收录与不存在分开 |
| 查 `grep` / `read` | 模块、文本、文件类型、行区间 → 命中窗口和 SourceRef | 有界检索，限制行数、字节、匹配数、耗时；合并重叠窗口 |
| 查 `find_symbol` / `find_references` | 类全名、方法描述符、字段 ID → 声明、读写点、调用方及歧义 | 同名、反射、代理或动态派发保留未解析边；不能把语法命中当实调 |
| 查 `discover_entries` / `trace_call_path` | 模块或入口、深度 → Controller / listener / job 候选与到 DAO 的路径 | 限范围和边数，注明静态推断；发现入口不授予触发权限 |
| 查 `inspect_synchronization` / `find_shared_state` | 符号与路径 → 锁身份、释放路径、线程交接、事务边界、共享字段和资源键 | 区分实例/静态、线程/进程、DB 事务和分布式锁；记录外层保护和反证 |
| 查 `resolve_mapper` / `inspect_schema` | DAO 方法、SQL ID、受信 schema 句柄 → 表列、唯一键、索引、条件更新和动态片段 | 优先解析受信 DDL；实库元数据仅限获批试验的隔离库、只读模板，不传连接或任意 SQL |
| 查 `git_diff` | 原始清单与派生实验清单 → 归一化路径、差异和来源映射 | 即便输入含未提交文件也按快照比较；只读，不对原仓执行写操作 |

### 从假设到实验

| 能力及角色 | 关键输入 → 输出 | 限制 |
|---|---|---|
| 拟 `propose_hypothesis` | 来源位置、同一资源条件、预期交错、可能反证 → Hypothesis | 必须可证伪；明确缺哪些运行证据 |
| 执 `index_probe_sites` / 查 `list_probe_sites` | 入口、方法范围、共享资源、源码引用 → `concurrency-structure.json` 和 `probe-catalog.jsonl`；查询只返回有界页及目录摘要 | 受信解析器标出合法语句边界、方向和允许动作；风险不等于可插桩，未解边单列 |
| 拟 `plan_instrumentation` | 目录引用、变体、site_id、动作和理由 → 每变体一份 `instrumentation-plan.jsonl` 及覆盖缺口 | 由程序补齐文件、原始行列、锚点摘要、热度和模板。MARK 观察、MARK_CCT 观察并尝试扰动，JVM 采集另走 TracePlan |
| 拟 `plan_schedule` | 参与者、合法屏障点、顺序、driver_seed、cct_seed、重复次数和预算 → SchedulePlan | 校验可达性、互斥区域、超时释放与配额；禁止在同一把排他锁内等待其他持锁者 |
| 查 `list_scenarios` / 拟 `plan_experiment` | 假设、契约 ID、输入集、基线、变体选点引用、调度和采集配置 → `trial-matrix.jsonl` 和 TrialPlan | 汇总配对槽、次数和资源上限后冻结；模型不能改成功码、初态、断言、资源池或阈值 |
| 交 `experiment` | 已批准的 plan_ref、试验槽 → JobTicket，完成后返回 Observation 摘要与结果引用 | 延用 JobStore；授权绑定快照、完整计划和最大资源；不接受任意 HTTP 地址或脚本 |
| 执 `apply_patch` / `apply_instrumentation` | E07 按批准摘要重读目录、变体选点文件和快照 → 多文件实验覆盖层、InstrumentationResult 和 locmap | 只在副本按模板整批应用；失败无部分发布。禁改业务逻辑、断言及原仓；无插桩组明确跳过 |
| 执 `run_command` / `verify_build` | 固定模板 ID、受检参数与输入摘要 → 命令回执、BuildResult | 仅 Docker 内预置编译、测试、启动和分析模板；无自由 Shell 或任意 argv；校验实际启动类、嵌套模块和探针变体 |
| 执 `prepare_fixture` / `drive_concurrency` / `observe_state` | 租约、驱动、键和观察模板 → 初态、请求时间线、HTTP 码、主库/Redis/MQ 观测 | 独立 scope；按键观测，副本单列；未测、读失败、真实零值分开。所有退出路径走 E14 |
| 查 `inspect_instrumentation` / `compare_trials` | 计划、构建、运行或两组试验引用 → 差异、跳过点、实际命中、可比性与反例 | 修改成功、构建包含、运行加载、实际命中分四步；不可比时列出变更维度 |

文件交接和配对规则见[插桩前选点与多 seed 试验](p5-instrumentation.md)。从 `site_id` 可查选择理由、实际映射、命中次数、扰动及跳过原因；从 `slot_id` 可查计划与实际两种 seed、构建及配对收据。缺失值不得填成 0。

### JVM、RAPID 与证据

| 能力及角色 | 关键输入 → 输出 | 限制 |
|---|---|---|
| 执 `collect_jvm_events` / `seal_trace` | 应用 JVM、采集计划、attempt → TransformResult、位置表、事件分块和 TraceManifest | 仅目标 JVM；结束前排空、限额、校验完成标记；强停或丢事件保留不完整原因 |
| 查 `inspect_trace` / 执 `validate_trace` | 清单、用途和算法版本 → TraceQuality、覆盖矩阵、缺失边 | 按具体命题判可用性，不用一个全局布尔值 |
| 查 `list_rapid_algorithms` | 工具链与质量引用 → 可用版本、事件要求、适用性与阻断原因 | 以本机验过摘要的注册表为准，未安装不能报已支持 |
| 交 `analyze_trace` | 封存轨迹引用、算法 ID、计划票据 → 独立分析作业或既有分析引用 | 复用 E13，同轨迹不同算法无需重跑 HTTP；禁止给外部引擎业务凭据 |
| 执 `project_rapid` / `run_rapid` / `parse_rapid` | 合格事件、投影版本和引擎 → ProjectionManifest、RapidAnalysisResult 与候选列表 | 保留投影损失和原输出；检查正常结束、截断、超时和可回映性 |
| 查 `inspect_witness` / 执 `verify_witness` | 候选、事件对或区域环 → 源码两端、同步证据、反证、Witness 与 ReviewResult | 独立程序回查原事件；模型只能要求复核或补证，不能自行写入 confirmed |
| 查 `query_evidence` / `recall` | 按命题、类型、试验、位置、状态过滤 / 当前 Run 工具轮次 → 授权引用、分页内容 | 仅有摘要不等于读过原件；引用失效返回 missing 或 stale |
| 查 `memory_search` / `explain_finding` | 项目、符号、资源键或 finding_id → 可用线索及来源 / 裁决规则、支持与反对依据 | 仅程序发布已复核结论。对照标签与隐藏真值不能进入调查上下文 |
| 控 `job.get` / `run.cancel` / `trace.replay` / `report.get` | 运行身份、游标、权限 → 状态、事件增量或证据报告 | 回放无外部副作用；取消只处理本次归属明确的资源 |

## 3. 记忆与上下文

| 记录 | 写入和使用 | 失效或隔离 |
|---|---|---|
| Run 工作集 | 当前目标、假设、共享对象、反证、缺口、试验槽和已读 SourceRef 区间；恢复沿用原游标 | 快照或权限变化重组，不能仅凭旧引用获得新角色的阅读资格 |
| 会话摘要 | 已完成调查、证据入口、未解决问题及原因 | 项目和授权一致才可取回；旧结论标明版本和日期 |
| 项目事实 | 符号、入口、DAO、业务键与锁关系；人工确认或可重算解析结果写入 | 校验相关文件、依赖、解析器和契约；冲突标 contested，不能无声覆盖 |
| 环境和实验经验 | 成功构建配方、镜像、隔离条件、适用探针、无命中与启动失败的排查路径 | 绑定 JDK、镜像、依赖、驱动、规则与环境版本；跨 Run 只作建议，每轮重建初态 |
| 历史发现索引 | 入口、类型、版本、结论和原证据引用 | 仅导航；旧结果不得替代本次执行。人工注入、演示和隐藏评测真值不进入原项目事实 |

MemoryRecord 至少有 id、kind、project、scope、source_refs、fingerprints、provenance、verified_at、expires_at、visibility、status 和 supersedes。程序从已封存产物提取候选；模型生成的经验先标 proposed，经来源核验或人工确认才变为 active。版本不符、来源丢失、过期或撤销即不可注入工作集。冲突双方都保留，用户可查看、纠正或遗忘。长期记忆不存凭据、原始事件流、完整请求或业务明细。证据保留策略与记忆删除分开。

先按项目与权限过滤，再按符号、路径、契约和版本做精确检索，最后按缺口排序。R04 固定任务、额度、反证与最近调用配对，正文按快照合并重叠区间；长日志与事件给摘要和页码，溢出先删可选历史。记录命中、拒绝原因、重复正文和输入字节，避免以“没有再次调用 read”冒充“没有重复传输”。连续两轮没有关闭缺口就停止探索或执行已批准的最小验证。

## 4. 两类 Trace 不混用

**运行 Trace** 回答谁做了什么、耗时和预算在哪里。**JVM 事件轨迹**回答哪个线程访问了哪个对象、存在什么同步边。两者用 run/job/attempt、快照和工件引用关联，宿主时间不能推导 JVM 的 HB。

- 运行事件：schema_version、event_id、run_id、seq、span_id、parent_span_id、links、actor、node、kind、UTC 时间、进程内单调耗时；按需带 turn、request_id、call_id、job_id、epoch、attempt_id、snapshot、input_refs、output_refs、reason_code 和预留/结算/未知用量。不存模型内部思维过程或敏感正文。
- 层级：Run → 决策 / 审批 / 工具 → Job → 排队、构建、试验、分析、回收；试验下分配、初始化、启动、请求、观察、封存分别计时。跨进程由持久化 job/attempt 关联；恢复开新 span 并链接原 span，缺结束信号标 incomplete，不补造时长。
- 前台和 worker 独立序列不可直接比较。新增按 Run 分配的统一事件游标，按 event_id 去重，断线按 after_seq 增量；旧表只读兼容视图保留来源和各自序号。状态、回执、唤醒和对应事件在各自提交事务中落地，外部动作单独记录意图与结果。
- 按墙钟报告总耗时、预算、首个有效证据、冷/热构建、排队与等待、试验与分析开销、重试、清理及丢事件数。重叠区间求并集，父子耗时不相加，单独展示未归属时间。验收用 P4 历史 Run `23aa42df603d4a3a875815dd3328cad9`：首尾事件相隔约 223 秒，旧 tool_ms 为 2.152 秒，仅统计前台 T04；不能将其当实验总耗时，也不能倒推出旧版未采集的详细分段。
- 用中断恢复、同一事件重复送达、跨进程时钟偏移、证据缺失、无权限、环境改变、长输出和预算耗尽测试。回放不得触发新请求、容器、算法或写回工作区。
