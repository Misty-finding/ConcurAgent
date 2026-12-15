"""独立复核同键锁单的重复占位命题。v1 等量证据只接受明确标记的对照样例。"""

from collections import defaultdict
from itertools import combinations
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from concuragent.contracts.run import RunError
from concuragent.infra.profiles import Project
from concuragent.storage.artifacts import digest, get

from ..contracts import Contract
from .oracle import EMPTY, EXPECTED, Mode, State

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Identity = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
PROJECT = Project(
    lab="concuragent-lab", project="group-buy", services=("mysql", "redis", "rabbitmq")
)
# 受信契约中的完整请求体，与服务端每次实际接收的原始字节摘要比较。
BODY_HASH = digest(
    b'{"userId":"cf-user","source":"s01","channel":"c01",'
    b'"goodsId":"9890001","activityId":100123,"outTradeNo":"CF0000000001",'
    b'"notifyConfigVO":{"notifyType":"MQ","notifyMQ":"fixture-unused"}}'
)


class ServerRequest(Contract):
    request_id: Identity
    thread: int = Field(gt=0)
    start_ns: int = Field(ge=0)
    end_ns: int = Field(gt=0)
    body_hash: Sha256
    response: str


class Trial(Contract):
    """一次独立初态、驱动、服务端处理区间及同键主库观测。无模型结论字段。"""

    schema_version: int = Field(ge=1, le=1)
    kind: Literal["lock_order_control"]
    run_id: Identity
    snapshot: Sha256
    contract_hash: Sha256
    pair_id: str = Field(min_length=1)
    attempt_id: Identity
    scope: str
    jar_hash: Sha256
    fixture_hash: Sha256
    mode: Mode
    width: int
    variant: Literal["plain", "mark", "perturb_entry", "perturb_lock"]
    driver_seed: int | None
    cct_seed: int | None
    collect_jvm: bool
    interval_source: Literal["server_monotonic"]
    requests: tuple[ServerRequest, ...] = Field(min_length=16, max_length=16)
    db: Literal["primary"]
    user_id: Literal["cf-user"]
    order_id: Literal["CF0000000001"]
    initial: State
    actual: State
    stock: str
    reservation: str
    background_verified: bool
    cleanup: bool


class Review(Contract):
    schema_version: Literal[1] = 1
    rule_version: Literal["lock-order-v1"] = "lock-order-v1"
    variant: Literal["p4", "control"]
    verdict: Literal["candidate", "inconclusive", "confirmed"]
    input_refs: tuple[str, ...]
    gaps: tuple[str, ...]


def _check_trial(t: Trial) -> None:
    if (
        t.scope != PROJECT.namespace(t.run_id, t.attempt_id)
        or t.initial != EMPTY
        or not t.background_verified
        or not t.cleanup
        or (t.stock, t.reservation) != ("0", "leader")
        or t.variant.startswith("perturb_") != (t.cct_seed is not None)
    ):
        raise RunError("初态、隔离、清理、缓存或调度参数未通过核验")
    if any(
        r.body_hash != BODY_HASH or r.response != "200 0000" or r.start_ns >= r.end_ns
        for r in t.requests
    ):
        raise RunError("请求、响应或服务端区间无效")
    # 同一服务进程的单调时钟，半开区间端点相接不算重叠。
    overlaps = [
        (a, b)
        for a, b in combinations(t.requests, 2)
        if max(a.start_ns, b.start_ns) < min(a.end_ns, b.end_ns)
    ]
    if t.mode == "serial":
        if t.width != 1 or overlaps or t.actual != EXPECTED:
            raise RunError("缺少合法的等量串行基线")
    else:
        ordered = sorted(t.requests, key=lambda r: r.start_ns)
        if (
            t.width != 8
            or max(r.end_ns for r in ordered[:8]) > ordered[8].start_ns
            or not overlaps
            or any(a.thread == b.thread for a, b in overlaps)
        ):
            raise RunError("缺少有效的服务端并发重叠证据")
        if t.actual.orders != 1 or t.actual.teams != 1 or t.actual.locks <= 1:
            raise RunError("未独立重现同一订单重复占位")


def _check_pairs(trials: list[Trial]) -> None:
    if (
        len({t.attempt_id for t in trials}) != len(trials)
        or len({t.scope for t in trials}) != len(trials)
        or len({r.request_id for t in trials for r in t.requests}) != 16 * len(trials)
    ):
        raise RunError("试验、作用域或请求被重复使用")
    pairs: dict[str, list[Trial]] = defaultdict(list)
    for t in trials:
        _check_trial(t)
        pairs[t.pair_id].append(t)
    for pair in pairs.values():
        if len(pair) != 2 or {t.mode for t in pair} != {"serial", "parallel"}:
            raise RunError("串并发对照不成对")
        if len({(t.jar_hash, t.variant, t.cct_seed, t.collect_jvm) for t in pair}) != 1:
            raise RunError("同一对照组的构建或启动参数不同")
    if len({(t.driver_seed, t.fixture_hash) for t in trials}) != 1:
        raise RunError("驱动或初态配方不一致")
    if len({(t.variant, t.jar_hash) for t in trials}) != len({t.variant for t in trials}):
        raise RunError("相同变体复验时构建发生漂移")
    if len(pairs) < 2 or not any(
        t.variant == "plain" and not t.collect_jvm and t.driver_seed is None for t in trials
    ):
        raise RunError("需两次独立违反，至少一次无诊断插桩、采集和人为扰动")


def verify(
    objects: Path,
    *,
    run_id: str,
    snapshot: str,
    contract_hash: str,
    refs: tuple[str, ...] = (),
    observed_violation: bool = False,
) -> Review:
    """只读受信索引指定的原件。历史违反只能提供候选，不能替代等量对照。"""
    if not refs:
        return Review(
            variant="p4",
            verdict="candidate" if observed_violation else "inconclusive",
            input_refs=(),
            gaps=(
                "缺少同构建、同键、等量串并发对照",
                "缺少服务端实际重叠区间",
                "缺少两次独立干净违反，其中至少一次无诊断插桩和人为扰动",
            ),
        )
    try:
        trials = [Trial.model_validate_json(get(objects, ref)) for ref in refs]
        if any(
            (t.run_id, t.snapshot, t.contract_hash) != (run_id, snapshot, contract_hash)
            for t in trials
        ):
            raise RunError("试验不属于当前运行、快照或契约")
        _check_pairs(trials)
    except RunError as exc:
        gaps = (str(exc),)
    except (OSError, ValueError):
        gaps = ("原件不可读或版本、键、字段无效",)
    else:
        return Review(variant="control", verdict="confirmed", input_refs=refs, gaps=())
    return Review(variant="control", verdict="inconclusive", input_refs=refs, gaps=gaps)
