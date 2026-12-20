# P5.1–P5.2 · 插桩前选点与多 seed 试验

> [当前模块送测技术方案](module-intake.md) 统一规定开发顺序。本页用于既有业务矩阵。新模块先走 JVM 采集与无采集对照，业务 MARK 和 CCT 不作为首版前置。

**P5.2 计划与验收协议。** 跨进程计划、模板应用与执行代码以功能分支工作树为准；有实现或离线测试不代表真实环境验收已经完成。

受信探针只用于一次性测试副本。MARK 记录路径命中；CCT 在批准的范围内调整试验时序，用于观察并发结果对时序的敏感性。使用正常入口和合法测试输入，保持鉴权与同步语义，目标限登记的隔离实例。预置缺陷夹具独立标记。详见[诊断用途与实验范围](diagnostic-scope.md)。

按变体冻结 **`instrumentation-plan.jsonl`**。每行记录版本、源码语句、位置、插入方向、模板和目的。运行时日志不能代替计划。

## 1. 谁生成，谁消费

| 时机 | 产物（逻辑名） | 生产者 → 消费者 | 验收要点 |
|---|---|---|---|
| P5.1 工程理解 | `concurrency-structure.json` | 静态索引和语义调查 → 假设、候选生成器 | 入口、线程/任务、共享字段和业务键、读写和锁操作、保护范围、事务边界、未解析边及源码引用。保留推断依据和反证 |
| P5.1 合法位置 | `probe-catalog.jsonl` | 受信 Java 解析器 → `list_probe_sites`、规划器、E07 | 一行一个合法语句边界。风险访问和可插语句可能不同，以 `risk_refs` 关联。不可插项和原因留在结构报告 |
| P5.2 选点 | `variants/<variant>/instrumentation-plan.jsonl` | `plan_instrumentation` 校验选点并落盘 → E02、E07 | 模型只提目录内 ID、允许动作、目的和理由。程序从目录补齐位置；记录未选原因与覆盖缺口。无源码插桩时引用为 null |
| P5.2 调度 | `trial-matrix.jsonl` + `trial-plan.json` | `plan_schedule`、`plan_experiment` → 审核、JobStore、worker | 矩阵一行一个执行槽；总计划引用矩阵、变体、目录、场景、预算与停止规则。先冻结再审批 |
| E07 至 E14 | `instrumentation.json`、`locmap.json`、构建/命中/运行收据 | 插桩器、构建器、目标 JVM、驱动 → 报告复算 | 关联实际变换、加载、命中、扰动、业务终态和清理。参见[证据契约](p5-evidence.md) |

## 2. 从原始位置到一行可执行计划

锁单示例：入口 `MarketTradeController.java:60` 参数检查前可观察请求到达；`TradeLockOrderService.java:49` 的 `repository.lockOutTradeNo(...)` 前可观察或尝试扰动。到达锁前不表示成功持锁。**每个新快照都要重新解析。** 以下省略公共字段，短 ID 和摘要为示意，不能直接获批执行。

目录的一行，描述允许的动作：

```jsonl
{"site_id":"lock.before","path":"group-buy-market-domain/src/main/java/cn/bugstack/domain/trade/service/lock/TradeLockOrderService.java","owner":"cn.bugstack.domain.trade.service.lock.TradeLockOrderService","method":"lockMarketPayOrder(UserEntity,PayActivityEntity,PayDiscountEntity)","range":[49,9,49,60],"side":"before","source_sha256":"file-a","anchor_sha256":"stmt-b","risk_refs":["order-lock"],"hotness":"warm","priority":"high","allowed_actions":["MARK","MARK_CCT"]}
```

选点文件的一行，本变体在锁前记录命中并尝试扰动。只观察的变体用同一个 `site_id`，动作改为 `MARK` 并匹配相应模板。不要为每个 seed 复制选点文件。

```jsonl
{"variant":"perturb_lock","site_id":"lock.before","path":"group-buy-market-domain/src/main/java/cn/bugstack/domain/trade/service/lock/TradeLockOrderService.java","owner":"cn.bugstack.domain.trade.service.lock.TradeLockOrderService","method":"lockMarketPayOrder(UserEntity,PayActivityEntity,PayDiscountEntity)","range":[49,9,49,60],"side":"before","source_sha256":"file-a","anchor_sha256":"stmt-b","risk_refs":["order-lock"],"hotness":"warm","priority":"high","action":"MARK_CCT","template_id":"mark-cct-v1","purpose":"扩大同订单请求到达锁前的时间差","hypothesis_ref":"H1"}
```

- 每行通过清单绑定[公共身份](p5-evidence.md)、schema、项目、快照和上游引用。实际记录还需模块、无歧义方法签名、语句类别。`range` 是原始起止行列，均从 1 起、闭区间，列按固定解析器规则计数。摘要分别取原文件和该完整语句的原始字节。
- 程序按快照、模块、相对路径、符号、语句范围、锚点和 `before/after` 生成稳定 `site_id`，同快照跨变体不变。`hotness`（hot/warm/cold）是根据循环和调用路径估计的频度；`priority`（high/medium/low）是本轮验证优先级，分别记录依据。

## 3. 从规划进程交给 worker

1. **生成与冻结**。只在受管快照、授权模块和场景内分析。若解析器需要容器，先满足该动作的授权，不运行项目脚本。目录和选点按路径、原始位置、方向、ID 排序。JSONL 使用 UTF-8 无 BOM、LF 结尾、一行一个严格对象，固定键序和编码；限制行长、条数、总字节。用临时文件原子发布；按实际字节存 SHA-256、长度、行数、访问范围与生成器版本。模型只接收分页和引用。
2. **绑定**。依赖方向是结构 → 目录 → 分变体选点 → 矩阵 → TrialPlan → 审批票据。`plan_hash` 取总计划字节摘要，只写入外层票据和后续收据，不能要求被引用行包含引用者的哈希。E01/E02 验快照、契约、票据、资源和输入摘要；换点、换动作、增加 seed 或次数均需新计划和对应授权。
3. **重读与拒绝**。E07 只按获批引用重读目录和所选变体的文件，核对来源、版本、摘要、行数、每行字段、动作与模板。对原始文件重解析，验证唯一方法和完整块内语句。拒绝截断、空白行、重复键或点、冲突范围、目录外 ID、越界路径、链接、任意 Java 表达式、无花括号分支内插句、不可达的 `after` 等。不得按附近行模糊匹配或退回模型重写。任一点失败，整批拒绝并记录位置和原因。
4. **应用与回映**。每个变体从相同冻结源独立派生；受信环境覆盖层也要核对，影响锚点则重新规划。所有校验通过后在临时副本按文件逆序插入，复解析、核对差异白名单，再整体发布；失败丢弃未发布副本。`locmap.json` 保存原始范围、生成范围、移动后语句范围和双向引用。例：同文件原 49、51 行前各插一行，生成行是 49、52，原语句移到 50、53；生成行标 `synthetic`。原仓只读。

## 4. 变体、种子和重复次数分开控制

锁单示例，A = 入口前，B = 锁调用前。每组各用同一份已验证 JAR、输入集、初态模板和运行配置做 **串行 16 次 ↔ 并发 2 波 × 8 路**。先过串行，后测并发；两侧分别启动，独立 scope。串行失败则阻断对应并发槽。P4 的 2 次串行冒烟单列。

| 变体 | A | B | 服务端 `cct_seed` | 想比较什么 |
|---|---|---|---|---|
| `plain` | 无 | 无 | null | 无业务探针、无额外等待和采集的自然对照 |
| `observation` | MARK | MARK | null | 相对 plain 看观察本身是否影响运行 |
| `perturb_lock` | MARK | MARK_CCT | 17、41、83 | 相对 observation，仅锁前增加有界扰动 |
| `perturb_entry` | MARK_CCT | MARK | 17、41、83 | 与锁前组按相同 seed 比较扰动位置 |

示例关闭 JVM 采集、客户端抖动和强制交错。每个配置独立重复 2 次，上限为 `(1 + 1 + 3 + 3) × 2 × 2 = 32` 个执行槽、512 次请求，不含冒烟。最多 4 份不同源码构建，不是 32 次编译。这是容量示例，不是自动执行额度。先跑 plain 配对；预算有限时预先缩小矩阵，确认即停，未执行保留原因。只测业务时可仅用 plain。

`trial-matrix.jsonl` 的一对槽位（省略公共字段）：

```jsonl
{"pair_id":"lock-41-r2","variant":"perturb_lock","instrumentation_ref":"plan:lock","schedule_ref":"schedule:v1","driver_seed":null,"cct_seed":41,"collect_jvm":false,"replicate_index":2,"requests":16,"slot_id":"lock-41-r2-s","mode":"serial","width":1}
{"pair_id":"lock-41-r2","variant":"perturb_lock","instrumentation_ref":"plan:lock","schedule_ref":"schedule:v1","driver_seed":null,"cct_seed":41,"collect_jvm":false,"replicate_index":2,"requests":16,"slot_id":"lock-41-r2-p","mode":"parallel","width":8}
```

- `driver_seed` 只控制客户端请求抖动；P4 的 `Drive.java` 固定 17。`cct_seed` 只控制被测服务 JVM 的扰动随机策略。未启用为 null，不把同一空操作复制成多次 seed 覆盖。若要比较客户端抖动，另设分组并固定服务端配置；JVM 采集开关也是独立维度。
- 可传显式列表或 `base_seed + n`（依次取 `base_seed + i`，`0 ≤ i < n`），二选一。冻结前展开并检查范围、重复和配额。相同 seed 重跑通过 `replicate_index` 区分。实际随机输入还含策略版本、site、线程或逻辑参与者、调用序号；种子不保证同样交错，不同种子也可能得到相同结果。
- 每对 `pair_id` 共用配方，各 `slot_id` 唯一。去重按[路线图](p5.md)的身份；同槽重复提交收原回执，已启动而结果未知只对账，不重新发 HTTP。每个新槽单独创建 attempt、进程、初态、租约、输出和清理收据。

## 5. 怎样证明这一轮真的按计划执行

- **构建与启动分开**。构建键覆盖源码、覆盖层、编译依赖、镜像/JDK、模板、选点中影响生成代码的字段、编入的驱动与运行库。换点、方向或模板重建。仅换运行期 seed、重复号、串并发参数时，复验 JAR 与内嵌类摘要后复用；禁止用包含整张矩阵的总哈希充当构建键。启动收据另绑实际 JAR、驱动、配置、采集器和当前槽。
- **核对实际值**。worker 设置受保护的 `CCT_SEED` 和本次输出位置，禁止自定义覆盖。驱动回报实际请求参数；服务 JVM 回报 seed、策略摘要、进程身份和输出归属。只给客户端传参、串错进程、期望与实际不符都不能算有效扰动试验。运行期未启用 CCT 的组不要求 CCT 回执。
- **按点记账**。`MARK` 仅记录到达；`MARK_CCT` 先记到达，再根据获批策略选择 yield、短延时或跳过。热区优先轻扰动；冻结每点次数、延时范围、整轮累计注入额度、日志大小和墙钟超时。原子预留次数和延时额度，yield 计次数但不扣延时。记录运行库引入的同步与开销；额度限制计划注入量，不能保证实际睡眠或总耗时。
- **分流封存**。`probe-hits.json` 汇总命中；`cct-decisions.jsonl` 每次触发记录 attempt、site、线程、序号、seed、热度、请求/获准延时、实测耗时及 `disabled/yield/delay/skipped_site_cap/skipped_budget`，中断与丢失另记。全部跳过不算有效扰动。P5.3 的 `jvm-events.jsonl` 才承载访存、同步和生命周期事件；不得将 MARK 或扰动记录送入 RAPID 充当读写。
- **复核**。按变体、seed、重复序号报告计划数、实跑数、有效对数、违反数、命中与扰动次数、无效/未执行原因和原始引用。缺命中只阻断依赖该点的判断。业务确认需至少两个独立干净并发 attempt 重现同一违反，至少一次在 plain 中，且有独立服务端区间重叠证据；拿不到则列缺口。仅扰动触发保留候选，按[命题分别裁决](p5-evidence.md)。

## 6. 开发验收顺序

| 切片 | 必须做成的正例 | 必须拦住的反例 |
|---|---|---|
| P5.1 结构与目录 | 从指定入口到共享资源，定位跨文件和同文件多点；同一快照重建得到一致的目录行 | 重载歧义、未解边、无安全插入位置只能列缺口 |
| P5.2a 冻结与交换 | 规划进程退出后，新 worker 只用获批引用和冻结输入读回文件，重建相同选择 | 改一字节、删末行、错快照、伪造动作、跨 Run 引用均拒绝 |
| P5.2b 变换与验包 | 同文件多点、不同变体独立回映；核实应用、构建、加载与命中四份结果 | 第二个点漂移不留下第一个点；错误 JAR、无命中、生成行冒充原行分别识别 |
| P5.2c 运行与复核 | 验证示例矩阵展开；至少实测一组换 seed 不重编、同 seed 独立复验、换点重建、同槽恢复不重发 | 错收据、脏初态、预算跳过、日志截断、仅客户端重叠不得抬高结论；取消与超时也走 E14 |

**实现基线**：P4 [业务编排](../src/concuragent/domains/concurrency/business/experiment.py) 在 E07 当场索引并传内存列表，[构建逻辑](../src/concuragent/domains/concurrency/business/maven.py) 固定两处 MARK。P5 要增加跨进程文件边界和独立的变体、调度身份；保留 P4 的历史解释。

<a id="offline-p52"></a>

## 7. 离线验收记录（2026-12-16）

Windows、Python 3.12.15、JDK 17，基于 `feat/p5-diagnosis` 的 `baf8060` 及在途改动。仓库根目录可复核：

```powershell
uv run --offline --locked pytest -q tests/integration/test_study.py tests/integration/test_matrix.py tests/e2e/test_counter_cli.py -m "not jvm and not docker and not live"
uv run --offline --locked pytest -q -m "not docker and not live and not jvm" --cov --cov-fail-under=90.01
```

第二条命令对应 **281 通过、12 排除，含分支覆盖率 90.69%**。本轮用 JDK 解析临时 Java 源文件，另以 `javac --release 17 -proc:none` 编译 Scan 和 Probe。业务包、驱动响应、服务端时间区间、主库、Redis 和清理均为合成输入或测试替身。计数器读取仓库样例，使用固定回执。无外部模型请求。

| 范围 | 有证据的结论 |
|---|---|
| [冻结与交换](../tests/integration/test_study.py) | 规划进程退出后独立消费批准摘要。重算摘要的错行、截断、错动作、跨 Run、源码与模板漂移均被拦截。同行两点的生成行与原语句分离，第二处冲突不发布副本。|
| [矩阵和恢复](../tests/integration/test_matrix.py) | 四变体、17/41/83、两轮共 32 槽；合成包构建 4 次、缓存命中 28 次。完整回执只复核，已启动而回执缺失返回 unknown。模拟取消和超时走 E14。|
| [复算](../src/concuragent/domains/concurrency/study/audit.py) | 两个独立 plain 反例的合成正例在第 4 槽确认，余下 12 槽未执行；仅扰动组违反或仅有客户端并发为候选。删清理凭据、损坏原件或遗漏槽位不能签发；GC 后可复算。JVM 与原子性仍未决。|

复核时从 `report` 的 `experiments[].pairs` 看组别和有效性，从 `trials[].raw_ref` 查原始观测，按同 Run 的 `evidence` 读取。保留运行库、study、objects 和 jobs 内的槽位及清理收据。不要把上述夹具判定计作真实锁单结果。

**后续实测**：本节仅记录首轮离线验收。真实 Maven 构建、业务 HTTP、JVM 样例及 RAPID 等后续结果见 [运行与复核记录](p5-acceptance.md)。
