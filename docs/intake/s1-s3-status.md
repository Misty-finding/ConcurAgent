# S1–S3 送测入口与验收状态

S1 的文件解析、规范化摘要和计划回读已接通。S2 的两个登记样例共享同一个执行器、覆盖判断与 HB 回放路径。S3 与人工计划共用引用校验和冻结函数。真实样例运行和真实模型选例效果单独记账。

| 验证 | 已覆盖 | 待实测 |
| --- | --- | --- |
| S1 | 文档中两个完整摘要、漂移、失效回执及旧 JVM 归档回放 | 无动态验收 |
| S2 | 合成原件、两个样例共用路径、待批与过期、失败留痕、重复收取、无引擎回放 | 禁网容器内的真实构建、控制组、采集组和 RAPID HB |
| S3 | 固定 Responses 回执从源码读取到待批；拒绝未读、越界、未登记或重复原生调用 | 真实模型用量、选例成功率、误选与缺资料样本 |

在 ConcurAgent 仓库根目录可运行人工计划预览。命令会把原始示例的 `proposal` 单独提取到临时状态目录，不把其余测试向量交给入口。两个登记模块是 `jvm-demo` 和 `scorebook`。

```powershell
$intakeDir = Join-Path ([IO.Path]::GetTempPath()) ("concur-intake-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $intakeDir | Out-Null
$intakeProposal = Join-Path $intakeDir 'proposal.json'
(Get-Content -Raw -Encoding utf8 docs/intake/s1-example.json | ConvertFrom-Json).proposal |
    ConvertTo-Json -Depth 8 | Set-Content -Encoding utf8NoBOM $intakeProposal
uv run --offline --locked concuragent intake jvm-demo --target '核对共享实例字段是否覆盖读写' --proposal $intakeProposal --plan-only --tokens 30000 --turns 4 --state-dir $intakeDir --json
```

检查输出的 `approval.intake`：其中有完整计划摘要、模块摘要、提案和工具链引用。上述预览不会创建作业；它的占位工具链不能转为执行凭证。模型模式省略 `--proposal`，明确提供模型配置和预算。动态模式另外需要确认两个样例的运行与清理责任，准备受信 Java 17 本地镜像、插桩 JAR、RAPID HB 引擎，并通过当前 Run 的审批。源码和登记字节需要与受信清单一致。

本轮在 Windows 上完成全仓离线回归：396 项通过、12 项按 Docker、JVM 或真实模型标记排除，含分支覆盖率 90.40%，达到 90.01% 门槛。Ruff、Black、mypy strict、文件大小检查和离线 wheel 构建均通过。

离线回归可运行：

```powershell
uv run --offline --locked pytest -q -m 'not docker and not live and not jvm' --cov --cov-fail-under=90.01
```
