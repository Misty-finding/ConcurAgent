# P5.0 · 并发诊断与证据复核

> 本页记录现有命令及 P5.0 时期的验证结果。等量矩阵和受限 JVM 样例见[后续实测](p5-acceptance.md)，新的[模块送测流程](module-intake.md)是开发计划。

`counter` 和 `business` 默认使用 `diagnose`。可按需读取源码，实验须逐次审批。受管副本不接受模型编辑，不生成补丁或自动复测。只需静态调查时指定 `--goal inspect`。旧参数 `--allow-edit` 和 `--allow-test` 不会授权并发任务。历史 P3/P4 记录仍按原始契约回查。

建议先用仓库自带计数器或离线证据复算。实际业务试验只针对获批的测试实例和固定夹具，经正常业务入口执行。见[诊断用途与实验范围](diagnostic-scope.md)。

## 离线决策与真实执行

在仓库根用 PowerShell 运行。以下用仓库计数器样例和本地 JDK 17。模型响应来自 MockTransport，批准后会真实编译并启动 JVM。

```powershell
uv sync --locked
$run = uv run --locked concuragent counter --root examples/counter --demo --backend local --json | ConvertFrom-Json
$run.approval
```

锁单实验使用 [P4 环境与只读输入范围](p4.md) 和[专用实验室](lab.md)。如需运行锁单，可用下面的命令创建任务。先确认服务健康、镜像和业务输入可信。

```powershell
uv run --locked python scripts/lab.py check
if ($LASTEXITCODE -ne 0) { throw '实验室未就绪' }
$run = uv run --locked concuragent business --root $env:CONCURAGENT_BUSINESS_ROOT --demo --case original --json | ConvertFrom-Json
$run.approval
```

仅在核对运行、目标与动作后批准。用 `deny` 可拒绝。若创建时指定了 `--state-dir`，给后续所有命令传相同目录。

```powershell
$id = $run.run_id
if ($run.approval.action.tool -ne 'experiment') { throw '没有待批准的实验' }
uv run --locked concuragent approve $id $run.approval.action_hash
uv run --locked concuragent report $id
$r = uv run --locked concuragent report $id --json | ConvertFrom-Json
$r.findings | Select-Object claim, verdict, gaps
if ($r.diagnosis_ref) { uv run --locked concuragent evidence $id $r.diagnosis_ref }
if ($r.evidence_index.result_ref) { uv run --locked concuragent evidence $id $r.evidence_index.result_ref }
```

终端命令为 `/counter`、`/business`、`/approve`、`/deny` 和 `/what`。Core 的 `run.start` 在指定计数器或业务场景时默认诊断。`report.get` 与 CLI 复用同一离线复算器。执行期间用 `status` 和 `trace` 查询。中断后用 `resume` 按原票据对账。取消时优先收取已经返回的实验终态与清理证据。未知尝试不重放。

## 如何读报告

- `status` 表示任务进度。主命题结论见 `recomputed`，各命题单独看 `findings` 和 `reviews`。完成任务可以只给出缺口。
- `evidence_index` 关联项目、运行、原始输入、实验快照、源码窗口、契约、作业及尝试。引用只在所属运行内读取。复算核对调用、审批、回执、工件摘要和原始试验。请保留运行库与对象目录，只有 Markdown 无法复算。
- 锁单原版与人工注入对照分开解释。P5.0 当时的真实执行采用串行 2 次、并发 16 次、8 路两波、客户端 seed 17。两组构建不同。单次违反最多是 `candidate`，通过只表示 `not_reproduced`。缺少有效观测时为 `inconclusive`。
- 计数器丢失更新、锁单不变量、JVM 数据竞争、原子性分别裁决。MARK 只证明路径命中。源码窗口是调查位置，不能单独定位根因。
- P5.0 仅验证了离线构造的等量对照规则。此后已实跑原版锁单等量矩阵和独立线程样例；它们的证据和适用范围分别见[运行记录](p5-acceptance.md)。


## 2026-12-16 本机验收

在 `feat/p5-diagnosis` 工作树执行。业务与计数器入口代码归档于 `379cb33`，运行时与复算代码归档于 `d6cf6e8`，独立对照样例规则见 `59f09f9`。实测期间补充了恢复校验、展示和反例测试，最终代码从原始运行库重新复算。Python 3.12.15，uv 0.13.0，JDK 17，Docker 29.8.2。业务输入指纹 `0ac4cffe3eecff0a8b42795cd6b19b6a44eda8eb2948f0562d0a60bf020be1bd` 在实验前后一致。

| 场景 | 实际观测 | 复算结果 | 运行或尝试 |
|---|---|---|---|
| 原版锁单 | 串行与并发主库均为 (1,1,1) | not_reproduced | `3963a9fd7d8c440d86ddd5687e55c537` |
| 人工注入副本 | 串行 (1,1,1)，并发 (1,1,3) | candidate | `aecabc932c444f73971264c4d3b06197` |
| 脏初态 | 初态 (0,1,1)，HTTP 0 次 | invalid，dirty_initial_state | 直接执行试验 `016a05f62bc18ef46a491864a7e0c615` |
| 运行中取消 | E05 之后中止，未进入 E10，已签收 E14 | cancelled，inconclusive | `0b3179cfc967401b849a221a7cccb0e5` |

两次有效锁单实验各有 18 个 HTTP 200 / 0000 回执。两组并发实验各命中入口 16 次、锁前 8 次，入口线程数为 8。四个有效阶段均观察到 Redis 0 / leader，GTID 追平。原版和注入分别只有一个获批实验，各 6 次离线决策。取消用例为 5 次。外部模型请求共 0 次。原版及注入的 JVM 数据竞争和区域原子性均为 `inconclusive`。

| 运行 | 原始 result_ref |
|---|---|
| 原版 | `d1733a0c534607f15e5288bed7f972210ae08e77aab528deedf1b9d77a781a30` |
| 人工注入 | `4227b3d03ae8566db1d01e5211252048276b48cbab6996e2c0fb4631168fab45` |
| 取消 | `b82ace85ecf4ec16dc2d93cf8ddf071553152a90e357edb7a2662b3a0440bc6f` |

6 个新业务作用域均复查了容器、租约文件、主库和用户、Redis 前缀及 ACL、MQ 用户和 vhost。未接管其他租约。以上仅列脱敏摘要，原运行库留在本机。

### 测试范围

- 离线门禁 `uv run --locked pytest -m "not docker and not live" --cov --cov-fail-under=90.01` 通过 265 项，含分支覆盖率 92.47%。其中计数器使用本机 JVM，锁单集成用例替换外部执行。额外用旧运行库核对 P3 计数器和 P4 原版、注入、脏初态共 8 份 JSON / Markdown，字节摘要无变化。
- 真实 Docker 范围为 `uv run --locked pytest tests/e2e/test_business.py tests/integration/test_counter.py -m "docker and not live"`，5 项通过。没有运行涉及第二个项目的租约故障注入。
- 等量对照确认仅使用测试构造的原件，覆盖同一请求键、独立尝试、服务端重叠、串行合法、无扰动复现及篡改拒绝。未进行真实等量试验或 JVM 事件与算法验收。
