"""正式入口的独立评分；只向调用方返回不含源码和提示词的汇总。"""

from pathlib import Path
from typing import Any

from concuragent.contracts.agent import AgentSpec
from concuragent.model.responses import Responses
from concuragent.reports.session import query
from concuragent.runtime.session import execute
from concuragent.runtime.start import start_agent


async def evaluate(
    root: Path,
    home: Path,
    spec: AgentSpec,
    expected: str,
    *,
    tokens: int,
    turns: int,
    provider: Responses | None = None,
) -> dict[str, Any]:
    """与产品共用配置、持久化与预算准入。参考答案只用于评分。"""
    key = await start_agent(home, root, spec, tokens=tokens, turns=turns)
    await execute(home, key, provider=provider)
    data = await query(home, key, "trace")
    return {
        "run_id": key,
        "passed": data["status"] == "completed" and expected in data["answer"],
        "budget": data["budget"],
        "metrics": data["metrics"],
        "error": data["error"],
    }
