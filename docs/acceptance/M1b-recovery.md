# M1b 韧性与恢复闭环验收

PR-5 在 012 工作流回执之上增加 013 recovery 表、租约 epoch、审批票据和取消请求。
恢复器只对数据库已有回执做决策；它不会把 `running` 或 `unknown` 当作可以重跑的证明。

## 副作用边界注入矩阵

| 边界 | 崩溃注入 | 启动对账 | 允许的再次动作 |
| --- | --- | --- | --- |
| `environment_bootstrap` | 回执已写 `running`，进程在副作用后退出 | 只读检查；无确定性证明则 `unknown` | 0 次自动重跑 |
| `build` | 构建完成后回执仍为 `running` | 只读检查可证明完成则推进 `done` | 最多 1 次恢复确认 |
| `app_launch` | 容器启动后进程退出 | 不重启容器，标记 `unknown` | 0 次自动重跑 |
| `fixture_reset` | fixture 已改写但回执未完成 | 不再次 reset，标记 `unknown` | 0 次自动重跑 |
| `worker_trial` | worker 已提交副作用后退出 | 不再次执行 worker，标记 `unknown` | 0 次自动重跑 |
| `cleanup` | 清理调用期间断电 | 先持久化 `cleanup_claimed`，最多派发一次 | `done`、`failed` 或 `cleanup_pending` |

`operation_replay_guard` 对 `pending` 返回 `execute`，对 `done` 返回 `skip`，对
`running`/`unknown` 返回 `needs_reconcile`。`done` 同态更新保留原 `finished_at`；
终态不能回退到 `pending` 或 `running`。

## 防护结论

- 每次租约抢占都会递增 `owner_epoch`。旧 owner 的任意回执、事件、任务或取消写入都先
  校验 epoch；过期或被抢占后统一抛出 `RunError("stale_owner_epoch")`。
- approval ticket 同时绑定 `plan_ref`、`action_hash` 和 `expires_at`。漂移和过期会标记
  为 `stale`；重复消费保留 `consumed` 证据；三类请求都抛
  `RunError("stale_approval")`。
- `request_key` 在 `cancel_requests` 上唯一。重复取消返回同一记录；cleanup 回执进入
  `done` 或 `cleanup_pending`，已声明的 cleanup 不会被第二次派发。

验收测试位于 `tests/unit/test_m1b_recovery.py`，覆盖六个副作用边界、epoch 抢占、
四类 stale approval、取消幂等和 operation 终态回退。
