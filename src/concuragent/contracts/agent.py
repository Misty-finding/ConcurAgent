"""持久化模型任务的公开配置；密钥从不写入配置和数据库。"""

from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator

from concuragent.contracts.plan import Action


class AgentSpec(Action):
    prompt: str = Field(min_length=1, max_length=8000)
    goal: Literal["inspect", "repair", "diagnose"] = "inspect"
    model: str = Field(min_length=1, max_length=120)
    endpoint: str = "https://api.openai.com/v1"
    max_output: int = Field(default=1024, ge=64, le=8192)
    window: int = Field(default=32000, ge=2048, le=256000)
    seconds: int = Field(default=600, ge=1, le=3600)
    review: bool = False
    counter: Literal["local", "docker"] | None = None
    business: Literal["original", "injected", "dirty"] | None = None
    matrix: Literal["lock", "settlement"] | None = Field(
        default=None, exclude_if=lambda x: x is None
    )
    session: str = Field(default="", max_length=64, pattern="^[a-zA-Z0-9_-]*$")

    @property
    def experimental(self) -> bool:
        return bool(self.counter or self.business)

    @model_validator(mode="before")
    @classmethod
    def default_goal(cls, data: object) -> object:
        if (
            isinstance(data, dict)
            and "goal" not in data
            and (data.get("counter") or data.get("business"))
        ):
            return {**data, "goal": "diagnose"}
        return data

    @model_validator(mode="after")
    def check_domain(self) -> "AgentSpec":
        if self.matrix and (
            not self.business
            or self.goal != "diagnose"
            or (self.matrix == "settlement" and self.business == "injected")
        ):
            raise ValueError("invalid_matrix")
        if (self.business and self.counter) or (self.goal == "diagnose" and not self.experimental):
            raise ValueError("invalid_experiment_profile")
        return self

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, value: str) -> str:
        target = urlsplit(value)
        if (
            not target.hostname
            or target.username
            or target.password
            or target.query
            or target.fragment
            or (
                target.scheme != "https"
                and not (
                    target.scheme == "http" and target.hostname in {"127.0.0.1", "localhost", "::1"}
                )
            )
        ):
            raise ValueError("invalid_endpoint")
        return value.rstrip("/")


class Reply(Action):
    call_id: str = ""
    text: str = ""
    name: str = ""
    arguments: str = ""
    response_id: str = ""
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    failed: str = ""

    @property
    def usage(self) -> int | None:
        if self.input_tokens is None or self.output_tokens is None:
            return None
        return self.input_tokens + self.output_tokens
