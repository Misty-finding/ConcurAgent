"""离线计划只描述意图，不能携带用户授权、脚本命令或运行时状态。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from concuragent.contracts.intake import Proposal
from concuragent.contracts.run import RunError


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Read(Action):
    tool: Literal["read"] = "read"
    path: str = Field(min_length=1, max_length=512)
    start: int = 1
    end: int | None = None


class Edit(Action):
    tool: Literal["edit"] = "edit"
    path: str = Field(min_length=1, max_length=512)
    old: str = Field(min_length=1, max_length=16384)
    new: str = Field(max_length=16384)


class Test(Action):
    tool: Literal["test"] = "test"
    expected: Literal["pass", "fail"] = "pass"


class Recall(Action):
    tool: Literal["recall"] = "recall"
    turn: int = Field(ge=1)
    start: int = Field(default=1, ge=1)
    lines: int = Field(default=20, ge=1, le=80)


class Study(Action):
    tool: Literal["study"] = "study"
    view: Literal["sites", "symbol", "synchronization", "mapper", "hypothesis", "memory"]
    term: str = Field(default="", max_length=128)
    start: int = Field(default=1, ge=1, le=10000)


ToolAction = Annotated[Read | Edit | Test | Recall | Study, Field(discriminator="tool")]


class Experiment(Action):
    tool: Literal["experiment"] = "experiment"
    hypothesis: str = Field(min_length=1, max_length=600)
    proposal: Proposal | None = Field(default=None, exclude_if=lambda v: v is None)


AgentAction = Annotated[
    Read | Edit | Test | Recall | Study | Experiment, Field(discriminator="tool")
]


def registry(
    goal: str, review: bool, experimental: bool, study: bool = False
) -> dict[str, type[Action]]:
    tools: dict[str, type[Action]] = {"read": Read}
    if goal == "diagnose" and study:
        tools["study"] = Study
    if review:
        return tools
    tools["recall"] = Recall
    if goal == "repair":
        tools["edit"] = Edit
        if not experimental:
            tools["test"] = Test
    if experimental and goal in {"repair", "diagnose"}:
        tools["experiment"] = Experiment
    return tools


def check_tool(action: AgentAction, goal: str, review: bool, experimental: bool) -> None:
    if registry(goal, review, experimental, True).get(action.tool) is type(action):
        return
    if review:
        raise RunError("review_read_only")
    if goal == "inspect":
        raise RunError("inspect_read_only")
    if goal == "diagnose":
        raise RunError("diagnosis_read_only")
    raise RunError("experiment_disabled" if isinstance(action, Experiment) else "tool_disabled")


class Plan(Action):
    version: Literal[1] = 1
    goal: Literal["inspect", "repair"]
    steps: tuple[ToolAction, ...] = Field(min_length=1, max_length=32)


class Receipt(Action):
    """保留小型回执。完整日志、差异、原文另存为不可变工件。"""

    turn: int
    tool: str
    before: str
    after: str
    ref: str
    preview: str
    path: str | None = None
    start: int | None = None
    end: int | None = None
    exit_code: int | None = None
    tests_run: int | None = None
    suite: str | None = None
    passed: bool | None = None
    job_id: str | None = None
    result_ref: str | None = None
    hypothesis: str = ""
