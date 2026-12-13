"""离线只读任务的状态与结果，不包含运行时句柄。"""

from dataclasses import dataclass, field
from typing import Literal

from concuragent.contracts.tools import ReadRequest, ToolResult


class RunError(Exception):
    """本次委托无法继续。"""


@dataclass(slots=True)
class RunState:
    request: ReadRequest
    evidence: ToolResult | None = None
    trace: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class RunResult:
    status: Literal["completed", "failed"]
    evidence: ToolResult | None
    trace: tuple[str, ...]
    error: str | None = None
