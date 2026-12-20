"""冻结的计数器契约与 JVM 观测。模型不能更改驱动、oracle 或执行参数。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Capture(Contract):
    schema_version: Literal[1] = 1
    target: Literal["threads", "service"]
    agent: str
    image: str
    fixture: str
    engine: str
    max_events: Literal[4096] = 4096


class Scenario(Contract):
    source: Literal["CounterService.java"] = "CounterService.java"
    threads: Literal[8] = 8
    requests: Literal[24] = 24
    seeds: tuple[int, ...] = (17, 41, 83)
    backend: Literal["local", "docker"] = "docker"
    image: str = ""
    driver_hash: str
    toolchain: str
    capture: Capture | None = Field(default=None, exclude_if=lambda x: x is None)


class Observation(Contract):
    mode: Literal["serial", "plain", "outer", "controlled"]
    seed: int
    initial: int
    completed: int
    threads: int
    hits: int
    actual: int


class Trial(Observation):
    attempt_id: str
    verdict: Literal["passed", "violated", "invalid"]
    elapsed_ms: int


class Evidence(Contract):
    job_id: str
    snapshot: str
    scenario: Scenario
    contract_hash: str
    jar_hash: str = ""
    cache_hit: bool = False
    trials: list[Trial] = Field(default_factory=list)
    nodes: list[str] = Field(default_factory=list)
    outcome: Literal["passed", "violated", "invalid", "unknown", "cancelled"]
    reason: str = ""
    cleanup: bool = False
    jvm_ref: str = Field(default="", exclude_if=lambda x: not x)
