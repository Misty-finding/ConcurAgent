"""离线模式的应用装配。"""

from pathlib import Path

from concuragent.contracts.run import RunResult
from concuragent.contracts.tools import ReadRequest
from concuragent.model.gateway import ModelGateway
from concuragent.model.scripted import ScriptedProvider
from concuragent.runtime.engine import run_read


async def read(root: Path, path: str, start: int, end: int | None) -> RunResult:
    """为每次 CLI 请求创建独立的只读脚本和回合计数。"""
    request = ReadRequest(path=path, start=start, end=end)
    return await run_read(root, request, ModelGateway(ScriptedProvider()))
