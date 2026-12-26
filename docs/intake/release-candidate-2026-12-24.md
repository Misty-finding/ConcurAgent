# 发布候选验收记录｜2026-12-24

候选代码：`feat/p5-diagnosis @ 1e477c49e767a6fa89b638ca36ff4f27385e5c74`。验收开始前工作树为干净状态，当前仍未产生产品代码改动；本记录和脱敏界面证据是本轮新增文件。远端跟踪为 `origin/feat/p5-diagnosis`，`git ls-remote` 返回同一 SHA。

## 离线发布门禁

在上述候选代码、Windows、Python 3.12.15 上执行：

```powershell
uv run --offline --locked pytest -q -m "not docker and not live and not jvm" --cov --cov-fail-under=90.01
```

退出码为 `0`；实际结果为 `484 passed, 12 deselected in 247.81s (0:04:07)`；总分支覆盖率为 `90.47%`，达到 `90.01%` 门槛。没有预填通过数，也没有跳过失败用例。

同一工作树上的工程检查如下，均退出码 `0`：

- `uv run --offline --locked ruff check src tests scripts evals examples`：`All checks passed!`
- `uv run --offline --locked mypy src scripts evals`：`Success: no issues found in 163 source files`
- `uv run --offline --locked black --check src tests scripts evals examples`：246 个文件保持不变
- `uv run --offline --locked python scripts/check_size.py`：通过；已有预警 `src/concuragent/domains/booking/evidence.py` 427 行、`tests/unit/test_booking_evidence.py` 480 行，均未超过 500 行门槛
- `git diff --check`：通过

上一轮 `test_project_open.py` 时序失败已在本候选提交中通过定向复验；本轮定向 UI 复验为 `8 passed in 15.85s`。完整门禁随后在同一 SHA 上通过，证明不是重复跑到绿或归因于其他提交。

## CI 与真实工具链边界

远端分支头与候选 SHA 一致。仓库定义的双平台工作流为 `.github/workflows/checks.yml`，矩阵包含 `ubuntu-latest` 和 `windows-latest`。初次 API 读取受匿名速率限制；本轮已通过 GitHub Actions 页面补读并在下方记录 Run #70，远端双平台结果以该页面为准。

真实 Textual Pilot + 本地 Core 的脱敏记录见 [`release-candidate-ui-2026-12-24.json`](release-candidate-ui-2026-12-24.json)。本记录只使用 demo/offline Core、临时目录和仓库已有归档；没有启动预约环境、预约脚本、真实业务驱动或付费模型。

- 从 mini 粘贴预约项目路径后取消：停在确认弹窗；未调用 `run.start`；`runs/jobs/model_calls` 均为 0。
- 确认只读检查：显示 Maven、Java 8、Spring Boot 2.7.12、6 个 Maven 子模块、测试/历史资料和“本次未执行动态测试”。
- 预约旧报告回看：显示“历史记录 · 当前版本未验证”，并保留历史结果不计入当前版本完成数。
- 登记样例预览：数据库中 `jobs=0`，没有启动 Worker；预览计划会保留本地预览 Run/模型回执，这是计划展示状态，不是执行证据。
- 从临时复制的既有状态目录回看 `s5-script / scorebook-repeat`：首轮 `not_covered/inconclusive`，第二轮有独立前置原件并为 `covered/confirmed`，两轮清理均已核实，原件可分页读取。

## 仍待补的验收条件

- 远端 Windows / Ubuntu CI 已由 Run #70 补齐；仅保留 Node.js 20 / `setup-java@v4` 弃用警告。
- 真实测试同事按 U5 操作卡完成一次同事实测；首次耗时、人工分钟、协助次数、误读情况目前留空。
- 预约环境、真实预约脚本、真实业务驱动和真实模型均未执行；本轮不以离线或归档记录替代这些动态验收。

U5 操作卡见 [`u5-operation-card.md`](u5-operation-card.md)。

## 本轮补证（2026-12-24）

### 远端 CI

已从 GitHub Actions 页面补读候选 SHA 的实际运行结果：[`Run #70`](https://github.com/Misty-finding/ConcurAgent/actions/runs/51376798612) 对应 `1e477c49e767a6fa89b638ca36ff4f27385e5c74`，总状态 `Success`，总耗时 4 分 33 秒。矩阵中的 `offline (ubuntu-latest)` 和 `offline (windows-latest)` 均完成成功。页面有 Node.js 20 与 `setup-java@v4` 弃用警告；没有失败作业。

### U5 同事实测

当前候选代码用真实 Textual Pilot + 本地 Core 操作只读业务仓 `D:\develop\group-buy-suite\group-buy-market`，并回看登记样例 `scorebook` 的真实归档批次。脱敏与计时记录见 [`u5-same-fact-2026-12-24.json`](u5-same-fact-2026-12-24.json)。实际结果：

- 粘贴路径后先取消，再确认打开；取消不调用 `run.start`，取消后数据库 `runs/jobs/model_calls` 均为 0。
- 确认页显示 Maven、Java 8、Spring Boot 2.7.12、6 个 Maven 子模块和“本次未执行动态测试”。自动化操作从输入到确认弹窗约 0.253 秒，从开始到项目可判断约 0.629 秒。
- 登记样例 `scorebook` 预览不启动 Worker，数据库 `jobs=0`；预览计划自身保留本地计划 Run/模型回执，这是计划状态，不是执行作业。
- `s5-script / scorebook-repeat` 回看显示首轮 `e1 · not_covered · inconclusive`，第二轮以首轮原件为依据独立走 `e2 · covered · confirmed`，两轮清理均已核实，原件可分页读取。

本次由自动化 Pilot 操作，人工分钟、人工协助次数和人工误读情况仍为空；不把自动化墙钟或 Worker 时间代替测试同事人工计时。

### U3 真实登记样例

[`u3-real-acceptance-2026-12-24.json`](u3-real-acceptance-2026-12-24.json) 对当前 SHA 做了真实归档的只读回读。归档原始验收来自 `b530bea`，使用 ThreadCase/ScoreBook、真实 Responses 模型选例、真实 Java 17 Docker/CCT/RAPID 工具链；当前 SHA 下执行 `intake-batch report s5-agent --json` 退出码为 0，4/4 项仍为有效完成，ThreadCase 选 `t01`、ScoreBook 选 `e2`，归档记录为 8 次请求、9,826 Token。回读前后状态库均为 20 runs、20 jobs、40 model_calls，确认没有重放副作用。

这一步补齐的是当前候选对真实登记样例原件的回读和归档一致性证据，没有发起新模型请求或新容器作业。当前机器 Docker Linux 引擎未启动，且没有配置 Responses 模型，因此不把归档回读写成新的实时 U3 运行。


