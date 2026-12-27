# M1a 单入口验收记录

本地命令 `workflow-run` 运行 `group-buy-market` 的锁单入口。先停止 Core，并等待进程退出；
使用相同的 `--state-dir` 执行下列命令；命令退出后再启动 Core，并重新打开浏览器，
用输出的 `run_id` 查看结果。不要同时运行 Core 和此命令，也不要并行运行此命令。
CLI 与 Core 争用同一个 `<state-dir>/service/writer.lock`；锁已占用时返回 `run_busy`，
不创建运行记录。

```powershell
concuragent workflow-run --root $sourceRoot --image-id $lockedImageId --class-major 52 --state-dir $stateDir --json
```

`--root` 必须是 suite 根目录或其 `group-buy-market` 子目录；`--image-id` 必须是完整的本地
Docker 镜像 ID（`sha256:` 后接 64 位小写十六进制），并需显式传入实测 `--class-major`。
可用 `--jvm-flag=-XX:...` 重复传入实测 JVM 参数。状态目录必须在源码目录之外。
命令以 0 token、0 轮预算创建新的 Journal run，再调用现有 M1a runner；构建和插桩只在独立
工作副本执行。实验室容器需事先由操作者启动；
默认 bootstrap 复用 `scripts/lab.py` 的 `bootstrap()` 后执行强健康检查
`check()`，不会执行 Compose `up`、拉镜像或重启容器。

- **退出与查询**：CLI 在 `done` 时退出码为 0，`blocked`、`failed` 或
  `cleanup_pending` 时为 1。对应的 `runs.status` 分别为 `completed`、`failed`、
  `failed` 和 `partial`，游标均为 `END`。具体原因见 CLI 输出和工作流事件；
  已发布的报告及清单可凭 `report_ref` 和 `manifest_ref` 查询。命令结束后，默认 BFF
  从 `<state-dir>/artifacts` 按运行事件中的 SHA 读取报告和工件。旧的 `resume` 命令
  拒绝恢复此类运行。
- **顺序及证据**：能力/JDK 预检 → 实验室、工作副本 → 串行基线 → 插桩、并行试验
  → 清理 → 报告。两轮使用独立 fixture 租约，核对两轮 digest 相同且等于环境计划的
  digest。任务、尝试、操作回执及事件保存在同一 SQLite 库；事件支持按
  `after_seq` 续读。清单通过 SHA-256 索引快照、适配器清单、有效配置、构建/JAR、
  试验判定和 MARK 质量。文本可用 `storage.artifacts.get` 校验回查，JAR 可按
  SHA 文件名回查原始字节。共享目录的 `report.json` 和 `artifact_manifest.json`
  （同内容也发布到 `manifest.json`）会在发布新报告时更新；旧运行仍可按 SHA 读取。
- **零模型请求**：`single-entry-m1a` 的 preflight、environment、build、run、
  rapid、cleanup、report 每次准入都写 `stage_admittance`，用量与阶段上限均为
  **0 请求 / 0 token**。报告汇总用量也是 0；12 请求 / 40,000 token 是该 profile
  的全局上限。现有适配器提供业务 MARK，但没有 RAPID 所需的 trace，报告会记
  `rapid_trace_unavailable`。
- **本次 CLI 验证边界**：隔离目录与注入依赖验证了阻塞预检、bootstrap 失败与清理回执、
  报告写入异常后的终态、跨进程锁冲突，以及命令退出后 BFF 按运行查回报告与清单。
  注入依赖的测试不访问真实 Docker，也不调用模型。
- **本机动态记录（2026-12-26）**：历史 daemon 未就绪的阻塞报告曾通过 Edge 读回；本次
  Docker 引擎可用，MySQL 主从、Redis 16384 槽位、RabbitMQ 三节点强检查通过。Windows 下
  深层状态目录在复制 Java 源码时触发 `FileNotFoundError`；独立短路径复跑
  `2e787df05be6433391a761642f5deee0` 执行了两轮，fixture digest 一致，串行通过，
  并行 16 个 HTTP 200 响应中有 3 个业务码 `0001`，其余为 `0000`，断言未通过，结果为
  `inconclusive`，Run 以 `trial_assertion_failed` 结束。业务 MARK 命中，但没有 RAPID trace。
  cleanup 为 `done`，清单内 18 个工件均按 SHA 校验；原工程受测 Maven 源码指纹前后相同。
  报告 SHA：`ac9f2cc5f41e293cd04b156029dd0386cdcbca798188fa190e91e7d77f84f2da`；
  清单 SHA：`a980c452e83fe36115156be2bc3b1768c47a52f7c2bd57cf717a75e66665aa48`。
  两轮执行和产物链已取得真实证据，但不得把并行业务断言或 M1a 验收标为通过。
- **JDK / 恢复边界**：M1a 使用 JDK 17 编译和运行，目标为 bytecode 8（class
  major 52），`java8_runtime_evidence=false`；Java 8 运行时验收归 M4。
  用相同的 `--root` 和 `--state-dir` 启动 Core 时，启动对账会为已退出的本机 worker
  建立新 epoch，并将未确认的尝试和回执标为 `unknown`。对账不会自动重跑或清理外部
  环境，也不改写旧 `runs` 状态列；应以恢复事件和操作回执为准。
