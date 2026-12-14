# 迁移边界与离线基线

首版在新仓独立实现，只迁移行为约定。运行与构建均不读取旧仓、旧会话、模型凭据或用户历史。以下是后续迁移索引，不表示模块已经移植。

| 参考实现 | 新项目落点 | 保留的行为 |
|---|---|---|
| JarvisAgent: core/runner.py、core/loop.py | app/bootstrap、runtime/engine | 单一装配入口，动作按序回填 |
| JarvisAgent: core/tools/invocation.py | policy/paths、tools/read | 工具读取有范围、大小和来源 |
| JarvisAgent: core/verification/evidence.py | contracts/tools、reports/render | 结论绑定原始观测与文件版本 |
| ConcurFlow: runtime/loop.py、storage/journal.py | 后续持久化阶段 | 保存响应与动作游标，恢复不重发已提交调用 |
| ConcurFlow: storage/budget.py | 后续预算阶段 | 原子预留、结算、未知用量独立记录 |
| ConcurFlow: cct、sandbox、rapid | 后续领域实验 | 动态验收分开记录业务断言与轨迹质量 |

## P4 实际落点

下表只列本轮核对的行为来源。摘要针对当时工作树的原始字节；旧仓有本地变动，提交号不是完整输入。新实现独立运行，不携带旧仓代码树、业务代码、Maven 仓库和私有配置。

| 旧仓、路径及 HEAD | 工作树 SHA-256 | ConcurAgent 落点 |
|---|---|---|
| ConcurFlow 95ffd47 · configs/projects/group-buy-lock-contract.md | 577b1ebe773f440e77d24a6ffff71d6be00759d64d058b0bb02f3dda2cdaef02 | business/contract、assets/Drive.java、oracle：单一入口、串行先决、同单号终态 |
| ConcurFlow 95ffd47 · scripts/validate_group_buy_business.py | 579e56e978834cb60a59f199d5989de67d7492263263daf32a1fd79cb4142a20 | business/fixtures、assets/compat-v1.sql：展示列迁移，保留订单约束 |
| JarvisAgent 1c265a6 · src/jarvis/core/loop.py | a93dbb6ba093f708c790a0a903166f739fbcbf3f66540efd8a8c368d23beca12 | runtime/agent、session 与 concurrency/plugin：沿用单循环、有限复核和恢复边界 |

JavaParser 的方法、调用与字段候选、MARK 目录在 business/maven 与 assets/Catalog.java。P4 不迁入旧 JVM 采集和 RAPID 算法，详见 [验收边界](p4.md)。

## 回归基准

- 只读：给定 UTF-8 小型源码，核对展示的原文、行号和文件摘要。越出授权路径、不可读的文件、无依据的回答必须失败。
- 预算：历史规划预留 18,434、结算 4,549；审核预留 21,913。可用总额若为 25,019，审核前应差 1,443。该算例用于之后的本地账本测试，不代表新模型成本。
- 并发：后续在隔离环境用 8 个线程执行 24 次有效递增，分开记录请求成功数和真实终值。受控缺陷版、修复版和环境失败分别评分。

## 冻结样本 v1

在仓库根运行 `uv run --locked python -m evals.baseline`。输入为[仅保留聚合量与分阶段用量的样本](../evals/fixtures/concurflow-v1.json)，sources 给出 ConcurFlow 源文件相对位置和原始字节 SHA-256；修改口径请增加新版本，不能换掉 v1。来源时间和有效范围：

| 组别 | 来源与计数范围 |
|---|---|
| auto_discovery | 11/15 group-buy-live，24 次请求 151,132 Token，未执行动态试验。保留为失败，不参与指定入口成功率。 |
| preflight | entry-capacity-original-budget，四阶段最坏预留总计 92,000，余额 25,019，新增请求 0。 |
| configured_entry | 11/16 entry-real-model-workflow + 同轮 events 和 metrics。仅同用户同键，1 个 seed，16 请求、8 并发；3 次调用用量 13,152，模型 80.64 秒、总计 573.80 秒。无候选，不含复核和 JVM 算法。 |
| counter | 10/26 jvm-rapid-acceptance，仅固定探针、无模型；两个版本各 3 个合格 seed，计数等于 24 才算断言通过。 |

把预检余额套到另一轮已结算轨迹只是反事实回算；三次准入所需累计额分别为 18,434、26,462、24,011，不能当作本次实际账单或优化率。
