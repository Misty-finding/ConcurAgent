# S1–S3 送测入口与验收状态

S1 的文件解析、规范化摘要和计划回读已接通。S2 的两个登记样例共享同一个执行器、覆盖判断与 HB 回放路径。S3 与人工计划共用引用校验和冻结函数。真实样例与模型选例已在限定样例上验收，见 [2026-12-20 实测记录](live-acceptance-2026-12-20.md)。

| 验证 | 已覆盖 | 待实测 |
| --- | --- | --- |
| S1 | 文档中两个完整摘要、漂移、失效回执及旧 JVM 归档回放 | 无动态验收 |
| S2 | 两个样例共享执行路径；6 对真实构建、控制与采集和 RAPID HB；离线回放与失败留痕 | 真实工具故障注入仍由离线测试替代 |
| S3 | 固定响应覆盖拒绝路径；真实模型在两个样例各选例两次，4 项均覆盖并确认 | 其他模块的选例质量及真实缺材料样本 |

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

## 发布候选 U3 补证（2026-12-24）

当前候选 `1e477c49e767a6fa89b638ca36ff4f27385e5c74` 已用现有真实验收归档做只读回读：`s5-agent` 报告命令退出码 `0`，4 个登记项均为有效完成，ThreadCase 的首接/重复选 `t01`，ScoreBook 的首接/重复选 `e2`。归档真实模型用量为 8 次请求、9,826 Token；回读前后 `runs/jobs/model_calls` 均为 20/20/40，没有新增作业。原始真实工具链和模型请求仍以 [`live-acceptance-2026-12-20.md`](live-acceptance-2026-12-20.md) 的 `b530bea` 验收为准，当前记录不把回放冒充新实时执行。详见 [`U3 当前候选回读证据`](u3-real-acceptance-2026-12-24.json)。
