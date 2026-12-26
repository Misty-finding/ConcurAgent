# 012：Workflow 存储与旧 Run 只读兼容

这次迁移只创建新表和索引。仓库中的 `runs` 写入（`storage/journal.py`、`runtime/start.py`）和 `events` 写入（`storage/journal.py`）都显式列名，未发现已有的位置参数写法。仍采用独立表保存版本和新事件：`Journal.load()` 使用 `SELECT *`，这样连旧 Run 的列集合都不变，旧 `events` 的 `timeline` 触发器也继续按原方式工作。

| 表 | 用途 |
| --- | --- |
| `workflow_schema_meta` | 按 Run 保存显式版本；已有 Run 没有记录时读作版本 `1`，不回填。版本与迁移文件编号无关。 |
| `run_tasks` | 以 `(run_id, task_id)` 为主键，保存任务、阶段、状态与 checkpoint。任务从 `pending` 开始，可运行或取消；运行后可完成、失败或取消；失败后可重新运行。 |
| `task_attempts` | 通过复合外键关联任务，同一任务的尝试编号唯一。开始时记录 `running`，结束后保留结果、错误和完成时间。 |
| `operation_receipts` | 以 `op_id` 查询，以 `(run_id, task_id, kind, input_hash)` 幂等；重放返回原回执及其当前状态。 |
| `workflow_events` | 独立保存 `run_id, seq, ts, stage, task_id, type, status, refs, elapsed_ms`；`refs` 由 SQLite `json_valid` 校验为合法 JSON 文本。 |

回执和事件用空字符串表示 Run 级记录，以便 Run 级回执也受唯一约束。事件通过 `WorkflowStore` 在写事务内按 Run 分配序号，从 1 开始；`after_seq` 不包含游标对应的事件。该表是追加日志，不提供删除或合并旧事件的接口。

`001..011` 不变，仍由现有迁移器核对 SHA。旧 `Rxx/Txx/Vxx` 数据原地保留，通过 Journal、trace 和报告路径读取；012 不接入执行器或恢复逻辑。迁移失败由 SQLite 事务整体回滚；成功后迁移历史只向前，旧二进制会拒绝含 012 的历史，若需要退回旧程序，应使用升级前备份。
