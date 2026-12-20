"""Advance one reserved round at a time. A follow-up never inherits a ticket."""

import asyncio
import time
from dataclasses import dataclass
from pathlib import Path

from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.frame import Frame
from concuragent.contracts.intake import Citation, Proposal
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.intake import decision, registry, views
from concuragent.domains.concurrency.intake.batch import Group
from concuragent.domains.concurrency.intake.contracts import ModuleSpec
from concuragent.model.responses import Responses
from concuragent.reports.intake_batch import observation, round_record, verify_previous
from concuragent.runtime.session import TERMINAL, execute
from concuragent.runtime.start import start_agent
from concuragent.storage import intake as store
from concuragent.storage.db import database


@dataclass(frozen=True, slots=True)
class Planner:
    model: str
    endpoint: str
    plan_only: bool


def scripted(module: ModuleSpec, source: str, field: str, skip: str | None) -> Proposal:
    options = views.entry_view(module, {module.source: source})
    entry = next((e for e in options if "branch" in e and e["entry_id"] != skip), None)
    name = field.split(":")[0]
    field_line = next(
        (i for i, line in enumerate(source.splitlines(), 1) if line.strip() == f"int {name};"), None
    )
    if entry is None or field_line is None:
        raise RunError("entry_material_missing")
    return Proposal(
        schema_version=1,
        entry_id=entry["entry_id"],
        field=field,
        citations=(
            Citation(start=field_line, end=field_line),
            Citation(start=entry["branch"], end=entry["branch"]),
        ),
        reason="按已登记入口顺序选择尚未使用的用例。",
    )


def _spec(
    item: store.Item,
    group: Group,
    planner: Planner,
    module: ModuleSpec,
    source: str,
    proposal: Proposal | None,
    previous: decision.Observation | None = None,
) -> AgentSpec:
    skip = previous.receipts[1].entry_id if previous else None
    if group == "script":
        proposal = scripted(module, source, item.spec.field, skip)
    if group == "manual" and proposal is None:
        raise RunError("manual_followup_required")
    if proposal and (proposal.field != item.spec.field or proposal.entry_id == skip):
        raise RunError("outside_intake_target")
    return AgentSpec(
        model=planner.model,
        endpoint=planner.endpoint,
        prompt=item.spec.target,
        goal="diagnose",
        seconds=item.spec.seconds,
        intake=item.module_ref,
        intake_manual=proposal,
        intake_plan_only=planner.plan_only,
        intake_target=item.spec.field,
        intake_skip=skip,
        intake_previous=previous.result_ref if previous else None,
    )


async def _drive(
    home: Path,
    root: Path,
    item: store.Item,
    slot: store.Round,
    provider: Responses | None,
) -> store.Round:
    spec = AgentSpec.model_validate_json(slot.request)
    key = slot.run_id
    if key is None:
        if item.cancelled:
            return slot
        key = await start_agent(
            home,
            root,
            spec,
            tokens=slot.tokens,
            turns=slot.turns,
            client_key=slot.client_key,
            intake_reserved=True,
        )
    async with database(home) as db:
        await store.bind_run(db, item, slot, key)
        state = await store.one(
            db,
            """SELECT r.status,r.frame,a.cancel FROM runs r
            JOIN agent_runs a ON a.run_id=r.id WHERE r.id=?""",
            (key,),
        )
        if not state:
            raise RunError("intake_round_mismatch")
        f = Frame.model_validate_json(state["frame"])
        settled = state["status"] in TERMINAL
        waiting = False
        expired = False
        if f.waiting == "approval" and not state["cancel"]:
            row = await store.one(
                db,
                "SELECT decision,expires FROM approvals WHERE run_id=? AND turn=?",
                (key, f.turn),
            )
            waiting = bool(row and row["decision"] == "pending" and row["expires"] > time.time())
        if f.waiting == "job" and state["cancel"]:
            job = await store.one(
                db, "SELECT state FROM jobs WHERE id=? AND run_id=?", (f.job_id, key)
            )
            expired = bool(job and job["state"] == "active")
    if not settled and not waiting and not expired:
        await execute(home, key, provider=provider)
    async with database(home) as db:
        return next(r for r in await store.rounds(db, item) if r.client_key == slot.client_key)


async def advance_item(
    home: Path,
    root: Path,
    item: store.Item,
    group: Group,
    planner: Planner | None,
    *,
    provider: Responses | None = None,
    user_proposal: Proposal | None = None,
) -> None:
    async with database(home) as db:
        known = await store.rounds(db, item)
    if known and known[-1].number == 2:
        previous_recipe = AgentSpec.model_validate_json(known[-1].request)
        if user_proposal is not None and user_proposal != previous_recipe.intake_manual:
            raise RunError("intake_round_conflict")
        if not item.cancelled and known[-1].run_id is None:
            await verify_previous(home, item, known[0], known[-1])
        await _drive(home, root, item, known[-1], provider)
        return
    if not known and item.cancelled:
        return
    if not known:
        if planner is None:
            raise RunError("missing_intake_planner")
        module, raw = await asyncio.to_thread(registry.registration, root, item.module_ref)
        recipe = _spec(item, group, planner, module, raw.decode(), item.spec.proposal)
        async with database(home) as db:
            known = [await store.reserve_round(db, item, 1, recipe)]
    first = await _drive(home, root, item, known[0], provider)
    first_report = await round_record(home, item, first)
    if first_report.get("status") != "completed" or item.cancelled:
        return
    proof = observation(item, first_report)
    if proof is None:
        return
    module, raw = await asyncio.to_thread(registry.registration, root, item.module_ref)
    choice = decision.decide(
        proof,
        snapshot=item.snapshot,
        plan_ref=first.plan_ref or "",
        run_id=first.run_id or "",
        round_no=1,
        entries=tuple(e.entry_id for e in module.entries),
        tokens=first_report["remaining_tokens"] - store.MIN_FOLLOWUP_TOKENS + 1,
        turns=first_report["remaining_turns"] - store.MIN_FOLLOWUP_TURNS + 1,
        seconds=item.deadline - time.time(),
        cancelled=first_report["cancelled"],
        outstanding=first_report["waiting_for_reconcile"],
    )
    if choice.action != "propose_followup":
        return
    proposal = user_proposal or item.spec.followup
    if group == "manual" and proposal is None:
        return
    original = AgentSpec.model_validate_json(first.request)
    next_planner = Planner(original.model, original.endpoint, original.intake_plan_only)
    recipe = _spec(item, group, next_planner, module, raw.decode(), proposal, proof)
    async with database(home) as db:
        followup = await store.reserve_round(db, item, 2, recipe, proof)
    await _drive(home, root, item, followup, provider)
