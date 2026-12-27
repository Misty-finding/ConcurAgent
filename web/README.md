# ConcurAgent 工作台

需要 Node.js 20.19+ 或 22.12+。在仓库根目录运行：

```powershell
npm --prefix web ci --no-audit --no-fund
npm --prefix web run dev
```

打开 `http://127.0.0.1:5173` 可查看离线计划。Vite 将同源 `/api` 请求代理到本机 `127.0.0.1:8765`。生产构建用 `npm --prefix web run build`。契约变更后运行 `uv run --offline --locked python scripts/export_ts_types.py` 再提交生成文件；加 `--check` 只比较，不写文件。

在仓库根目录的另一个 PowerShell 窗口启动只读 Core BFF。读取 `workflow-run` 的记录时，把 `--root` 和 `--state-dir` 换成该命令使用的路径。

```powershell
uv run --locked concuragent serve --demo --root examples/mini --state-dir .concuragent --bff --bff-dev
```

生产模式不需要 Vite 服务。先执行 `npm --prefix web run build`，再把启动命令里的 `--bff-dev` 换成 `--bff-dist web/dist`。

启动后 60 秒内，在另一个 PowerShell 窗口交给浏览器打开一次性入口，不打印其内容（目录须与上面相同）：

```powershell
Start-Process ((Get-Content .concuragent/bff.json -Raw | ConvertFrom-Json).bootstrap_url)
```

BFF 建立 HttpOnly cookie 后重定向到工作台。超时则重启 Core 取得新入口。工件默认从 `<state-dir>/artifacts` 读取；如果 Run 使用了其他目录，可用 `--bff-artifacts` 指定。默认工作台可浏览或按 ID 打开已有 Run。

默认 Core 不开放浏览器执行。启动 `serve` 时显式指定 `--bff-managed-m1a`、`--workflow-image-id` 和 `--workflow-class-major`，可为该 Core 配置的项目开放受管入口。浏览器会话仍显示 `read_only`，并单独标记「受管 M1a 已启用」。

在计划页预览固定的 `group-buy-market` 单元，核对 Core 返回的计划摘要、阻塞项、执行影响和完整计划，随后分别批准、启动。批准后未启动的有效票据可从审批列表重新查看。启动成功后自动打开对应的 Run。重试键仅在当前页面会话的内存中保留；如果在启动结果未知时刷新页面，请先检查已有 Run 和审批列表。

受管入口不开放暂停、恢复、取消或旧审批接口。旧控制接口可通过 BFF 工厂的 `enable_control=True` 在隔离测试环境联调，不能与受管入口同时开启。

## M2 浏览器验收

在仓库根目录运行。需要本机 Chrome；使用 Edge 时，先设置 `$env:WORKBENCH_BROWSER_CHANNEL = 'msedge'`。Playwright 仅安装到独立测试目录，不改项目依赖或锁文件。

```powershell
npm --prefix web ci --no-audit --no-fund
npm --prefix web run build
npm --prefix web/node_modules/.workbench-smoke install --no-save --package-lock=false --no-audit --no-fund playwright-core@1.58.2
uv run --locked python -X utf8 web/tests/workbench_fixture.py
uv run --locked python -X utf8 web/tests/managed_workflow_fixture.py
```

测试启动真实的嵌入式只读 Core BFF，使用临时状态目录和仓库内的 Maven 元数据，不运行 Maven、Docker 或模型。覆盖四个页面、一次性入口与浏览器存储、SSE 游标续读、只读边界及报告证据缺口。失败时可用 `$env:WORKBENCH_SCREENSHOT = 'web/dist/workbench-failure.png'` 保存截图。

受管测试使用真实 BFF 路由和模拟 worker 探针，覆盖固定计划、审批、失效、响应丢失后的原键重试以及自动打开 Run。不会启动实验室或调用模型。
