"""Bridge registered intake plans to the existing Agent protocol and job store."""

import asyncio
import json
from pathlib import Path

from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import AgentAction, Experiment, Read, Recall, Receipt
from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest, get, put
from concuragent.storage.jobs import JobStore
from concuragent.storage.journal import Change, Journal

from ..study.catalog import Json, encode
from . import plan, registry, views
from .contracts import ModuleSpec, Scope
from .evidence import JobProfile, Pair
from .review import inspect_pair

CORRECTABLE = frozenset(
    {
        "proposal_required",
        "entry_not_registered",
        "citation_out_of_range",
        "citation_not_read",
        "field_mismatch",
        "entry_citation_missing",
        "field_citation_missing",
        "manual_proposal_conflict",
        "outside_intake_target",
    }
)


def load_module(folder: Path, spec: AgentSpec) -> ModuleSpec:
    if not spec.intake:
        raise RunError("intake_disabled")
    module = plan.load(folder / "objects", spec.intake, ModuleSpec)
    registry.verify_registration(module)
    return module


def check(spec: AgentSpec, f: Frame, action: AgentAction) -> None:
    if isinstance(action, Read):
        if f.files != [action.path]:
            raise RunError("outside_intake_scope")
    elif isinstance(action, Experiment):
        if any(r.tool == "experiment" for r in f.history):
            raise RunError("duplicate_experiment")
        if spec.intake_manual is not None and action.proposal is not None:
            raise RunError("manual_proposal_conflict")
        proposal = spec.intake_manual or action.proposal
        if not proposal:
            raise RunError("proposal_required")
        if (spec.intake_target and proposal.field != spec.intake_target) or (
            proposal.entry_id == spec.intake_skip
        ):
            raise RunError("outside_intake_target")
    elif not isinstance(action, Recall):
        raise RunError("diagnosis_read_only")


def freeze(folder: Path, spec: AgentSpec, f: Frame) -> str:
    module = load_module(folder, spec)
    scope = plan.load(folder / "objects", f.intake_scope, Scope)
    if scope.snapshot != f.origin or f.snapshot != f.origin:
        raise RunError("scope_mismatch")
    action = Experiment.model_validate_json(f.response)
    check(spec, f, action)
    proposal = spec.intake_manual or action.proposal
    if proposal is None:
        raise RunError("proposal_required")
    views.verify_selection(folder, module, proposal, None if spec.intake_manual else f.history)
    ref = plan.freeze(folder, scope, module, proposal)
    profile = JobProfile(schema_version=1, scope=scope, plan_ref=ref).model_dump_json()
    if f.experiment_plan and profile != f.experiment_plan:
        raise RunError("plan_drift")
    return profile


def verify_profile(folder: Path, spec: AgentSpec, f: Frame) -> JobProfile:
    profile = JobProfile.model_validate_json(f.experiment_plan)
    if profile.model_dump_json() != f.experiment_plan:
        raise RunError("plan_drift")
    scope = plan.load(folder / "objects", f.intake_scope, Scope)
    frozen = plan.load_frozen(folder, scope, profile.plan_ref)
    if profile.scope != scope or frozen.module_ref != spec.intake or f.origin != scope.snapshot:
        raise RunError("plan_drift")
    action = Experiment.model_validate_json(f.response)
    proposal = spec.intake_manual or action.proposal
    if (
        (spec.intake_manual and action.proposal)
        or frozen.proposal != proposal
        or (spec.intake_target and frozen.proposal.field != spec.intake_target)
        or frozen.proposal.entry_id == spec.intake_skip
    ):
        raise RunError("plan_drift")
    views.verify_selection(
        folder,
        load_module(folder, spec),
        frozen.proposal,
        None if spec.intake_manual else f.history,
    )
    return profile


async def submit(log: Journal, f: Frame, spec: AgentSpec, folder: Path) -> None:
    if spec.intake_plan_only:
        raise RunError("intake_plan_only")
    profile = await asyncio.to_thread(verify_profile, folder, spec, f)
    f.job_id = await JobStore(log.db).submit(
        log.id,
        str(f.turn),
        profile.plan_ref,
        f.snapshot,
        profile=profile.model_dump_json(),
        kind="intake",
        once=True,
    )
    f.waiting = "job"
    f.resume_at = "T05"


def make_receipt(
    details: Json,
    snapshot: str,
    result_ref: str,
    turn: int,
    action: Experiment,
) -> tuple[Receipt, str]:
    summary = encode({k: details[k] for k in ("kind", "entry_id", "verdict", "reason", "trials")})
    raw_ref = digest(summary.encode())
    return (
        Receipt(
            tool="experiment",
            turn=turn,
            before=snapshot,
            after=snapshot,
            ref=raw_ref,
            preview=summary,
            job_id=details["job_id"],
            result_ref=result_ref,
            suite=details["contract_hash"],
            hypothesis=action.hypothesis,
            exit_code=(
                2
                if details["verdict"] == "inconclusive"
                else int(details["verdict"] == "confirmed")
            ),
            tests_run=sum(r["execution"] == "returned" for r in details["trials"]),
        ),
        summary,
    )


async def collect(log: Journal, f: Frame, folder: Path, spec: AgentSpec) -> Change:
    job = await JobStore(log.db).inspect(log.id, f.job_id)
    profile = await asyncio.to_thread(verify_profile, folder, spec, f)
    if (job["state"], job["snapshot"], job["plan_hash"]) != ("done", f.snapshot, profile.plan_ref):
        raise RunError("experiment_mismatch")
    ref = str(job["result_ref"])
    result = Pair.model_validate_json(await asyncio.to_thread(get, folder / "objects", ref))
    details = await asyncio.to_thread(inspect_pair, folder, profile, f.job_id, result)
    f.pending, summary = make_receipt(
        details, f.snapshot, ref, f.turn, Experiment.model_validate_json(f.response)
    )
    await asyncio.to_thread(put, folder / "objects", summary)
    f.waiting = ""
    f.resume_at = None
    return Change(turn=f.turn, wake_job=f.job_id)


def context(folder: Path, spec: AgentSpec, f: Frame) -> Json:
    module = load_module(folder, spec)
    source = views.current_source(folder, module)
    entries = tuple(
        e
        for e in views.entry_view(module, {module.source: source})
        if e.get("entry_id") != spec.intake_skip
    )
    if not any("branch" in entry for entry in entries):
        raise RunError("entry_material_missing")
    return dict(
        profile=module.profile,
        **({"target_field": spec.intake_target} if spec.intake_target else {}),
        **(
            {"previous_gap": {"entry_id": spec.intake_skip, "reason": "target_not_covered"}}
            if spec.intake_previous
            else {}
        ),
        entries=entries,
        windows=[
            dict(turn=r.turn, start=r.start, end=r.end, ref=r.ref)
            for r in f.history
            if r.tool == "read" and r.after == f.snapshot
        ],
    )


def approval_view(folder: Path, raw: str) -> Json:
    profile = JobProfile.model_validate_json(raw)
    frozen = plan.load_frozen(folder, profile.scope, profile.plan_ref)
    return dict(
        plan_ref=profile.plan_ref,
        module_ref=frozen.module_ref,
        proposal=json.loads(frozen.proposal.model_dump_json()),
        toolchain_ref=profile.scope.toolchain_ref,
    )
