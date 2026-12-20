"""Read-only report adapter for version 1 registered-module execution."""

from pathlib import Path

from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.frame import Frame
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.diagnosis import Decision, EvidenceIndex, Finding, ReviewResult
from concuragent.domains.concurrency.intake.agent import verify_profile
from concuragent.domains.concurrency.intake.evidence import Pair
from concuragent.domains.concurrency.intake.review import inspect_pair
from concuragent.domains.concurrency.study.catalog import Json
from concuragent.storage.artifacts import get


def replay_job(folder: Path, spec: AgentSpec, frame: Frame, row: Json) -> Json:
    profile = verify_profile(folder, spec, frame)
    if (
        row["kind"] != "intake"
        or row["profile"] != profile.model_dump_json()
        or row["plan_hash"] != profile.plan_ref
        or row["run_id"] != profile.scope.run_id
        or row["snapshot"] != profile.scope.snapshot
    ):
        raise RunError("experiment_mismatch")
    result = Pair.model_validate_json(get(folder / "objects", row["result_ref"]))
    return {**inspect_pair(folder, profile, row["id"], result), "result_ref": row["result_ref"]}


def decision(index: EvidenceIndex, job: Json | None) -> Decision:
    check = ReviewResult(
        claim="jvm_data_race",
        rule_version="intake-hb-v1",
        verdict=job["verdict"] if job else "inconclusive",
        input_refs=index.input_refs,
        gaps=(
            ()
            if job and job["verdict"] == "confirmed"
            else (str(job["reason"]) if job else "未收取已批准的送测作业。",)
        ),
    )
    finding = Finding(
        claim=check.claim,
        rule_version=check.rule_version,
        verdict=check.verdict,
        input_refs=check.input_refs,
        gaps=check.gaps,
        snapshot=index.snapshot,
        locations=index.locations,
        trigger=(f"{job['entry_id']} · {job['field']}" if job else "未运行"),
        scope=f"登记模块 {index.variant} 的当前快照",
        evidence=tuple(
            f"{event['method']}:{event['line']} · {event['event']} · T{event['thread_id']}"
            for event in (job["witness"] if job else ())
        ),
        counter_evidence=("覆盖和 HB 结论只适用于本次受限采集。",),
        recipe="以批准的同一计划、入口和构建，分开运行无采集和采集组；按原件复算。",
    )
    return Decision(evidence_index=index, reviews=(check,), findings=(finding,))


def attempt_line(trial: Json) -> str:
    return (
        f"- {trial['mode']} · 执行 {trial['execution']} · 质量 {trial['quality']} · "
        f"覆盖 {trial['coverage']} · 清理 {trial['cleanup']} · {trial['attempt_id']}"
    )
