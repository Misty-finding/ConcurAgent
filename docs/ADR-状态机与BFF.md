# ADR：状态机与本地 BFF

日期：2026-12-26

## 决策一：单一 SQLite 与显式 transition table

ConcurAgent 继续使用单一 `state.sqlite3` 作为 Run、Task、Operation 和 Event 的权威状态源。写入沿用 WAL/FULL、`BEGIN IMMEDIATE` 与现有 CAS Journal；工作流状态变化由显式 transition table 和纯节点处理器表达。拒绝引入 LangGraph 或 `AsyncSqliteSaver`，避免父 dispatcher、子任务 checkpoint 与 `execution.json` 形成第二套恢复语义。M2 只读 BFF 只查询这些已提交记录，不创建 Run、Job、容器，也不请求模型。

## 决策二：Core 内嵌 FastAPI/Uvicorn 与 bootstrap cookie/CSRF

BFF 由 Core 在同一 asyncio loop 内托管 FastAPI/Uvicorn，保留 TCP JSON-RPC、`core.json` 和 Textual TUI。BFF 需要显式启用，只监听 `127.0.0.1`，关闭会记录查询参数的访问日志，也不信任转发头。Core 持有服务写者锁，并在两个监听都就绪后发布 `bff.json`；停止时关闭监听并移除元数据。

应用启动时生成一次性 256-bit bootstrap code，默认 60 秒失效，只能消费一次。启动器从本机 `bff.json` 读取入口。`/__bootstrap` 成功后用 303 去码并设置 `HttpOnly; SameSite=Strict; Path=/api` cookie。`GET /api/session` 返回 CSRF token，前端只保存在内存。所有请求校验精确 Host 和已提供的 Origin，非 GET/HEAD/OPTIONS 请求还必须提供有效的 `X-CSRF-Token`。生产跳转到 `/`；显式 dev 模式跳转到配置的本地 Vite origin，经 `changeOrigin=true` 的代理访问 `/api`。

可用 `/openapi.json` 生成类型，用 `after_seq` 或浏览器的 `Last-Event-ID` 续读同一 Run 的已提交 SSE 事件。报告和工件通过该 Run 的持久化引用以及 SHA 校验加载。Core 只启用 BFF 的只读路由；项目预检虽然使用 POST，仍不启动 Run、容器或模型。现有审批、cancel、pause、resume、reconcile、Evidence 和 review 路由保留在应用工厂的控制选项中，Core CLI 未开放该选项。

## 本地启动

从 `concuragent serve --help` 可查到全部参数。例如：

```powershell
# Dev：另开终端启动 Vite，使用默认 /api 代理端口 8765
concuragent serve --demo --root . --state-dir .concuragent --bff --bff-dev

# Production：先构建前端，再显式指向可信的 Vite dist 目录
concuragent serve --demo --root . --state-dir .concuragent --bff --bff-dist web/dist
```

不指定 `--bff` 时仍只启动 TCP。仅指定 `--bff` 时提供 HTTP API，不读取任何静态站点目录。`--bff-dev` 只允许 Vite 的 `http://127.0.0.1:5173`，需要代理使用 `changeOrigin=true`；与 `--bff-dist` 互斥。如果用 `--bff-port` 更改默认端口，要同步 Vite 代理。生产模式只提供 `index.html` 和 `assets/`，构建目录须与状态及工件目录分离。`--bff-artifacts` 可以指向生产者的工件目录（默认 `<state-dir>/artifacts`）。

本地启动器等待 `<state-dir>/bff.json` 后，把其中的 `bootstrap_url` 直接交给浏览器。例如在另一个 PowerShell 中执行 `Start-Process -FilePath ((Get-Content -LiteralPath .concuragent/bff.json -Raw | ConvertFrom-Json).bootstrap_url)`。请使用仅当前用户可读的状态目录；不要回显、记录或复制分享该 URL 和会话凭据。入口在 60 秒内只能用一次；需要新入口时重启 Core。

## 启动恢复的所有权边界

`workflow-run` 与 Core 在同一状态目录内共用 `service/writer.lock`。启动器还通过 `local_workflow_owner()` 写入本机租约，并持有该 Run 的 OS 锁，直至执行和记账结束。启动时只扫描当前项目根目录下 `schema_version=1`、仍在运行且有未完成记账的非 legacy Run。Core 必须取得原 Run 的锁并核对已观察到的 epoch 才能接管；租约过期本身不是接管依据。对账只写 SQLite：把中断 attempt 和无法确认的运行中回执标为 `unknown`，把等待清理的取消请求留在 `cleanup_pending`。不启动 worker、不检查或清理外部资源；`runs` 的旧状态列不改写。

没有本机租约凭据的历史 Run、缺少原锁文件、仍在持锁、属于其他项目根或已有外部租约的 Run 均不自动处理。该协议要求本机状态目录及可靠的 OS 文件锁，不能用来接管共享或复制中的工作目录。应使用与 `workflow-run` 相同的 `--root` 和 `--state-dir` 启动 Core。`workflow-run` 是与 Core 互斥的独立命令；当前 Core/BFF 不启动 M1a worker，pause/resume 控制 API 只记事件，取消与 reconcile 也未连接实际 worker 或环境清理。下一步可先将受信启动入口放到 Core 持有服务锁的受管任务中，并用每个 Run 的 worker 生命周期和租约限制后续控制。
