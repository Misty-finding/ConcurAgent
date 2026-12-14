"""离线计划只描述意图，不能携带用户授权、脚本命令或运行时状态。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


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


ToolAction = Annotated[Read | Edit | Test | Recall, Field(discriminator="tool")]


class Experiment(Action):
    tool: Literal["experiment"] = "experiment"
    hypothesis: str = Field(min_length=1, max_length=600)


AgentAction = Annotated[Read | Edit | Test | Recall | Experiment, Field(discriminator="tool")]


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
