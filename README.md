# ConcurAgent

ConcurAgent 面向需要接收多个研发组代码的测试团队。它把 Java 并发测试中的源码调查、隔离执行、轨迹分析和报告复核串起来，给出测试覆盖范围、冲突证据与未决项。长实验交给没有模型权限的后台进程。

默认使用仓库自带的 Java 样例或合成夹具。业务源码只读；动态试验限获批的隔离副本，用合法测试输入经正常入口执行，并保持既有权限控制。详见[诊断用途与实验范围](docs/diagnostic-scope.md)。

**第一次开发**：从 [S1a 文件级任务卡](docs/intake/s1-contracts.md) 和 [示例输入与预期摘要](docs/intake/s1-example.json) 开始。只解析本地测试材料和验证回执。下面的业务命令是其他场景的使用说明，不是完成 S1 的前置步骤。

## 当前开发与已验证范围

**[模块送测与验收（S1–S5）](docs/module-intake.md)**：支持登记样例、检查并冻结计划、在覆盖不足时申请一次独立补测，以及比较人工、脚本和 Agent 的批次结果。可先按 [批次操作说明](docs/intake/s5-batch.md#本地操作) 离线预览。实际工具链与人效试点单独验收。

本地功能分支已支持计数器、受限业务对照和独立线程样例。`--collect-jvm` 下的直接线程复核来自固定样例，不能归因到计数器或业务服务。锁单有等量实测，结算已接入但有效对照仍待验收。P3/P4 的编辑与参考逆操作只解释历史对照。

[现有诊断命令](docs/diagnose.md) · [实测记录](docs/p5-acceptance.md) · [P5 能力基线](docs/p5.md) · [工具与 Trace](docs/p5-tools.md) · [业务插桩协议](docs/p5-instrumentation.md) · [证据规则](docs/p5-evidence.md)

## 拼团锁单：受控业务诊断

需要受信的 group-buy-market 多模块源码、离线编译镜像和专用实验室。先按 [P4 手册](docs/p4.md) 准备环境。下面使用离线决策；实际启动 Spring Boot、发 HTTP 请求并核对数据库。默认等待逐次批准，命令应在仓库根执行。

```powershell
uv run --locked python scripts/lab.py check
uv run --locked concuragent business --demo --case original --root $env:CONCURAGENT_BUSINESS_ROOT
```

只验证同用户同订单重试。人工负对照仅用于核对诊断能力，和原版结果分开归档。用 `concuragent report RUN_ID` 离线复算。报告只覆盖该业务命题，不能据此判断 JVM 数据竞争。

## Java 计数器与共享中间件

以下演示使用本地 JDK 17、仓库自带样例和离线决策，构建与试验真实执行：

```powershell
uv sync --locked
uv run --locked concuragent counter --demo --backend local --root examples/counter
```

按[诊断手册](docs/diagnose.md)核对并批准样例动作，再用 `concuragent report RUN_ID` 查看证据。无中间件的样例无需启动实验室。[P3 历史实测](docs/p3.md)与[共享集群手册](docs/lab.md)分别记录旧对照和专用依赖环境。

## 先试终端界面（无需密钥）

仓库根目录执行 `uv sync --locked` 后，在两个终端分别运行：

```powershell
uv run --locked concuragent serve --demo --root examples/mini
```

```powershell
uv run --locked concuragent tui
```

输入一个问题，按 F6 查看原文。演示只用固定响应；[P2 手册](docs/p2.md)包含真实模型配置、费用、修复、审批、回查和 P3 交接。

工作台支持从本机目录开始检查项目。启动 Core 时可同时指定登记样例仓：

```powershell
uv run --locked concuragent serve --demo --root examples/mini --intake-root .
uv run --locked concuragent tui
```

在界面输入绝对路径或按 F3「打开本地项目」，确认后只做本机只读工程检查；不会把路径当成演示问答，也不会自动启动测试。项目页会列出构建文件、Java / Spring Boot 声明、Maven 模块、测试资料、历史资料和当前不支持执行的原因。登记样例通过「登记样例」进入预览、审批、推进和证据回看流程；演示问答、外部项目检查和登记样例送测分别显示。

## 开发环境

使用 uv 管理 Python 3.12.15 和项目独立的虚拟环境。克隆后在仓库根目录运行：

```powershell
uv sync --locked
uv run --locked concuragent doctor
```

基础环境不需要模型密钥、JDK 或 Docker。新增依赖用 `uv add`，开发依赖用 `uv add --dev`，同步提交 `pyproject.toml` 和 `uv.lock`。

## P0：复算冻结基线

```powershell
uv run --locked python -m evals.baseline
```

在源码仓库运行。预期规划 18,434、审核准入峰值 26,462、分析 24,011、三次实耗合计 13,152。把旧余额 25,019 代入，审核会差 1,443。输入、有效范围和历史来源见[迁移清单](docs/migration-map.md)。

## P1：现场演示读、改、测、回查和恢复

在仓库根目录运行。示例仅使用受信的 [Python 小项目](examples/repair) 和[固定动作计划](examples/repair.json)。计划没有授权能力；这里显式允许修改独立副本和运行样例的本地 unittest。测试是真实的 Python 进程，副本隔离文件变更，但不提供系统沙箱，请只运行自己信任的源码和计划。

```powershell
$demoRun = uv run --locked concuragent run examples/repair.json --root examples/repair --allow-edit --allow-test --pause-after R07 --json | ConvertFrom-Json
$demoRun.run_id
uv run --locked concuragent status $demoRun.run_id
uv run --locked concuragent resume $demoRun.run_id
uv run --locked concuragent evidence $demoRun.run_id 2 --lines 6
uv run --locked concuragent evidence $demoRun.run_id 3
uv run --locked concuragent trace $demoRun.run_id
```

R07 已提交响应，状态为 paused、下一步 R08。恢复后 6 轮分别是：读 calc.py → 2 项中 1 项失败 → 生成补丁 → 同一组 2 项全部通过 → 回看旧日志 → 再读修改后的源码。#2 是失败日志，#3 是差异，#4 是复测日志，#6 是副本源码。原目录不变。回查也支持 JSON 结果中完整的 ref 摘要。

- 不需要暂停就去掉 `--pause-after R07`；也可在 T04 后暂停。通过 `concuragent runs` 找回最近的运行 ID。终态的 resume 只返回已封存结果。
- `--state-dir` 指定工作区外的可信状态目录，每条命令应使用同一个目录。默认 Windows 为 `%LOCALAPPDATA%\ConcurAgent`，其他平台使用 XDG_STATE_HOME 或 ~/.local/state 下的 ConcurAgent。SQLite、工作副本和工件留在本机。
- `--tokens` 是离线模拟单位上限（脚本输入、上一步预览与输出的 UTF-8 字节），不是模型分词或实际费用；`--turns` 限制已预留的轮次。超额封存 partial。没有模型凭据、没有外发、没有自动扩大预算。
- `run` 与 `resume` 完成或主动暂停退出 0，失败或部分完成退出 1。status、trace、evidence 只查询，不推进任务；状态目录丢失不能重建历史。

[自定义计划与运行限制](docs/offline.md) · [可运行的修复计划](examples/repair.json)

## 单次只读预览（不保留状态）

```powershell
uv run --locked concuragent read examples/mini/calc.py --start 3 --end 4
uv run --locked concuragent read calc.py --root examples/mini --json
```

第一条应显示 `if value < 0:` 和 `return 0`，附原始文件的 SHA-256。第二条的 `trace` 是本次执行经过的节点。脚本依次发起只读请求、引用工具观测，未接真实模型，不生成自然语言分析。运行状态只在内存里保留。

路径相对于 `--root`（默认当前目录）。只读 UTF-8 的 .py、.java、.md、.txt 文件，单个文件最多 256 KiB，每次最多 80 行。拒绝绝对路径、上级目录、隐藏目录和链接。成功退出码 0；任务失败退出码 1，文本错误写 stderr，JSON 模式始终在 stdout 给出结果；命令格式错误退出码 2。

后续对照见[迁移清单](docs/migration-map.md)。

## 本地检查

```powershell
uv run --locked python scripts/check_size.py
uv run --locked ruff check src tests scripts evals examples
uv run --locked black --check src tests scripts evals examples
uv run --locked mypy src scripts evals
uv run --locked pytest -m "not docker and not live" --cov --cov-fail-under=90.01
uv build
```

物理行数超过 400 行预警，超过 500 行检查失败。只有 `src/concuragent/ui/` 下的展示文件允许超过 500 行。
