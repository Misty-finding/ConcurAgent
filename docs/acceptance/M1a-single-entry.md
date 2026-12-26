# M1a 单入口验收记录

M1a runner 接收已有的 `runs` 行，通过 `M1aRunner(WorkflowStore(db)).run(...)`
运行 `group-buy-market` 的锁单入口。传入 suite 根目录或其 `group-buy-market`
子目录、已锁定的本地 Docker 镜像 ID（`sha256:…`）及实测 class major / JVM 参数。
runner 只在独立工作副本构建和插桩。实验室容器需事先由操作者启动；
默认 bootstrap 复用 `scripts/lab.py` 的 `bootstrap()` 后执行强健康检查
`check()`，不会执行 Compose `up`、拉镜像或重启容器。

- **顺序及证据**：能力/JDK 预检 → 实验室、工作副本 → 串行基线 → 插桩、并行试验
  → 清理 → 报告。两轮使用独立 fixture 租约，核对两轮 digest 相同且等于环境计划的
  digest。任务、尝试、操作回执及事件保存在同一 SQLite 库；事件支持按
  `after_seq` 续读。清单通过 SHA-256 索引快照、适配器清单、有效配置、构建/JAR、
  试验判定和 MARK 质量。文本可用 `storage.artifacts.get` 校验回查，JAR 可按
  SHA 文件名回查原始字节。命名入口为 `report.json` 和
  `artifact_manifest.json`（同内容也发布到 `manifest.json`）。
- **零模型请求**：`single-entry-m1a` 的 preflight、environment、build、run、
  rapid、cleanup、report 每次准入都写 `stage_admittance`，用量与阶段上限均为
  **0 请求 / 0 token**。报告汇总用量也是 0；12 请求 / 40,000 token 是该 profile
  的全局上限。现有适配器提供业务 MARK，但没有 RAPID 所需的 trace，报告会记
  `rapid_trace_unavailable`。
- **本机动态边界**：实际 Docker Linux daemon 未启动，预检为
  `blocked / docker_daemon_unavailable`；无 bootstrap、构建、试验，也未采集
  快照。注入测试验证了离线闭环与各失败路径，真实双轮端到端仍需可用的 Linux
  daemon、已准备的镜像及实验室。
- **JDK / 恢复边界**：M1a 使用 JDK 17 编译和运行，目标为 bytecode 8（class
  major 52），`java8_runtime_evidence=false`；Java 8 运行时验收归 M4。
  M1a 不支持进程崩溃自动恢复（M1b 实现）。启动、fixture 重置由旧驱动执行，
  驱动异常时尚未确认的副作用记为 `unknown`；清理失败写
  `cleanup_pending` 并保留主错误。PR-5 将为这些回执接入启动对账、owner epoch、
  stale approval、取消/续跑和清理恢复。
