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
    producer: Literal[
        "concuragent/p5.0", "concuragent/p5.2", "concuragent/p5.5", "concuragent/intake-v1"
    ] = "concuragent/p5.0"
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
    if spec.matrix == "settlement":
        scope = "同一待支付订单重复结算，仅限目标三人的单订单团队与本次快照"
    trigger = "同一用户重试同一订单" if spec.business else "8 个线程共享一个计数器，完成 24 次递增"
    recipe = (
        "按契约重置初态，向 lock_market_pay_order 发送 cf-user / CF0000000001 的相同请求。"
        "先串行 2 次，再独立重置并发 2 波 × 8 路，客户端 seed 17。核对完整响应、主库与 Redis。"
        if spec.business
        else f"在 {spec.counter} 后端运行 serial、outer、plain 与 controlled，"
        "受控 seed 17、41、83，逐轮从 0 开始核对终值 24。"
    )
    outcome = job["outcome"] if job else None
    if spec.matrix:
        recipe = (
            "同一构建、同一业务键，每槽重置初态，串行 16 次与并发 2 波 × 8 路对照。"
            f"客户端 seed {spec.driver_seed}，服务端种子 {list(spec.cct_seeds)}，每组 {spec.repeats} 次。"
        )
        if spec.matrix == "settlement":
            recipe = (
                "每槽先合法锁单一次；按相对生效时间固定支付时间，核对订单、团队完成人数增量和通知数。"
                + recipe
            )
    verdict: Verdict = "inconclusive"
    rule = "counter-v1"
    evidence: list[str] = []
    contrary: list[str] = []
    gaps: tuple[str, ...]
    if not job:
        gaps = ("未收取有效实验，仅能引用已读源码。",)
    elif not job["cleanup"] or outcome not in {"passed", "violated"}:
        gaps = (f"本次试验无法判定，{outcome}，{job['reason'] or '清理未核实'}",)
    elif spec.matrix:
        pairs = job["pairs"]
        valid = [p for p in pairs if p["overlap"]]
        hits = [p for p in valid if p["verdict"] == "violated"]
        evidence.append(
            f"计划 {len(pairs)} 对，已收取 {len(job['trials'])} 槽，"
            f"有服务端重叠的等量对照 {len(valid)} 对，其中重复占位 {len(hits)} 对。"
        )
        contrary.append("仅限同键主库终态与本轮交错，不能定位具体根因或推断 JVM 竞争。")
        if job["confirmed"]:
            verdict, gaps = "confirmed", ()
        elif outcome == "violated":
            verdict, gaps = "candidate", (
                "须有两次独立且服务端实际重叠的违反，至少一次无插桩和人为调度。",
            )
        elif valid:
            verdict, gaps = "not_reproduced", ("仅限有效配对，未覆盖其他输入和交错。",)
        else:
            gaps = ("未观测到服务端实际重叠。",)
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
        rule = "lock-order-matrix-v2" if spec.matrix else "lock-order-v1"
    if spec.matrix == "settlement":
        rule = "settlement-matrix-v1"
        trigger = "同一订单的重复支付回调"
        evidence = [e.replace("重复占位", "结算不变量违反") for e in evidence]
        if job:
            for trial in job["trials"]:
                if paid := trial.get("settlement"):
                    evidence.append(
                        f'{trial["slot_id"]}：订单状态 {paid["order_status"]}，完成人数增加 {paid["complete_delta"]}，通知 {paid["notifications"]}。'
                    )
            if job["reason"] == "failed_control":
                contrary.append("串行即违反，阻断并发槽，不能把该现象归因于并发。")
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
    if spec.collect_jvm and job and job.get("jvm") and job["cleanup"]:
        return _controls(index, primary, findings[0], job["jvm"])
    return Decision(evidence_index=index, reviews=reviews, findings=findings)


def _controls(
    index: EvidenceIndex, primary: ReviewResult, finding: Finding, study: dict[str, Any]
) -> Decision:
    cases = {c["case"]: c for c in study["cases"]}
    race = cases["plain"]
    region = cases["region"]
    results = [primary]
    findings = [finding]
    controls: tuple[tuple[Claim, dict[str, Any], list[dict[str, Any]], Verdict], ...] = (
        ("jvm_data_race", race, race["witness"], race["verdict"]),
        (
            "atomicity_violation",
            region,
            region.get("cycle_locations", []),
            "confirmed" if region["cycle"] else "inconclusive",
        ),
    )
    for claim, case, events, verdict in controls:
        review_item = ReviewResult(
            claim=claim,
            rule_version="direct-thread-v1",
            verdict=verdict,
            input_refs=tuple(study["refs"]),
            gaps=(
                ()
                if verdict == "confirmed"
                else (case.get("reason", case["status"]) + "：缺少完整的双端见证或区域环。",)
            ),
        )
        results.append(review_item)
        locations = tuple(
            Location(
                path="ThreadCase.java", start=e["line"], end=e["line"], ref=study["source_ref"]
            )
            for e in events
        )
        summary = tuple(
            f'事件 {e["sequence"]}，线程 {e["thread_id"]}，对象 {e["object_id"]}，{e["event"]} {e["variable"]}'
            for e in events
        )
        if case["cycle"]:
            summary += (f'跨区域冲突环 {case["cycle"]}',)
        findings.append(
            Finding(
                **review_item.model_dump(),
                snapshot=index.snapshot,
                locations=locations,
                trigger=(
                    "两个线程访问同一实例" if case is race else "声明 update 读改写必须可串行化"
                ),
                scope=f'独立预置对照 ThreadCase/{case["case"]} · {case["attempt"]}，不归因到 CounterService 或业务工程',
                evidence=summary,
                counter_evidence=("采集器会改变调度，仅复核本次应用事件。",),
                recipe="使用冻结的直接线程夹具、JDK 17、禁网容器及 RAPID；按原事件复核。",
            )
        )
    return Decision(evidence_index=index, reviews=tuple(results), findings=tuple(findings))
