"""P5.0 的可复算结论。P3/P4 观测没有 JVM 事件或完整的等量见证。"""

from pathlib import Path
from typing import Any, Literal

from concuragent.contracts.agent import AgentSpec

from .business import review
from .contracts import Contract

Verdict = Literal["candidate", "confirmed", "refuted", "not_reproduced", "inconclusive"]
Claim = Literal[
    "business_concurrency", "counter_lost_update", "jvm_data_race", "atomicity_violation"
]


class Location(Contract):
    path: str
    start: int
    end: int
    ref: str


class EvidenceIndex(Contract):
    schema_version: Literal[1] = 1
    kind: Literal["evidence_index"] = "evidence_index"
    producer: Literal["concuragent/p5.0"] = "concuragent/p5.0"
    run_id: str
    project_id: str
    created_at: str
    input_snapshot: str
    snapshot: str
    variant: str
    locations: tuple[Location, ...]
    input_refs: tuple[str, ...]
    job_id: str | None
    contract_hash: str | None
    result_ref: str | None
    attempt_ids: tuple[str, ...]


class ReviewResult(Contract):
    schema_version: Literal[1] = 1
    claim: Claim
    rule_version: str
    verdict: Verdict
    input_refs: tuple[str, ...]
    gaps: tuple[str, ...]


class Finding(ReviewResult):
    snapshot: str
    locations: tuple[Location, ...]
    trigger: str
    scope: str
    evidence: tuple[str, ...]
    counter_evidence: tuple[str, ...]
    recipe: str


class Decision(Contract):
    schema_version: Literal[1] = 1
    evidence_index: EvidenceIndex
    reviews: tuple[ReviewResult, ...]
    findings: tuple[Finding, ...]

    @property
    def summary(self) -> str:
        primary = self.findings[0]
        return " ".join((primary.scope, primary.verdict, *primary.evidence, *primary.gaps))


def decide(
    objects: Path, spec: AgentSpec, index: EvidenceIndex, job: dict[str, Any] | None
) -> Decision:
    scope = {
        "original": "锁单原始输入的受限副本",
        "dirty": "脏初态环境对照",
        "injected": "人工注入负对照，不能归为原工程缺陷",
        None: "计数器样例",
    }[spec.business]
    scope += "，仅限当前快照、初态与驱动"
    trigger = "同一用户重试同一订单" if spec.business else "8 个线程共享一个计数器，完成 24 次递增"
    recipe = (
        "按契约重置初态，向 lock_market_pay_order 发送 cf-user / CF0000000001 的相同请求。"
        "先串行 2 次，再独立重置并发 2 波 × 8 路，客户端 seed 17。核对完整响应、主库与 Redis。"
        if spec.business
        else f"在 {spec.counter} 后端运行 serial、outer、plain 与 controlled，"
        "受控 seed 17、41、83，逐轮从 0 开始核对终值 24。"
    )
    outcome = job["outcome"] if job else None
    verdict: Verdict = "inconclusive"
    rule = "counter-v1"
    evidence: list[str] = []
    contrary: list[str] = []
    gaps: tuple[str, ...]
    if not job:
        gaps = ("未收取有效实验，仅能引用已读源码。",)
    elif not job["cleanup"] or outcome not in {"passed", "violated"}:
        gaps = (f"本次试验无法判定，{outcome}，{job['reason'] or '清理未核实'}",)
    else:
        trials = job["trials"]
        if spec.business:
            contrary.append("串行 2 次通过，串并发请求量与构建均不同，不能排除这些差异。")
            observed = trials[-1]["data"]
            actual = observed["actual"]
            evidence.append(
                f"并发组 {outcome}，成功响应 {observed['responses'].count('200 0000')}/16，"
                f"主库订单、团队、锁定数为 ({actual['orders']}, {actual['teams']}, {actual['locks']})，"
                f"Redis 为 {observed['stock']} / {observed['reservation']}。"
            )
            checked = review.verify(
                objects,
                run_id=index.run_id,
                snapshot=index.snapshot,
                contract_hash=job["contract_hash"],
                observed_violation=outcome == "violated",
            )
            verdict, gaps = checked.verdict, checked.gaps
        else:
            contrary.append("串行与外层锁对照均通过。受控钩子的调度不能证明自然交错。")
            for trial in trials[2:]:
                target = evidence if trial["verdict"] == "violated" else contrary
                target.append(f"{trial['mode']} seed {trial['seed']} 终值 {trial['actual']}/24")
            verdict, gaps = "candidate", ("缺少不依赖测试钩子的独立重现及源码归因。",)
        if outcome == "passed":
            verdict, gaps = "not_reproduced", ("本轮未观察到违反，其他输入与交错未覆盖。",)
    if spec.business:
        rule = "lock-order-v1"
    claim: Claim = "business_concurrency" if spec.business else "counter_lost_update"
    primary = ReviewResult(
        claim=claim, rule_version=rule, verdict=verdict, gaps=gaps, input_refs=index.input_refs
    )
    reviews = (
        primary,
        ReviewResult(
            claim="jvm_data_race",
            rule_version="hb-v1",
            verdict="inconclusive",
            input_refs=(),
            gaps=("缺少 JVM 冲突事件对、同步覆盖和独立 HB 见证。",),
        ),
        ReviewResult(
            claim="atomicity_violation",
            rule_version="region-v1",
            verdict="inconclusive",
            input_refs=(),
            gaps=("缺少已声明的原子区域、完整边界及冲突环。",),
        ),
    )
    findings = tuple(
        Finding(
            **item.model_dump(),
            snapshot=index.snapshot,
            locations=index.locations if item is primary else (),
            trigger=trigger if item is primary else "未确定",
            scope=scope,
            evidence=tuple(evidence) if item is primary else (),
            counter_evidence=tuple(contrary) if item is primary else (),
            recipe=recipe if item is primary else "当前驱动未采集相关事件。",
        )
        for item in reviews
    )
    return Decision(evidence_index=index, reviews=reviews, findings=findings)
