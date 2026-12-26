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

BFF 建立 HttpOnly cookie 后重定向到工作台。超时则重启 Core 取得新入口。工件默认从 `<state-dir>/artifacts` 读取；如果 Run 使用了其他目录，可用 `--bff-artifacts` 指定。工作台按已有 Run ID 读取，不能创建或枚举 Run。

Core 不开放浏览器写入。控制接口可通过 BFF 工厂的 `enable_control=True` 在隔离测试环境联调；暂停和恢复只记录请求，不改变 worker 的实际状态。
