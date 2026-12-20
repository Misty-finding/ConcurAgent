"""持久化模型任务的公开配置；密钥从不写入配置和数据库。"""

from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, ValidationInfo, field_validator, model_validator

from concuragent.contracts.intake import Identifier, IntField, Proposal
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
    collect_jvm: bool = Field(default=False, exclude_if=lambda x: not x)
    counter: Literal["local", "docker"] | None = None
    business: Literal["original", "injected", "dirty"] | None = None
    matrix: Literal["lock", "settlement"] | None = Field(
        default=None, exclude_if=lambda x: x is None
    )
    cct_seeds: tuple[int, ...] = Field(default=(), max_length=3, exclude_if=lambda v: not v)
    driver_seed: int | None = Field(default=None, ge=0, lt=2**31, exclude_if=lambda v: v is None)
    repeats: int = Field(default=1, ge=1, le=2, exclude_if=lambda v: v == 1)
    session: str = Field(default="", max_length=64, pattern="^[a-zA-Z0-9_-]*$")
    intake: str | None = Field(
        default=None, pattern="^[0-9a-f]{64}$", exclude_if=lambda v: v is None
    )
    intake_manual: Proposal | None = Field(default=None, exclude_if=lambda v: v is None)
    intake_plan_only: bool = Field(default=False, exclude_if=lambda v: not v)
    intake_target: IntField | None = Field(default=None, exclude_if=lambda v: v is None)
    intake_skip: Identifier | None = Field(default=None, exclude_if=lambda v: v is None)
    intake_previous: str | None = Field(
        default=None,
        pattern="^[0-9a-f]{64}$",
        exclude_if=lambda v: v is None,
    )

    @property
    def experimental(self) -> bool:
        return bool(self.counter or self.business or self.intake)

    @model_validator(mode="before")
    @classmethod
    def default_goal(cls, data: object) -> object:
        if (
            isinstance(data, dict)
            and "goal" not in data
            and (data.get("counter") or data.get("business") or data.get("intake"))
        ):
            return {**data, "goal": "diagnose"}
        return data

    @field_validator("cct_seeds", mode="before")
    @classmethod
    def restore_seeds(cls, value: object, info: ValidationInfo) -> object:
        # default_goal 的前置校验会先把 JSON 数组解为 list。
        return tuple(value) if info.mode == "json" and isinstance(value, list) else value

    @field_validator("intake_manual", mode="before")
    @classmethod
    def restore_manual(cls, value: object, info: ValidationInfo) -> object:
        if info.mode == "json" and isinstance(value, dict):
            import json

            return Proposal.model_validate_json(json.dumps(value))
        return value

    @model_validator(mode="after")
    def check_domain(self) -> "AgentSpec":
        if self.intake and (
            self.goal != "diagnose"
            or any((self.counter, self.business, self.matrix, self.collect_jvm, self.review))
        ):
            raise ValueError("invalid_intake_profile")
        if bool(self.intake_skip) != bool(self.intake_previous) or (
            self.intake_skip and not self.intake_target
        ):
            raise ValueError("invalid_intake_followup")
        if not self.intake and any(
            (
                self.intake_manual,
                self.intake_plan_only,
                self.intake_target,
                self.intake_skip,
            )
        ):
            raise ValueError("invalid_intake_profile")
        if self.intake and bool(self.intake_manual) != (self.endpoint == "https://offline.invalid"):
            # The fixed-response tests may use a local transport with a model profile.
            raise ValueError("invalid_intake_provider")
        if self.collect_jvm and (
            self.goal != "diagnose"
            or not (self.counter or self.matrix)
            or self.cct_seeds
            or self.business == "injected"
        ):
            raise ValueError("invalid_jvm_profile")
        if len(set(self.cct_seeds)) != len(self.cct_seeds) or any(
            not 0 <= n < 2**31 for n in self.cct_seeds
        ):
            raise ValueError("invalid_schedule")
        if not self.matrix and (
            self.cct_seeds or self.driver_seed is not None or self.repeats != 1
        ):
            raise ValueError("missing_matrix")
        if self.matrix and (
            not self.business
            or self.goal != "diagnose"
            or (self.matrix == "settlement" and (self.business == "injected" or self.cct_seeds))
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
