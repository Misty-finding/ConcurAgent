"""冻结可执行参数与验证边界，报告只用已保存的事实重算。"""

from typing import Literal

from pydantic import Field

from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest

from ..build import profile
from ..contracts import Contract
from . import fixtures, maven, oracle, source


class Business(Contract):
    kind: Literal["business"] = "business"
    case: Literal["original", "injected", "dirty"] = "original"
    endpoint: Literal["/api/v1/gbm/trade/lock_market_pay_order"] = (
        "/api/v1/gbm/trade/lock_market_pay_order"
    )
    lab: Literal["concuragent-lab"] = "concuragent-lab"
    requests: Literal[16] = 16
    threads: Literal[8] = 8
    seed: Literal[17] = 17
    fixture: Literal["2-27+compat-v1+seed-v1"] = "2-27+compat-v1+seed-v1"
    image: str
    runtime: str
    driver_hash: str

    @property
    def fingerprint(self) -> str:
        return digest(self.model_dump_json().encode())


def plan(case: Literal["original", "injected", "dirty"]) -> Business:
    # 运行期不暴露完整 Maven 依赖仓库。
    image = profile("docker", "concuragent-maven:17").image
    runtime = profile("docker").image
    files = sorted(maven.ASSETS.iterdir()) + [fixtures.PROJECT]
    driver = digest("".join(p.name + digest(p.read_bytes()) for p in files if p.is_file()).encode())
    return Business(case=case, image=image, runtime=runtime, driver_hash=driver)


class Sample(Contract):
    attempt_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    scope: str
    build: maven.Bundle
    data: oracle.Observation
    snapshot: str
    contract_hash: str


class Result(Contract):
    job_id: str
    snapshot: str
    scenario: Business
    contract_hash: str
    sql: source.Statement | None = None
    probes: list[maven.Anchor] = Field(default_factory=list)
    trials: list[Sample] = Field(default_factory=list)
    nodes: list[str] = Field(default_factory=list)
    outcome: Literal["passed", "violated", "invalid", "unknown", "cancelled", "timeout"] = "invalid"
    cleanup: bool = False
    reason: str = ""


def qualify(r: Result) -> None:
    if r.scenario.fingerprint != r.contract_hash:
        raise RunError("contract_changed")
    if r.outcome not in {"passed", "violated"}:
        return
    if (
        not r.cleanup
        or not r.sql
        or r.sql.dynamic
        or len(r.trials) != 2
        or r.scenario.case == "dirty"
    ):
        raise RunError("invalid_evidence")
    first, last = r.trials
    if (
        first.data.mode != "serial"
        or first.data.verdict != "passed"
        or last.data.mode != "parallel"
        or last.data.verdict != r.outcome
        or first.scope == last.scope
        or first.attempt_id == last.attempt_id
        or first.build.key == last.build.key
        or first.build.sha == last.build.sha
        or [(a.mark, a.path) for a in r.probes] != [("entry", source.ENTRY), ("lock", source.LOCK)]
    ):
        raise RunError("assertion_mismatch")
    for t in r.trials:
        if (
            not t.data.background_verified
            or t.data.stock == "unknown"
            or t.data.reservation == "unknown"
            or t.contract_hash != r.contract_hash
            or t.snapshot != r.snapshot
        ):
            raise RunError("unbound_observation")
