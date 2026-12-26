# Workflow 契约 v1

所有模型使用 Pydantic v2：`strict=True`、`extra=forbid`、`frozen=True`，并带 `schema_version=1`。`ArtifactRef` 用 SHA-256、路径和逻辑引用定位证据；合法输入和源码锚点也通过该契约引用。事件信封沿用迁移 012 的列和类型：`refs` 是 JSON 文本，Run 级事件的 `task_id` 为空字符串；`schema_version` 只在契约层携带。

GroupBuy Suite 中，`group-buy-market` 和 `s-pay-mall-ddd` 显式登记为 `maven_service`，`group-buy-web` 登记为 `frontend_web`；契约也支持 `other`。报告同时记录试验、候选、独立复核、清理状态、预算使用量及 Java 8 运行时证据。复核给出支持或排除结论时须附重读的 `source_refs`。

Schema 由 `scripts/export_workflow_schemas.py` 生成；提交前运行 `--check` 检测漂移。
