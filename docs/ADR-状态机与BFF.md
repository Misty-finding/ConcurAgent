# ADR：状态机与本地 BFF

日期：2026-12-26

## 决策一：单一 SQLite 与显式 transition table

ConcurAgent 继续使用单一 `state.sqlite3` 作为 Run、Task、Operation 和 Event 的权威状态源。写入沿用 WAL/FULL、`BEGIN IMMEDIATE` 与现有 CAS Journal；工作流状态变化由显式 transition table 和纯节点处理器表达。拒绝引入 LangGraph 或 `AsyncSqliteSaver`，避免父 dispatcher、子任务 checkpoint 与 `execution.json` 形成第二套恢复语义。M2 只读 BFF 只查询这些已提交记录，不创建 Run、Job、容器，也不请求模型。

## 决策二：Core 内嵌 FastAPI/Uvicorn 与 bootstrap cookie/CSRF

BFF 由 Core 在同一 asyncio loop 内托管 FastAPI/Uvicorn，保留 TCP JSON-RPC、`core.json` 和 Textual TUI 回退。独立进程会增加生命周期与 IPC 同步成本。PR-6a 提供应用工厂和嵌入用的 Uvicorn 配置；后者只监听 `127.0.0.1`，关闭会记录查询参数的访问日志，也不信任转发头。

应用启动时生成一次性 256-bit bootstrap code，默认 60 秒失效，只能消费一次。启动器从本机 `bff.json` 读取入口。`/__bootstrap` 成功后用 303 去码并设置 `HttpOnly; SameSite=Strict; Path=/api` cookie。`GET /api/session` 返回 CSRF token，前端只保存在内存。所有请求校验精确 Host 和已提供的 Origin，非 GET/HEAD/OPTIONS 请求还必须提供有效的 `X-CSRF-Token`。生产跳转到 `/`；显式 dev 模式跳转到配置的本地 Vite origin，经 `changeOrigin=true` 的代理访问 `/api`。

PR-6b 可用 `/openapi.json` 生成类型，用 `after_seq` 或浏览器的 `Last-Event-ID` 续读同一 Run 的已提交 SSE 事件。报告和工件通过该 Run 的持久化引用以及 SHA 校验加载，启动器须把生产者使用的工件目录交给 BFF。PR-7 的控制路由继续使用同一会话和 CSRF 边界，再由 Core 处理写入、审批和幂等请求。
