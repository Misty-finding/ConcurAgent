# ConcurAgent

面向代码分析与并发验证的本地 Agent。当前从离线只读任务开始。

## 开发环境

使用 uv 管理 Python 3.12.15 和项目独立的虚拟环境。克隆后在仓库根目录运行：

```powershell
uv sync --locked
uv run --locked concuragent doctor
```

基础环境不需要模型密钥、JDK 或 Docker。新增依赖用 `uv add`，开发依赖用 `uv add --dev`，同步提交 `pyproject.toml` 和 `uv.lock`。
