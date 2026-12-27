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

## 剩余开发与验收总计划

更新：2026-12-26。上文描述产品目标，本节是从当前工作树出发的执行清单；里程碑编号、状态机、预算、JDK 与 BFF 安全边界以 [施工蓝图 v2](重构施工蓝图-v2.md) 为准。表中列的是剩余工作，不要求重做已经实现的基础设施。`开发` 表示还需补产品能力，`实跑` 表示不能用单元测试、模拟事件或历史材料代替，`门禁` 表示交付前的回归验证。

### 当前基线与本次交付目标

- **已有**：单 SQLite/Journal 与契约、M1a 单入口 CLI、M1b 恢复与故障注入、嵌入式只读 BFF、React 的 Projects / Plan / Live Run / Report 四页、SSE 续读、M3 独立工厂控制接口的基础实现、M4 Maven 静态盘点与 JDK profile。React 基线已本地提交（`f330c35`），部分 Core/BFF、CLI 和浏览器验收集成仍在工作树。
- **已核对环境**：Docker 引擎可连接，实验室容器正在运行，有 Java 17 构建镜像。这不是集群健康证明，也不是串行/并行试验、真实 Java 8 或 RAPID 的验收记录。
- **当前真实执行路径**：停止 Core → `workflow-run` 持锁执行预检、实验室与工作副本、串行基线、插桩与并行试验、清理和报告 → 启动同状态目录的 Core → React 按 Run ID 回看。已有浏览器测试验证 SSE 续读，不代表能同时观看这个 CLI worker。
- **目标使用路径**：React 选项目/分析单元 → 定版与清点 → 查看只读计划 → 审批所需动作 → Core 执行；同一浏览器实时看到结构理解、场景、环境、插桩、构建、每轮试验、采集/RAPID、候选复核、清理和报告。有证据缺口时能看到停在哪、缺什么、能否继续。阶段按实际依赖执行，不把串并行对照、跳过或失败强行压成线性进度。

### A. 先交付真实运行和 React 实时流程（P0）

| ID | 类型 | 剩余任务 | 可关闭标准 |
|---|---|---|---|
| A1 | 实跑 | M1a 单入口基线：确认锁定镜像、JDK 17/Maven 版本、class major 52、实际 JVM 参数及 MySQL/Redis/RabbitMQ 强健康；用隔离状态目录和工作副本跑真实锁单入口 | 串行与并行使用相同 fixture digest；保留运行 ID、构建、断言和工件 SHA；原源码不变；清理 `done`；报告明确 runtime 是 17，记录未取得的 trace |
| A2 | 开发 | 把同一个 runner 接入 Core 的受管执行，由 Core 分配 Run ID、拥有生命周期、租约与回执；BFF 与运行并存，CLI/TUI 继续复用既有状态 | Core/BFF 不重启就能启动和观察 Run；慢工具不阻塞 SSE；单一 writer/epoch 边界不被绕过；不能启动的并行请求明确拒绝，不暗中开启跨项目调度 |
| A3 | 开发 | 补持久化的 Run 列表、筛选与详情，以及阶段/任务/尝试的当前快照与稳定 ID；用增量事件对齐快照游标 | 用户不用手输 Run ID；打开或刷新历史/正在执行的 Run 能恢复正确视图；旧记录缺字段时明确降级，不猜测状态 |
| A4 | 开发 | React 常驻全流程栏、Run 列表与详情、模块/任务树、当前阶段、耗时、阻塞原因、试验进度；展开查看已提交事件、脱敏日志/指标和回执 | **不是只有滚动日志**：能看已完成、执行中、未开始、跳过、等审批、失败、恢复未知和待清理；连接状态与运行状态分开；只有分母已知才显示计数，不造百分比或 ETA |
| A5 | 开发 + 实跑 | 补齐用于驱动全流程的阶段开始/结束、尝试、试验与清理事件；验证快照 + SSE 游标续读、缺口重新同步和现场重连 | Edge/Playwright 从真实 Docker Run 开始观察到清理、报告；中途刷新或断线后恢复到同一 Run，不漏、不重；最终页面与持久化回执一致 |

### B. 计划、审批、环境和执行控制（M3，P1）

| ID | 类型 | 剩余任务 | 可关闭标准 |
|---|---|---|---|
| B1 | 开发 | 接通 React「选目录 → 预检 → 选分析单元 → 快照/计划 → 执行」；明确本地路径、权限、只读预览和旧 Run 的边界 | 单纯预检和 `plan-only` 不启动容器或请求模型；计划展示模块、任务、环境、场景和待审批动作；本地目录主路径验收通过 |
| B2 | 开发 | 待审批列表与风险卡片：环境准备、SQL/fixture、插桩和执行按实际需要签发票据；替代手填 hash 的联调页面 | 用户能看变更、影响和证据引用；票据绑定 Run/计划/动作，有效期与单次消费受 Core 校验；过期或计划变化需重新审批，重复请求无副作用 |
| B3 | 开发 | Core worker 安全点执行 pause/resume/cancel；补请求状态、worker 确认、回收协调与待清理操作 | UI 区分已请求与已暂停/取消；取消先停止或确认 worker 安全退出，再清理本 Run 资源；重复请求键、网络重试与重启不重复执行 |
| B4 | 开发 + 实跑 | Environment Manager：受管拓扑和健康、快/集群 profile、版本化初始化与 effective config、容器网络与资源所有权、按 Run/Trial 隔离和配套清理视图 | MySQL schema、Redis 前缀、RabbitMQ vhost 等隔离可验证；每轮复位与摘要可追溯；依赖不健康、缺 SQL、超时有明确阻塞；无生产网络和凭据泄漏 |
| B5 | 开发 + 门禁 | 受管 worker 的启动对账与异常分支，贯通恢复事件、状态快照和 React；保留未知副作用与显式处置入口 | 在 Core 路径复验 ≥5 个副作用边界，覆盖崩溃、取消/重启、失效 owner、清理失败；未知不自动重跑，已声明清理不重复派发；原有离线故障矩阵继续通过 |

### C. 从单入口扩展为完整并发分析（P1；在 A 的真实基线之后）

| ID | 类型 | 剩余任务 | 可关闭标准 |
|---|---|---|---|
| C1 | 开发 | 完整快照/工作副本与模块清单接入同一调度，细化 `ProjectProfile`、模块任务及文件覆盖账本 | 识别套件、Maven reactor 与启动单元；`full-module` 范围由程序生成，最多六模块；文件具可追溯引用或明确 gap；临时更改不写回源仓 |
| C2 | 开发 | 结构理解与场景设计节点：关联共享对象、读写、线程/锁/事务和业务断言，从现有合法入口、测试和配置生成 `ScenarioContract` | 结构和场景交接是有引用的产物；输入或证据不足时阻塞或降级，不编造入口或断言；以锁单入口验证后再加场景 |
| C3 | 开发 + 门禁 | 将所需 Agent 能力接入唯一受预算约束的 AgentLoop；补 typed tools、上下文交接、审计与缓存/记忆失效 | 不新增第二套运行时或状态库；确定性阶段零请求；两个预算档位、重试计费和缺证据拒绝受持久化门禁保护；工具权限、时间和资源上限有效，不把凭据放入模型或报告 |
| C4 | 开发 + 实跑 | 完整插桩与实验编排：锚点校验、审批绑定、diff/locmap、可回滚副本、受控扰动、构建工件复用、多 seed/repeat 与每轮初态复位 | 非法或漂移锚点拒绝；源/插桩位置一一可查；同一适用 JAR 可复用多轮；每轮记录 seed、断言、超时、日志与回执，区分基线和受扰动试验 |
| C5 | 开发 + 实跑 | 真正的 JVM trace 采集、目标命中与完整性门、RAPID 输入转换、隔离执行和源码映射 | 产出 `TraceQuality` 与 `RapidResult`；未命中、轨迹残缺、不适用或工具失败明确记录；业务 MARK、业务断言和 JVM 算法证据不互相冒充 |
| C6 | 开发 | 候选生成与独立复核：候选单与复核队列、证据包、隔离复核会话和结论 | 复核重新读取源码与证据，不继承发现者读取资格；支持、排除和证据不足均有可追溯理由；可从 React 查看复核过程与最终结论 |
| C7 | 开发 | Evidence/RAPID 与 Report 工作台：受快照约束的源码行跳转、证据详情、轨迹/锁关联、证据缺口与下载 | 证据可由 snapshot SHA、行号、artifact SHA、event seq 回查；报告区分 `confirmed` / `not_reproduced` / `inconclusive` / `partial`，包含失败任务与清理；主交付验证 JSON、Markdown 和 HTML 导出，PDF 单独验收 |

### D. 泛化、兼容与用户交付（M4 与最终门禁）

| ID | 类型 | 剩余任务 | 可关闭标准 |
|---|---|---|---|
| D1 | 开发 + 实跑 | 真正的 Java 8 runtime 支持：准备受信镜像，将 profile 接入可执行路径，实测 JDK 8 与 17，归档版本、镜像、字节码与运行实证 | 能显式区分 JDK 17 运行 Java 8 字节码与真实 JDK 8；profile 声明本身不算运行证据 |
| D2 | 开发 + 验收 | 通用 Maven/Spring Boot 适配器与套件视图：在已有静态盘点上补配置来源、入口和依赖边界；逐项评估 `s-pay-mall-ddd` 与通用项目的构建/场景/试验能力 | 两个真实 Maven 根工程盘点可复验；suite 依赖与 `group-buy-web` 静态代理关联可查；不能动态执行的项目和配置明确报 gap，不冒充端到端支持 |
| D3 | 开发 + 验收 | 工具链与性能：建立构建/试验/事件读取基线、完善安全缓存与失效机制；整理 adapter 契约与接入说明 | 源码/POM、镜像、JDK/Maven、fixture 或工具输入变化时，相关缓存不误命中；报告冷/热结果与限制，不凭空给性能承诺 |
| D4 | 开发 + 门禁 | 完善 React 启动指引或本地启动器、生产构建、迁移/回退说明；维护本地 BFF 的 bootstrap/cookie、Host/Origin/CSRF 与 Run 工件隔离 | 只绑定 loopback，生产和 Vite 开发入口均可复验；浏览器不直读状态目录，常规 URL/日志/localStorage 无 token；旧库、旧 Run、CLI/TUI 能按约定读取 |
| D5 | 门禁 | 修复或定位 Textual 项目切换偶发失败；跑全量离线覆盖、lint、格式、mypy、大小、Schema/TS 零漂移与 Web build；重跑 Docker/JDK/Edge E2E | 最近覆盖率 91.55% 但有 1 个失败，不算通过。最终门槛是离线全绿且覆盖 ≥90.01%，并有真实执行、浏览器从预检到报告的证据；保留失败、拒绝、断线及待清理负例 |
| D6 | 门禁 | 更新最终验收记录、运行手册和限制清单；区分未合并工作、静态证据、模拟测试、真实运行 | 每个关闭项可追溯到代码和测试/运行记录；记录 Run ID、版本、工件引用与遗留 gap，不把只读/历史回看当新一轮动态验证 |

### 独立排期，不混入本轮验收

- `group-buy-web` 是外部 Vue 项目，不是本仓 React 工作台。它的真实流量、代理重写及两个后端的动态联动要单立范围和验收；M4 默认只承诺静态关联与明确 gap。
- 远程仓库接入、PDF 导出、更多适配器（如 Gradle）、更多场景和多项目并行需各自明确需求与验收。它们不阻塞首条本地实时闭环，也不能用现有 Maven 盘点或 JSON 报告宣称完成。
- 不扩大到自动修复、通用 Agent 市场、完整 JMM/死锁引擎，或无实验支撑的跨服务结论；不修改外部示例项目原仓，不改已提交迁移，不增加第二状态源。

**排期顺序**：A1 先取得真实基线；A2/A3 接通后交付 A4/A5，优先解决“运行中看得到整条流程”；再把 B 的审批、环境与恢复接入，按 C1–C7 逐段补齐分析证据链。D1–D4 可在基础路径稳定后并行；D5/D6 在整体验收收口。任何一项缺环境或证据，保留为阻塞或未验收，不勾选完成。
