# ConcurAgent 重构计划：React 工作台与并发分析闭环

> 版本：2026-12-26
> 目标仓库：`D:\agent\ConcurAgent`
> 参考实现：`D:\agent\ConcurFlow`
> 示例工程：`D:\develop\group-buy-suite`

## 结论先行

当前项目不应该继续在 Textual TUI 上堆页面，也不应该把 `ConcurFlow` 和 `ConcurAgent` 作为两个服务同时运行。正确路线是：以 `ConcurAgent` 作为产品主仓，保留它已经完成的项目接入、送测审批、批次、SQLite 状态和本地实验室；把 `ConcurFlow` 已验证的 workflow、sandbox、CCT、RAPID、context、memory、trace 和报告能力迁入同一运行内核，建立一套规范契约，再用 React 做薄客户端。

前端重写必须和后端契约一起做，但 React 不直接执行命令、不读 SQLite、不读 `core.json`。浏览器只访问本地 BFF，通过 HTTP + SSE/WebSocket 订阅受控事件。`concuragent tui` 保留为离线恢复和运维回退入口。

## 现状判断

| 领域 | 已有能力 | 当前阻塞 | 处理决定 |
|---|---|---|---|
| 项目输入 | `project_inspection.py`、快照/指纹、Intake 入口 | 只读检查和可执行分析混在一起；对 Maven 多模块/Spring Boot 的识别不足；`group-buy-suite` 本身没有根 POM，而是包含两个 Maven 根工程 | 引入通用 `ProjectManifest` 与项目适配器，允许一个目录包含多个可选分析单元 |
| Agent 运行时 | Core、JSON-RPC、SQLite、审批、预算、工具权限、Trace | 当前主仓没有完整的仓库级 11 步动态工作流 | 迁入 ConcurFlow 的 workflow/runtime 能力，保留一个 AgentLoop |
| 业务实验 | `group-buy` 固定适配器、JVM 采集、部分 RAPID | 业务逻辑、固定类名、固定 DDL/配置写死，不能泛化陌生 Maven 工程 | 抽象 `ProjectAdapter`，先交付 `GroupBuySuiteAdapter` |
| 中间件 | `infra/lab/compose.yaml` 已有 MySQL 双节点、Redis 三节点、RabbitMQ 三节点和 internal network | 缺少应用配置合并、SQL 初始化、健康检查、命名空间和按 seed 恢复编排 | 建立 Environment Manager 和 Fixture 契约 |
| 前端 | Textual TUI、RPC 方法基本齐全 | 不是面向送测人员的工作台；事件、证据、审批和报告割裂 | 新建独立 `web/` React workspace |
| ConcurFlow | 完整 workflow、Docker/Maven/CCT/JVM/RAPID/报告、agent loop/context/memory/trace | Web 还是静态页面；与 ConcurAgent 存在第二套状态/任务语义 | 只移植能力和契约，不保留第二套产品运行时 |

实习资料里的真实复盘已经说明问题不在“再加一个模型”：曾有 29 次请求、191,900 Token 仍停在依赖补证，也有 24 次请求、151,132 Token 只完成结构和构建确认，没有进入动态实验。固定的 group-buy 运行器、Docker、JVM 和 RAPID 已有通过记录。因此下一轮优先解决阶段交接、预算准入、环境准备和证据闭环，而不是先扩充模型数量。

## 三种视角的讨论结论

- **GPT/架构视角**：程序必须负责确定性工作：模块清点、快照、状态机、预算、审批、构建、恢复、清理和证据引用；模型只负责理解、提出假设、选择合法的探针和场景。
- **Claude/审计视角**：每条结论都要能回到源码快照、实验身份、原始事件和复核记录。`confirmed`、`not_reproduced`、`inconclusive`、`partial` 不能由模型自由填写，必须由质量门和证据规则决定。
- **Antigravity/产品视角**：用户看到的不是日志墙，而是一条清晰的进度轨道、阻塞原因、证据抽屉和可下载报告。页面优先展示“这次分析到了哪一步、为什么停、下一步能做什么”。

厂商名称不进入工作流状态和报告判定。不同模型可以作为 `recon`、`structure`、`scenario`、`instrumentation`、`audit`、`trace_analysis`、`review` 角色的可插拔 Provider；默认不做并行多模型烧预算，必要时再对同一 evidence packet 做 shadow 复核。

## 目标架构

```mermaid
flowchart LR
  U[React 工作台] --> BFF[本地 BFF\nREST + SSE/WebSocket]
  BFF --> C[Core / AnalysisService]
  C --> W[Workflow 状态机]
  W --> L[唯一 AgentLoop]
  L --> T[Typed Tools]
  W --> E[Environment Manager]
  W --> X[Build / Scenario / CCT]
  W --> R[RAPID / Candidate / Review]
  C --> S[(SQLite + 不可变 Artifacts)]
  T --> S
  E --> D[Docker Middleware Lab]
  X --> D
  R --> S
```

主仓目录建议收敛为：

```text
src/concuragent/
  workflow/       # 11 步流程、状态、节点、阶段交接、恢复
  runtime/        # AgentLoop、预算、重试、取消、进度
  projects/       # ProjectManifest、Adapter、Maven/Spring Boot 解析
  environment/    # compose、健康检查、fixture、profile 覆盖、清理
  sandbox/        # Docker/Maven/应用启动/资源限制
  instrumentation/# 探针计划、应用、locmap、diff、审核
  rapid/          # JVM 轨迹转换、RAPID 执行和结果映射
  evidence/       # 证据索引、引用、质量门、复核包
  reports/        # JSON/Markdown/HTML/PDF 渲染
  api/            # BFF、REST、SSE、OpenAPI
  ui/             # 仅保留 TUI 回退
web/              # React + TypeScript + Vite
infra/lab/        # 本地中间件集群和受管模板
```

只保留一套 Run/Job/Artifact/Trace/Approval 语义和一套 SQLite 状态来源。迁移期间可以提供兼容 RPC，但不能继续复制两套 JobStore、预算账本、报告状态或 AgentLoop。

## 11 步完整流程

| 步骤 | 程序负责 | Agent 负责 | 产物和质量门 |
|---|---|---|---|
| 1. 复制并定版 | 复制源码到 `snapshot/`，过滤日志/构建输出，计算文件清单和源码 SHA，记录 JDK/Maven/配置版本 | 说明分析目标 | `SnapshotIdentity`；原仓库只读；后续修改只发生在 `workspace/` |
| 2. 模块清点 | 解析根 POM、reactor、子模块、源码/测试目录，程序生成完整任务清单 | 确认应用承载模块、启动方式和业务边界 | `ModuleInventory`、`AnalysisTask[]`；模型不能自行挑几个文件 |
| 3. 逐任务理解 | 提供受限 read/search/symbol/reference 工具和文件覆盖账本 | 识别共享对象、读写方、线程来源、锁/volatile/事务边界和业务不变量 | `StructureAnalysis`；每个文件有引用或明确 gap |
| 4. 设计触发场景 | 解析已有测试、HTTP 入口、Mapper、DDL、配置，检查合法输入 | 提出入口、并发动作、业务断言、所需 MySQL/Redis/RabbitMQ 和数据前提 | `ScenarioContract`；缺少前提必须标 `needs_evidence` |
| 5. 准备环境 | 启动/复用受管 Docker 集群，做健康检查，建命名空间，执行版本化 SQL，生成 profile/env 覆盖 | 选择必要依赖和初始化顺序，不能取得凭据 | `EnvironmentPlan`、健康回执、fixture digest、配置差异；未就绪不得进入构建 |
| 6. 插桩计划与审核 | 由 JavaParser/语句目录验证锚点、保存计划哈希，审核后才修改副本 | 选择扰动探针、记录探针、JVM 采集点并解释原因 | `InstrumentationPlan`、审批票据、`locmap`；非法锚点整批拒绝 |
| 7. 控制扰动 | 频率、seed、热点上限和超时由程序控制；保留 diff 和原始行映射 | 只建议关键位置和优先级 | `revision-N/`、diff、locmap、扰动配置 |
| 8. 构建并执行 | 在隔离容器编译一次 JAR，按 seed 启动应用、等待就绪、执行场景、恢复初态 | 解释失败并决定是否需要修订 | `BuildArtifact`、`TrialResult[]`、stdout/stderr、业务断言 |
| 9. 采集质量与 RAPID | 校验目标方法命中、共享访问、事件完整性，再转换 RAPID 轨迹并执行算法 | 判断缺口是场景、插桩还是算法输入问题 | `CoverageCheck`、`TraceQuality`、`RapidResult`；未命中不能交给算法冒充零告警 |
| 10. 候选与独立复核 | 为每候选创建隔离 review session，强制重新读取源码和证据 | 分析告警、业务断言和源码，给出支持/排除/证据不足 | `Candidate`、`ReviewConclusion`；复核不得继承发现者读取资格 |
| 11. 汇总、报告、清理 | 汇总模块、实验、证据和未完成项，渲染下载文件，回收应用/容器/临时资源 | 只补充可引用的解释 | `report.json/md/html/pdf`、cleanup receipt、artifact manifest |

流程状态由程序维护：`draft → planned → approved → preparing → ready → instrumented → built → running → collected → analyzed → reviewing → reported → cleaned`，旁路状态为 `blocked / partial / failed / cancelled / inconclusive`。任何阶段重启都从持久化回执恢复，不以“completed”代替实验成功。

## group-buy-suite 的第一条可交付闭环

先做一个可重复的 `GroupBuySuiteAdapter`，不把它写成核心特例：

1. 先把 `D:\develop\group-buy-suite` 识别为 suite，再列出 `group-buy-market/pom.xml` 和 `s-pay-mall-ddd/pom.xml` 两个 Maven 根工程；每个根工程分别生成 reactor 清单，用户选择分析单元后才进入动态流程。对 `group-buy-market` 再识别 API、APP、DOMAIN、INFRA、TRIGGER、TYPES 等模块，并确认 Spring Boot 启动模块和实际 `mainClass`。
2. 从 `application.yml/properties`、POM 依赖、Mapper XML、DDL 和现有测试合成 `ProjectProfile`，所有来源带路径和 SHA。
3. 从合法的锁单入口生成一个 `ScenarioContract`：商品、活动、用户、团队和库存初态；并发请求数；业务返回；数据库终态；Redis/MQ 观察项；清理方式。
4. 生成测试 profile：服务地址来自实验室运行时注入，原项目配置不被覆盖写回；凭据只存在本机受信配置和容器环境。
5. 先做无插桩串行和并发基线，再做扰动和 JVM 采集；同一 JAR 复用多个 seed，每轮恢复同一 fixture digest。
6. 只在目标命中且事件质量合格后调用 RAPID；业务状态异常和 JVM 字段竞争分别报告。

适配器的接口至少包含：`inspect()`、`inventory()`、`resolve_app()`、`prepare_environment()`、`scenario_catalog()`、`build()`、`instrument()`、`run_trial()`、`reset_fixture()`、`observe_state()`、`cleanup()`。未来接入普通 Spring Boot、Gradle 或其他 Java 项目时新增适配器，不修改核心工作流。

## 中间件实验室设计

现有 `infra/lab/compose.yaml` 可以作为物理集群基线：MySQL 主从、Redis 三节点、RabbitMQ 三节点均在 internal network 中。下一步补齐逻辑隔离和应用感知：

- 资源身份为 `project_id / run_id / task_id / trial_id`；MySQL 使用独立 schema，Redis 使用键前缀，RabbitMQ 使用独立 vhost/queue/exchange。默认使用单节点快速 profile；需要验证复制、分片或消息集群语义时切换到现有的 MySQL 双节点、Redis 三节点、RabbitMQ 三节点 cluster profile。
- `Environment Manager` 解析 POM 和应用配置，生成一份可审计的 effective config；优先级为专用 profile/env 覆盖、受信实验室地址、项目默认配置。
- 每个依赖都有 `healthcheck`、超时、版本、初始化脚本摘要和清理动作。初始化 SQL 只允许来自快照或受信 fixture，禁止模型临时执行任意 SQL。
- 每轮 seed 先验证 fixture digest，再恢复数据库和 Redis；RabbitMQ 清空当前 vhost。正在采集时禁止强制回收，未知状态进入 `cleanup_pending`。
- 被测应用只能接入本次实验网络；禁止连接宿主生产服务，禁止把实验室凭据放入 prompt、报告或浏览器。

## Agent 的设计思想

**Loop**：只有一个 AgentLoop。每次模型请求前做预算、上下文、权限和完成条件预检；等待 Docker/Maven/应用时由程序挂起，收到事件再唤醒，不能让模型轮询。

**Tools**：工具是 typed contract，至少包含 `name/input/output/capability/side_effect/timeout/retry/cache_key/artifact_refs/source_refs`。模型能读源码、查符号、提出计划和解释结果；命令、容器、SQL、写副本和清理必须经过受控 worker。

**Memory**：分为 run memory、project memory、environment profile 和 cross-project experience。当前运行证据优先级最高；跨项目经验只能作为提示，不能替代本次源码和实验。任何源码、POM、fixture、JDK、RAPID 版本变化都使依赖经验失效。

**Context**：按阶段交接结构化事实：structure 交共享对象和锁；scenario 交入口、合法输入和断言；instrumentation 交目标与必要源码；audit 只看准备视图。上下文压缩保留引用、反证、未决 gap 和可重读句柄，不用摘要假装读过源码。

**Safety**：路径白名单、快照绑定、命令 allowlist、容器网络隔离、凭据不进模型、SQL/插桩/执行计划审批、资源/时间/输出上限、幂等 request key、取消和清理回执。浏览器永远不直连状态目录。

**Trace**：所有动作使用统一事件 envelope：`run_id, seq, ts, stage, task_id, type, status, refs, elapsed_ms`。源码读取、模型请求、审批、环境、构建、试验、RAPID、复核和清理都产生事件；SSE 支持 `after_seq` 断线续传，事件序号不可复用。

## React 工作台

`web/` 使用 React + TypeScript + Vite，Tailwind + shadcn/ui/Radix，TanStack Query，React Router，Zustand 只保存布局和选择，Monaco/CodeMirror 展示源码，react-markdown + Mermaid 展示报告。字体用 Inter/IBM Plex Sans，代码用 JetBrains Mono；8px 间距、深 graphite/navy 背景、teal 主色、amber 审批色，最大宽度约 1440px，少用大卡片堆叠。

页面按一条主线组织：

1. **Projects / New analysis**：本地文件夹或仓库地址；预检 Maven/Java/Spring Boot、模块数、测试资料、历史报告和源码指纹。确认后生成只读 snapshot。
2. **Plan**：固定展示 11 步 rail、模块树、任务队列、场景、环境需求和插桩计划。`plan-only` 只是预览，不能创建环境或执行实验。
3. **Environment**：MySQL/Redis/RabbitMQ 拓扑、健康检查、初始化 SQL、effective config、端口和清理状态。危险动作使用审批卡。
4. **Live run**：阶段进度、seed/repeat、日志、线程/coverage/trace 指标，支持暂停/恢复/取消，断线后从 `after_seq` 续传。
5. **Evidence / RAPID**：事件轨迹、共享对象、读写/锁/HB 图、算法输入输出和源码跳转；每一段都显示 snapshot SHA、artifact ref 和行号。
6. **Candidate review**：候选缺陷、证据等级、独立子 Agent 复核和支持/排除/证据不足结论。
7. **Report**：左侧章节目录，中间 Markdown/HTML，右侧 evidence inspector；导出前显示快照、工具链、中间件、seed、覆盖率和清理状态。

状态标签必须显式区分：`plan-only`、`running`、`waiting approval`、`covered`、`confirmed`、`not reproduced`、`inconclusive`、`partial`、`cleanup pending`。不能用绿色的 `completed` 代替这些语义。

BFF 第一批接口：

```text
POST /api/projects/inspect
POST /api/runs
GET  /api/runs/{id}
GET  /api/runs/{id}/events?after_seq=N   # SSE
POST /api/runs/{id}/pause|resume|cancel
GET  /api/runs/{id}/modules
GET  /api/runs/{id}/artifacts/{ref}
GET  /api/runs/{id}/evidence/{ref}
GET  /api/runs/{id}/report
POST /api/runs/{id}/approvals/{hash}
GET  /api/environments/{id}
```

Pydantic contracts 生成 JSON Schema，再生成 TypeScript types；前端 fixture 与现有 `docs/intake/*.json` 对齐。审批请求带 `action_hash/plan_ref/run_id`，过期时显示 stale 并要求刷新，不能重复提交。

## 施工顺序与验收门

**M0：契约和归并边界。** 冻结 `SnapshotIdentity`、`ModuleInventory`、`ScenarioContract`、`EnvironmentPlan`、`InstrumentationPlan`、`TrialResult`、`TraceQuality`、`Candidate`、`ReviewConclusion`、`Report`；选定一个 RunStore、ArtifactStore、BudgetLedger、EventEnvelope。验收是同一运行可以被 CLI、TUI、BFF 读取，且没有第二个状态源。

**M1：先跑通 group-buy happy path。** 只支持一个锁单入口和一个受信 fixture，完成快照、模块清点、环境、串行基线、并发场景、插桩、构建、seed、质量门、RAPID、候选复核、报告和清理。中途失败必须可恢复，未完成项出现在报告。

**M2：接入 BFF 和 React shell。** 先做项目预检、模块树、11 步 rail、状态和报告只读页面；用 mock artifacts 和离线 Core 做 Playwright 验收。React 不等待所有后端能力完成才开始，但不在前端伪造执行结果。

**M3：环境和计划审批。** 完成 compose health、fixture reset、effective config、插桩计划审核和 stale approval。验收包含环境不健康、SQL 缺失、计划变更和取消回收。

**M4：实时运行、证据和复核。** 接入 SSE 续传、代码行跳转、RAPID 结果、候选独立复核和报告导出。验收包含断线、重启、事件乱序、trace 缺口、未命中目标和复核证据不足。

**M5：泛化和性能。** 增加普通 Maven/Spring Boot 适配器、配置来源合并、更多场景类型和缓存；以真实失败样本驱动优化，不先做“通用 Agent 市场”、自动修复、完整 JMM 或死锁引擎。

## 必须通过的验收

- 同一输入先做项目预检不会创建 Run、Job、容器或模型请求。
- `D:\develop\group-buy-suite` 能保存完整快照和指纹，程序生成全部 Maven 模块任务；模型不能缩小范围。
- 计划预览不会执行环境；插桩必须有审批票据和可回滚 diff。
- MySQL、Redis、RabbitMQ 只在受管 internal network 中运行，按 run/trial 隔离，重复 seed 前恢复同一初态。
- 同一 JAR 可以执行多个 seed；目标未命中、事件不完整和 RAPID 不适用时不会生成“零缺陷”。
- 任何候选的独立复核都重新读取源码和证据；报告区分支持、排除、证据不足。
- 断线、进程重启、取消、构建失败、清理失败都能恢复或对账，不能重复执行有副作用的动作。
- 报告可下载 Markdown/HTML/JSON，包含缺陷位置、触发条件、实验与算法证据、复核结论、失败任务和清理记录。
- 原始工程不被修改，报告可以通过 snapshot SHA、artifact ref 和 event seq 追溯。
- Playwright 走完“输入目录 → 预检 → 计划 → 审批 → 运行 → 证据 → 报告”主路径；Textual CLI 回归继续通过。

## 近期可直接开工的十个任务

1. 在 `docs/` 冻结本计划中的核心 Pydantic contracts 和状态枚举。
2. 盘点 ConcurAgent 与 ConcurFlow 的重复 JobStore、预算、Trace、报告模块，确定唯一实现并写迁移映射。
3. 在 `src/concuragent/projects/` 抽象 `ProjectAdapter`，先迁移 group-buy 固定逻辑。
4. 把 `infra/lab` 的 compose 启动、健康检查、schema/namespace、fixture reset 收敛为 Environment Manager。
5. 将 ConcurFlow 的 workflow 节点拆成可恢复状态机，禁止节点内部重复创建模型循环。
6. 给 Core 增加 HTTP BFF 与 SSE，复用现有 `events.subscribe`、`artifact.read`、`report.get` 和审批语义。
7. 新建 `web/` React/Vite，先实现 Project、Plan、Live Run、Report 四页和 mock fixtures。
8. 加入 effective-config、instrumentation-plan、trace-quality 三类证据视图。
9. 用 group-buy 一个锁单入口完成从快照到报告的真实 happy path，并保留失败运行作为回归材料。
10. 用 Playwright + 临时 Docker/SQLite 做恢复、stale approval、未命中目标和 cleanup pending 验收。

这份计划的完成标准不是“页面能动”或“某个 demo 显示 completed”，而是一个陌生使用者给出本地项目后，系统能把版本、模块、环境、实验、算法、复核和报告连成同一条可追溯证据链；做不到的部分也能明确告诉他停在哪一步、缺什么输入、能否恢复。
