# ConcurAgent

面向代码分析与并发验证的本地 Agent。当前从离线只读任务开始。

## 开发环境

使用 uv 管理 Python 3.12.15 和项目独立的虚拟环境。克隆后在仓库根目录运行：

```powershell
uv sync --locked
uv run --locked concuragent doctor
```

基础环境不需要模型密钥、JDK 或 Docker。新增依赖用 `uv add`，开发依赖用 `uv add --dev`，同步提交 `pyproject.toml` 和 `uv.lock`。

## 试跑一次离线任务

```powershell
uv run --locked concuragent read examples/mini/calc.py --start 3 --end 4
uv run --locked concuragent read calc.py --root examples/mini --json
```

第一条应显示 `if value < 0:` 和 `return 0`，附原始文件的 SHA-256。第二条的 `trace` 是本次执行经过的节点。脚本依次发起只读请求、引用工具观测，未接真实模型，不生成自然语言分析。运行状态只在内存里保留。

路径相对于 `--root`（默认当前目录）。只读 UTF-8 的 .py、.java、.md、.txt 文件，单个文件最多 256 KiB，每次最多 80 行。拒绝绝对路径、上级目录、隐藏目录和链接。成功退出码 0；任务失败退出码 1，文本错误写 stderr，JSON 模式始终在 stdout 给出结果；命令格式错误退出码 2。

后续对照见[迁移清单](docs/migration-map.md)。

## 本地检查

```powershell
uv run --locked python scripts/check_size.py
uv run --locked ruff check src tests scripts examples
uv run --locked black --check src tests scripts examples
uv run --locked mypy src scripts
uv run --locked pytest -m "not docker and not jvm and not live"
uv build
```

物理行数超过 400 行预警，超过 500 行检查失败。只有 `src/concuragent/ui/` 下的展示文件允许超过 500 行。
