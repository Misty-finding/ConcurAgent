# P5 · 运行与复核记录

> 本页是已有工件的验收记录。下一阶段的跨模块接入、Agent 选例和人效对照见[模块送测技术方案](module-intake.md)，尚不能从这些运行推断。

本页记录 2026-12-16 至 17 日在 Windows、Python 3.12.15、JDK 17、本机 Docker Desktop 的验收。基线为 `feat/p5-diagnosis` 的 `baf8060` 加工作区改动。使用离线模型回执，外部模型请求为零。批准、SQLite 作业、实验、收取和离线复算均使用项目原有流程。适用范围见[诊断协议](diagnostic-scope.md)。

## 真实执行

| 任务 / Run | 证据与裁决 |
|---|---|
| 原版锁单 `039f9ad2d94142e4b3a5c26d74c33387` | 24 槽，384 次请求，12/12 对均有服务端重叠，0 对违反。4 份构建，20 次缓存命中。仅为本次未复现。 |
| 计数器和独立对照 `493bdf8b51d946e4a5a59a9b0ddc0304` | serial、outer、plain 终值 24/24；受控 17、41、83 均为 3/24，仅为候选。下面的字段竞争与区域环来自独立的 ThreadCase 对照。 |

原版快照 `0ac4cffe3eecff0a8b42795cd6b19b6a44eda8eb2948f0562d0a60bf020be1bd`。锁单矩阵：plain、observation、perturb_lock 与 perturb_entry，服务端 seed 17/41，客户端无抖动，每组复验两次。各槽单独重置。24 个不同 attempt，清理后均无本次租约文件。锁前每对 9 次有效扰动；入口按 seed、重复序号依次为 32、32、29、26 次。末次清理已记录 E14。

### JVM 直接线程对照与 RAPID

固定的 [ThreadCase.java](../src/concuragent/domains/concurrency/jvm/ThreadCase.java) 由 JDK 17 独立编译，控制变量为是否加载 Agent。每槽独立禁网容器，用户 10001，内存 256 MiB，JVM 堆 96 MiB，最多 4096 个事件（截断对照为 1 个），事件文件上限 4 MiB。程序顺序、启动、成功 join、同锁释放到获取、volatile 发布分别建边。采集器本身会改变调度，其内部锁不作为业务同步。文件顺序不能替代 HB。

| 对照 | 结果 |
|---|---|
| plain | HB 报事件 5、6；独立图复核 4→5 是冲突对而非 HB 边。线程 14 在第 10 行写、线程 13 在第 9 行读，同一对象 4 的 `value:I`，双向均不可达。仅确认该次样例的数据竞争。 |
| monitor、distinct、publication | 同一 monitor、不同实例、volatile 发布下均无 HB 竞争见证。 |
| region | HB 无竞争。声明 `update` 的读改写不可拆分，真实区间完整，Aerodrome 告警。独立复核两条跨区域冲突为 (2,6) 和 (6,9)，确认这两个区域不能串行化。 |
| gap、limited | 未闭合的线程交接、事件额度截断，质量不足，未送入引擎，不计作安全。 |

SHB 单列候选，绝不将预测当成真实发生。HB 只在已审的直接线程样例做强判；区域复核限两个已声明区域的双向冲突。Spring 控制器未覆盖外部同步、线程池和跨进程语义，即使采集成功也不签发 JVM 无竞争或有竞争结论。计数器正式运行在 V03 首次复算时发生路径参数错误，修正后沿原作业从 V03 继续，无第二次提交。

### 无效运行也计入总清单

同一运行库中另有一次锁单运行因 `invalid_observation` 未决；独立结算运行因 `invalid_request` 未决。结算串行原件中 16 条请求均能与服务端记录配对，业务码 0000 有 2 条、0001 有 14 条，日志摘要为 `database_error`。这只能说明串行对照无效，不能定位具体数据库根因。并发槽未启动，已完成清理。

旧版汇总将未通过校验的槽显示为 0/2，因为它只计成功进入试验列表的收据。复核时要分别记录实际发出、收到回执、可供裁决的数量和未启动原因。上述两次无效运行不并入前述 12 对有效锁单结果，结算仍待有效对照。

## 可复验入口

在仓库根执行。最小离线回放只读取[归档夹具](../tests/fixtures/p5-threads.json)，无需引擎或容器。完整离线门禁会执行本地计数器和 Java 源码解析，排除 Docker 及付费请求。

```powershell
uv run --locked pytest -q tests/integration/test_jvm.py
uv run --locked pytest -m "not docker and not live" --cov --cov-fail-under=90.01
```

实际采集需要本地 Docker、构建好的受信 Agent 和已核验的引擎。Agent 从 ConcurFlow 的受限采集器移植，包名、事件描述符、类变换记录、限额和归属校验已调整。RAPID 上游为 [focs-lab/rapid](https://github.com/focs-lab/rapid/tree/2319146d8afa1f44fb849a21cb7c271a1324d596)（MIT）。`--source` 指向已验证的本地 src、lib、LICENSE 目录；脚本检查固定输入摘要，重新编译，不依赖旧仓 class 文件。引擎或组件缺失不会产生零告警结论。

```powershell
mvn -o -f infra/java/jmm-agent/pom.xml package
uv run --locked python scripts/prepare_rapid.py --source <已核验的RAPID源码目录>
uv run --locked concuragent counter --root examples/counter --demo --backend docker --collect-jvm --json
```

业务入口在 `business --demo --root <只读快照>` 后指定 `--matrix lock` 或 `--matrix settlement`。未给 seed 时默认 plain；锁单可重复传 `--cct-seed`，配合 `--repeats 2`。服务采集使用单独的 `--collect-jvm`，先关闭后开启，不和 CCT 混跑。每次运行需核对新的审批票据。结算固定先锁单一次，限定目标人数为三、当前一笔订单和支付时间在有效期内。只将 0000 和有明确更新行数语义的 0004 纳入复核，要求至少一次成功、同一单终态已付、完成人数增量 1、团队未成团且无成团通知。串行失败阻断并发；异常业务码和运行异常不能确认并发因果。

本轮私有运行库为仓库下 `.concuragent/p5-final`，报告在 `runs/<run_id>/reports/`。查原件使用同一 Run 的 evidence；复算无须原容器、源码仓、模型或引擎。移动时保留 state.sqlite3 和完整的 runs 目录，不能只复制渲染报告。评估以明确标签的样例为分母，原始业务快照另列，未提供留出集。

```powershell
uv run --locked concuragent report <run_id> --state-dir .concuragent/p5-final --json
uv run --locked concuragent evidence <run_id> <ref> --state-dir .concuragent/p5-final --json
uv run --locked python -m evals.p5 .concuragent/p5-final <run_id> [更多运行ID]
```
