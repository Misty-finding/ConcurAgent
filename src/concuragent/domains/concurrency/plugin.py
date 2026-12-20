"""两类契约共享作业、审批与回执；观测含义与证据门槛由各自契约定义。"""

import asyncio
import json
from pathlib import Path

from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import (
    AgentAction,
    Edit,
    Experiment,
    Read,
    Receipt,
    Study,
    Test,
    check_tool,
)
from concuragent.contracts.run import RunError
from concuragent.policy.approvals import identity
from concuragent.storage.artifacts import digest, get, put
from concuragent.storage.jobs import JobStore
from concuragent.storage.journal import Change, Journal

from .assertions import evaluate, schedule
from .build import profile
from .business import contract, project, source
from .contracts import Evidence, Scenario
from .jvm import tools as jvm
from .study import audit, observe
from .study import schedule as batch


def check(spec: AgentSpec, f: Frame, action: AgentAction) -> None:
    check_tool(action, spec.goal, f.role == "review", spec.experimental)
    if spec.intake:
        from .intake import agent as intake

        intake.check(spec, f, action)
        return
    if isinstance(action, Experiment) and action.proposal is not None:
        raise RunError("intake_proposal_disabled")
    if isinstance(action, Study) and (not spec.matrix or not f.study_ref):
        raise RunError("study_disabled")
    required = set(project.focus(spec.matrix)) if spec.business else {"CounterService.java"}
    editable = required - {source.XML}
    if (
        isinstance(action, Test)
        or (isinstance(action, Edit) and action.path not in editable)
        or (spec.business and isinstance(action, Read) and action.path not in required)
    ):
        raise RunError("outside_business_scope" if spec.business else "outside_counter_scope")
    if isinstance(action, Experiment):
        if required.difference(
            r.path
            for r in f.history
            if r.tool == "read" and (spec.goal != "diagnose" or r.before == r.after == f.snapshot)
        ):
            raise RunError("read_before_trial")
        if (spec.business or spec.goal == "diagnose") and any(
            r.tool == "experiment" and r.after == f.snapshot for r in f.history
        ):
            raise RunError("duplicate_experiment")
    if isinstance(action, Edit) and (
        f.snapshot != f.origin
        or not any(
            r.tool == "experiment" and r.exit_code == 1 and r.after == f.origin for r in f.history
        )
    ):
        raise RunError("reproduce_before_edit")


def freeze(folder: Path, agent: AgentSpec, f: Frame) -> str:
    if agent.intake:
        from .intake import agent as intake

        if f.experiment_plan:
            return intake.verify_profile(folder, agent, f).model_dump_json()
        return intake.freeze(folder, agent, f)
    if agent.counter and agent.collect_jvm:
        base = profile(agent.counter)
        config = jvm.freeze("threads", base.image or profile("docker").image)
        raw = base.model_copy(update={"capture": config}).model_dump_json()
        if f.experiment_plan and f.experiment_plan != raw:
            raise RunError("plan_drift")
        return raw
    if not agent.business or not agent.matrix:
        raise RunError("missing_matrix_plan")
    plan = (
        batch.load(folder, digest(f.experiment_plan.encode()))
        if f.experiment_plan
        else batch.freeze(
            folder,
            f.study_ref,
            contract.plan(agent.business),
            agent.matrix,
            agent.cct_seeds,
            agent.repeats,
            agent.driver_seed,
            agent.collect_jvm,
        )
    )
    if bool(plan.capture) != agent.collect_jvm:
        raise RunError("plan_drift")
    if (
        plan.study_ref,
        plan.snapshot,
        plan.target,
        plan.seeds,
        plan.repeats,
        plan.driver_seed,
        plan.environment.case,
    ) != (
        f.study_ref,
        f.origin,
        agent.matrix,
        agent.cct_seeds,
        agent.repeats,
        agent.driver_seed,
        agent.business,
    ):
        raise RunError("plan_drift")
    return plan.model_dump_json()


async def submit(log: Journal, f: Frame, agent: AgentSpec, *, folder: Path | None = None) -> None:
    if agent.goal == "inspect":
        raise RunError("inspect_read_only")
    if agent.goal == "diagnose":
        expected = identity(agent, log.id, f.turn, f.snapshot, f.response, f.experiment_plan)
        if f.snapshot != f.origin or f.approved_hash != expected:
            raise RunError("approval_stale")
        check(agent, f, Experiment.model_validate_json(f.response))
    if agent.intake:
        from .intake import agent as intake

        if folder is None:
            raise RunError("missing_intake_workspace")
        await intake.submit(log, f, agent, folder)
        return
    spec: Scenario | contract.Business | batch.Plan
    slots: tuple[str, ...] = ()
    if agent.matrix:
        spec = batch.Plan.model_validate_json(f.experiment_plan)
        slots = tuple(r["slot_id"] for r in batch.matrix(spec))
    elif agent.business:
        spec = await asyncio.to_thread(contract.plan, agent.business)
    elif agent.counter:
        spec = (
            Scenario.model_validate_json(f.experiment_plan)
            if agent.collect_jvm
            else await asyncio.to_thread(profile, agent.counter)
        )
    else:
        raise RunError("experiment_disabled")
    plan = spec.model_dump_json()
    if f.experiment_plan and plan != f.experiment_plan:
        raise RunError("experiment_profile_changed")
    f.experiment_plan = plan
    f.job_id = await JobStore(log.db).submit(
        log.id,
        str(f.turn),
        digest(plan.encode()),
        f.snapshot,
        profile=plan,
        slots=slots,
        kind="matrix" if agent.matrix else "business" if agent.business else "counter",
        once=agent.goal == "diagnose",
    )
    f.waiting = "job"
    f.resume_at = "T05"


async def collect(log: Journal, f: Frame, folder: Path, agent: AgentSpec) -> Change:
    if agent.intake:
        from .intake import agent as intake

        return await intake.collect(log, f, folder, agent)
    job = await JobStore(log.db).inspect(log.id, f.job_id)
    if job["state"] != "done":
        raise RunError("job_not_finished")
    result_ref = str(job["result_ref"])
    raw = await asyncio.to_thread(get, folder / "objects", result_ref)
    evidence: Evidence | contract.Result | observe.Result
    if agent.matrix:
        evidence = observe.Result.model_validate_json(raw)
    elif agent.business:
        evidence = contract.Result.model_validate_json(raw)
        contract.qualify(evidence)
    else:
        evidence = Evidence.model_validate_json(raw)
        if (
            evidence.outcome in {"passed", "violated"}
            and evaluate(evidence.scenario, evidence.trials) != evidence.outcome
        ):
            raise RunError("assertion_mismatch")
    if (
        evidence.snapshot != f.snapshot
        or evidence.job_id != f.job_id
        or evidence.contract_hash != digest(f.experiment_plan.encode())
        or evidence.scenario.model_dump_json() != f.experiment_plan
        or job["plan_hash"] != evidence.contract_hash
        or job["snapshot"] != f.snapshot
    ):
        raise RunError("experiment_mismatch")
    if isinstance(evidence, observe.Result):
        await asyncio.to_thread(audit.inspect, folder / "objects", evidence)
    f.pending = await asyncio.to_thread(
        receipt, evidence, result_ref, f.turn, Experiment.model_validate_json(f.response), folder
    )
    f.waiting = ""
    f.resume_at = None
    return Change(turn=f.turn, wake_job=f.job_id)


def receipt(
    evidence: Evidence | contract.Result | observe.Result,
    result_ref: str,
    turn: int,
    action: Experiment,
    folder: Path | None = None,
) -> Receipt:
    """报告复算与 worker 签收使用同一确定性摘要；复算时不写入对象。"""
    observations: object
    if isinstance(evidence, observe.Result):
        observations = dict(
            executed=len(evidence.trials),
            skipped=len(evidence.skipped),
            violations=sum(t.verdict == "violated" for t in evidence.trials),
        )
    elif isinstance(evidence, contract.Result):
        observations = [
            dict(
                mode=s.data.mode,
                http=len(s.data.responses),
                ok=s.data.responses.count("200 0000"),
                primary=s.data.actual.model_dump() if s.data.actual else None,
                stock=s.data.stock,
                reservation=s.data.reservation,
                replica=s.data.replica,
                threads=s.data.threads,
                verdict=s.data.verdict,
            )
            for s in evidence.trials
        ]
    else:
        observations = [[t.mode, t.seed, t.completed, t.actual] for t in evidence.trials]
    summary = json.dumps(
        {
            "outcome": evidence.outcome,
            "reason": evidence.reason,
            "requests": evidence.scenario.requests,
            "workers": evidence.scenario.threads,
            "cleanup": evidence.cleanup,
            "observations": observations,
        },
        separators=(",", ":"),
    )
    ref = put(folder / "objects", summary) if folder else digest(summary.encode())
    valid = evidence.cleanup and evidence.outcome in {"passed", "violated"}
    return Receipt(
        turn=turn,
        tool="experiment",
        before=evidence.snapshot,
        after=evidence.snapshot,
        ref=ref,
        preview=summary,
        job_id=evidence.job_id,
        result_ref=result_ref,
        passed=valid and evidence.outcome == "passed",
        suite=evidence.contract_hash,
        hypothesis=action.hypothesis,
        exit_code=int(evidence.outcome == "violated") if valid else 2,
        tests_run=len(evidence.trials),
    )


def assess(f: Frame, *, business: bool = False) -> str:
    results = [r for r in f.history if r.tool == "experiment"]
    if not results or results[-1].exit_code == 2:
        return "invalid_experiment"
    first, last = results[0], results[-1]
    count = (
        2
        if business
        else (
            len(schedule(Scenario.model_validate_json(f.experiment_plan)))
            if f.experiment_plan
            else None
        )
    )
    if first.before != f.origin or first.exit_code != 1 or f.origin == f.snapshot:
        return "not_reproduced" if first.exit_code == 0 else "missing_failure_or_patch"
    if last.after != f.snapshot:
        return "retest"
    if (
        not last.passed
        or not first.suite
        or first.suite != last.suite
        or not first.tests_run == last.tests_run == count
    ):
        return "business_regression_failed" if business else "counter_regression_failed"
    return "verified"
