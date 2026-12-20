"""从同一 SQLite 快照与受管工件复核，V03、V04 和离线查询共用。"""

import asyncio
from pathlib import Path
from typing import Any

from concuragent.contracts.agent import AgentSpec, Reply
from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import Experiment, Read, Recall, Receipt, Study
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency import assertions, plugin
from concuragent.domains.concurrency.business import contract, project
from concuragent.domains.concurrency.contracts import Evidence, Observation
from concuragent.domains.concurrency.diagnosis import (
    Decision,
    EvidenceIndex,
    Location,
    decide,
)
from concuragent.domains.concurrency.intake import agent as intake
from concuragent.domains.concurrency.jvm import analysis
from concuragent.domains.concurrency.study import audit, observe
from concuragent.model.plan import tool_call
from concuragent.policy.approvals import identity
from concuragent.reports import business
from concuragent.reports import intake as intake_report
from concuragent.storage.artifacts import digest, get, put
from concuragent.storage.journal import Journal

Json = dict[str, Any]


def _counter(e: Evidence, row: Json, spec: AgentSpec, objects: Path) -> Json:
    if (
        row["kind"] != "counter"
        or bool(e.scenario.capture) != spec.collect_jvm
        or e.scenario.backend != spec.counter
        or e.scenario.model_dump_json() != row["profile"]
        or e.contract_hash != row["plan_hash"]
        or e.contract_hash != digest(row["profile"].encode())
        or e.job_id != row["id"]
        or e.snapshot != row["snapshot"]
    ):
        raise RunError("experiment_mismatch")
    if e.outcome in {"passed", "violated"}:
        if (
            not e.cleanup
            or not e.jar_hash
            or len({t.attempt_id for t in e.trials}) != len(e.trials)
        ):
            raise RunError("invalid_evidence")
        for t in e.trials:
            raw = t.model_dump_json(include=set(Observation.model_fields)).encode()
            if (
                not t.attempt_id
                or assertions.qualify(e.scenario, raw, t.mode, t.seed, t.attempt_id, t.elapsed_ms)
                != t
            ):
                raise RunError("assertion_mismatch")
        if assertions.evaluate(e.scenario, e.trials) != e.outcome:
            raise RunError("assertion_mismatch")
    data = {**e.model_dump(mode="json"), "result_ref": row["result_ref"]}
    if e.jvm_ref and e.scenario.capture:
        data["jvm"] = analysis.inspect(
            objects, e.jvm_ref, e.scenario.capture, row["run_id"], e.job_id, e.contract_hash
        )
        data["input_refs"] = data["jvm"]["refs"]
    return data


def _load(
    objects: Path, key: str, spec: AgentSpec, row: Json, study_ref: str
) -> tuple[Evidence | contract.Result | observe.Result, Json]:
    raw = get(objects, row["result_ref"])
    if spec.matrix:
        matrix = observe.Result.model_validate_json(raw)
        plan = matrix.scenario
        if (
            row["kind"] != "matrix"
            or row["id"] != matrix.job_id
            or row["profile"] != plan.model_dump_json()
            or row["plan_hash"] != matrix.contract_hash
            or row["snapshot"] != matrix.snapshot
            or plan.run_id != key
            or plan.study_ref != study_ref
            or plan.target != spec.matrix
            or plan.environment.case != spec.business
            or plan.seeds != spec.cct_seeds
            or plan.repeats != spec.repeats
            or plan.driver_seed != spec.driver_seed
            or bool(plan.capture) != spec.collect_jvm
        ):
            raise RunError("experiment_mismatch")
        details = audit.inspect(objects, matrix)
        return matrix, {
            **matrix.model_dump(mode="json"),
            **details,
            "result_ref": row["result_ref"],
        }
    if spec.business:
        result = contract.Result.model_validate_json(raw)
        return result, business.describe(result, key, spec.business, row)
    counter = Evidence.model_validate_json(raw)
    return counter, _counter(counter, row, spec, objects)


def _replay(
    objects: Path,
    key: str,
    spec: AgentSpec,
    f: Frame,
    meta: Json,
    calls: list[Json],
    jobs: list[Json],
    final: bool,
) -> tuple[Decision, Json]:
    if f.snapshot != f.origin or (
        spec.business and ((f.input_snapshot != f.origin) != (spec.business == "injected"))
    ):
        raise RunError("revision_mismatch")
    if len(jobs) > 1 or any(j["snapshot"] != f.origin for j in jobs):
        raise RunError("experiment_mismatch")
    records = {j["id"]: j for j in jobs}
    locations = []
    refs = []
    job = None
    items = [Receipt.model_validate_json(c["receipt"]) for c in calls]
    # T06 与 R09 之间，回执已经提交但尚未移入 history。
    if items != f.history and not (not final and f.pending and items == [*f.history, f.pending]):
        raise RunError("receipt_mismatch")
    for i, (item, row) in enumerate(zip(items, calls, strict=True)):
        raw = get(objects, item.ref)
        refs.append(item.ref)
        if item.before != f.origin or item.after != f.origin:
            raise RunError("revision_mismatch")
        if not row["reply"] or row["state"] != "settled":
            raise RunError("missing_call")
        action = tool_call(Reply.model_validate_json(row["reply"]))
        if (
            action.tool != item.tool
            or item.turn != row["turn"]
            or row["action_hash"] != digest((f.origin + action.model_dump_json()).encode())
        ):
            raise RunError("action_changed")
        if isinstance(action, Read):
            if (
                item.path != action.path
                or item.start != action.start
                or not item.end
                or (action.end is not None and item.end != action.end)
                or (spec.business and item.path not in project.focus(spec.matrix))
                or (spec.intake and [item.path] != f.files)
                or item.preview != raw[:300]
            ):
                raise RunError("source_mismatch")
            locations.append(Location(path=item.path, start=item.start, end=item.end, ref=item.ref))
        elif isinstance(action, Experiment):
            if action.proposal is not None and not spec.intake:
                raise RunError("intake_proposal_disabled")
            required = (
                set(f.files)
                if spec.intake
                else set(project.focus(spec.matrix)) if spec.business else {"CounterService.java"}
            )
            if required.difference(loc.path for loc in locations):
                raise RunError("read_before_trial")
            if row["decision"] != "allow" or row["ticket"] != identity(
                spec, key, item.turn, f.origin, action.model_dump_json(), f.experiment_plan
            ):
                raise RunError("approval_stale")
            record = records.pop(item.job_id, None)
            if (
                not record
                or record["state"] != "done"
                or record["call_id"] != str(item.turn)
                or record["profile"] != f.experiment_plan
                or record["result_ref"] != item.result_ref
                or not item.result_ref
                or f.job_id != item.job_id
            ):
                raise RunError("experiment_mismatch")
            if spec.intake:
                shadow = f.model_copy(
                    update={"response": action.model_dump_json(), "history": items[:i]}
                )
                job = intake_report.replay_job(objects.parent, spec, shadow, record)
                expected, _ = intake.make_receipt(job, f.origin, item.result_ref, item.turn, action)
            else:
                evidence, job = _load(objects, key, spec, record, f.study_ref)
                expected = plugin.receipt(evidence, item.result_ref, item.turn, action)
            if item != expected:
                raise RunError("assertion_mismatch")
            job["hypothesis"] = item.hypothesis
            refs.append(item.result_ref)
            refs.extend(job.get("input_refs", []))
        elif isinstance(action, Study):
            from concuragent.app.bindings import study_page

            if not spec.matrix or raw != study_page(objects.parent, f.study_ref, f.origin, action):
                raise RunError("study_drift")
        elif not isinstance(action, Recall):
            raise RunError("diagnosis_read_only")

    if final and (records or not locations):
        raise RunError("missing_evidence")
    uncollected = [
        (
            intake_report.replay_job(objects.parent, spec, f, row)
            if spec.intake
            else _load(objects, key, spec, row, f.study_ref)[1]
        )
        for row in records.values()
        if row["state"] == "done"
    ]
    index = EvidenceIndex(
        producer=(
            "concuragent/intake-v1"
            if spec.intake
            else (
                "concuragent/p5.5"
                if spec.collect_jvm
                else "concuragent/p5.2" if spec.matrix else "concuragent/p5.0"
            )
        ),
        run_id=key,
        project_id=meta["project"],
        created_at=meta["created_at"],
        snapshot=f.origin,
        input_snapshot=f.input_snapshot or f.origin,
        variant=(
            intake.load_module(objects.parent, spec).module_id
            if spec.intake
            else spec.business or "counter"
        ),
        locations=tuple(locations),
        input_refs=tuple(refs),
        job_id=job["job_id"] if job else None,
        contract_hash=job["contract_hash"] if job else None,
        result_ref=job["result_ref"] if job else None,
        attempt_ids=tuple(t["attempt_id"] for t in job["trials"]) if job else (),
    )
    decision = (
        intake_report.decision(index, job) if spec.intake else decide(objects, spec, index, job)
    )
    if final and not f.diagnosis_ref:
        raise RunError("missing_diagnosis")
    if f.diagnosis_ref and (
        get(objects, f.diagnosis_ref) != decision.model_dump_json()
        or f.verification != decision.findings[0].verdict
    ):
        raise RunError("assertion_mismatch")
    return decision, {"experiments": [job] if job else [], "uncollected": uncollected}


async def recompute(
    log: Journal, folder: Path, spec: AgentSpec, frame: Frame, final: bool
) -> tuple[Decision, Json]:
    (meta,) = await log.db.execute_fetchall(
        """SELECT s.project,r.created_at FROM runs r JOIN agent_runs a ON a.run_id=r.id
        JOIN sessions s ON a.session_id=s.id WHERE r.id=?""",
        (log.id,),
    )
    calls = await log.db.execute_fetchall(
        """SELECT c.turn,c.receipt,c.action_hash,m.reply,m.state,a.action_hash AS ticket,a.decision
        FROM calls c LEFT JOIN model_calls m ON c.run_id=m.run_id AND c.turn=m.turn
        LEFT JOIN approvals a ON c.run_id=a.run_id AND c.turn=a.turn
        WHERE c.run_id=? ORDER BY c.turn""",
        (log.id,),
    )
    jobs = await log.db.execute_fetchall(
        """SELECT j.*,x.kind,x.profile FROM jobs j LEFT JOIN experiments x ON x.job_id=j.id
        WHERE j.run_id=?""",
        (log.id,),
    )
    try:
        return await asyncio.to_thread(
            _replay,
            folder / "objects",
            log.id,
            spec,
            frame,
            dict(meta),
            [dict(r) for r in calls],
            [dict(r) for r in jobs],
            final,
        )
    except ValueError as exc:
        raise RunError("invalid_evidence") from exc


async def verify(
    log: Journal, folder: Path, spec: AgentSpec, frame: Frame, *, publish: bool = False
) -> None:
    await log.db.execute("BEGIN")
    try:
        decision, _ = await recompute(log, folder, spec, frame, publish)
    finally:
        await log.db.rollback()
    if publish:
        frame.answer = decision.summary
    else:
        frame.diagnosis_ref = await asyncio.to_thread(
            put, folder / "objects", decision.model_dump_json()
        )
        frame.verification = decision.findings[0].verdict


def markdown(data: Json) -> str:
    idx = data["evidence_index"]
    titles = {
        "business_concurrency": "并发是否触发锁单不变量违反",
        "counter_lost_update": "并发递增是否丢失更新",
        "jvm_data_race": "JVM 数据竞争",
        "atomicity_violation": "原子区域违反",
    }
    if data["findings"][0]["rule_version"] == "settlement-matrix-v1":
        titles["business_concurrency"] = "重复结算是否由并发触发"
    usage = "模拟用量" if data["mode"] == "demo" else "账本用量"
    lines = [
        f"# 并发诊断 · {data['status']} · {data['recomputed']}",
        "",
        f"Run {data['run_id']} · 输入 {idx['input_snapshot']} · 快照 {idx['snapshot']}",
        "",
        f"契约 {idx['contract_hash'] or '未执行'} · 复核工件 {data['diagnosis_ref'] or '未发布'}",
        "",
        f"外部模型请求 {data['real_requests']} 次 · {usage} {data['budget']['used']} Token",
    ]
    if data["error"]:
        lines.append(f"停止原因 {data['error']}")
    for item in data["findings"]:
        lines.extend(
            [
                "",
                f"## {titles[item['claim']]} · {item['verdict']} · {item['rule_version']}",
                "",
                (
                    f"{item['scope']}。触发条件为{item['trigger']}。"
                    if item["locations"]
                    else item["scope"]
                ),
                "",
            ]
        )
        for loc in item["locations"]:
            lines.append(f"- 调查位置 {loc['path']}:{loc['start']}–{loc['end']} · {loc['ref']}")
        for name, field in (
            ("证据", "evidence"),
            ("反证与限制", "counter_evidence"),
            ("缺口", "gaps"),
        ):
            lines.extend(f"- {name}　{note}" for note in item[field])
        lines.extend(["", f"复现配方　{item['recipe']}"])
    for group, title in (
        ("experiments", "已收取的原始观测"),
        ("uncollected", "后台未收取，不计入裁决"),
    ):
        for job in data[group]:
            lines.extend(
                [
                    "",
                    f"## {title}",
                    "",
                    f"作业 {job['job_id']} · {job['outcome']} · {job['result_ref']}",
                    "",
                    f"清理完成 {job['cleanup']} · 停止原因 {job['reason'] or '无'}",
                    "",
                ]
            )
            for control in job.get("jvm", {}).get("cases", []):
                lines.append(
                    f"- JVM 对照 {control['case']} · {control['verdict']} · "
                    f"{control['quality']} · {control.get('reason',control['status'])} · "
                    f"关闭/开启耗时 {control['off_ms']}/{control['on_ms']} ms · {control['attempt']}"
                )
            for capture in job.get("captures", []):
                lines.append(
                    f"- 服务 JVM {capture['attempt']} · {capture['status']} · 事件 {capture['events']} · {capture['reason']}"
                )
            if "pairs" in job:
                for pair in job["pairs"]:
                    lines.append(
                        f"- {pair['pair_id']} · 实跑 {pair['executed']}/2 · {pair['verdict']} · "
                        f"服务端重叠 {pair['overlap']} · 命中 {pair['hits']} · "
                        f"扰动 {pair['perturbations']} · {pair['reason'] or '对照完整'}"
                    )
                lines.append("")
            for trial in job["trials"]:
                if job.get("kind") == "intake":
                    lines.append(intake_report.attempt_line(trial))
                    continue
                if "data" in trial:
                    obs = trial["data"]
                    detail = f"{obs['mode']} · 主库 {business.triple(obs['actual'])} · HTTP {len(obs['responses'])} 次"
                    if "slot_id" in trial:
                        detail = f"{trial['slot_id']} · {detail} · 原件 {trial['raw_ref']}"
                else:
                    detail = f"{trial['mode']} seed {trial['seed']} · 终值 {trial['actual']}/24"
                lines.append(f"- {detail} · {trial['verdict']} · {trial['attempt_id']}")
    lines.extend(["", "源码窗口仅标示调查范围。MARK 和扰动记录不能证明 JVM 访存或并发因果。"])
    return "\n".join(lines)
