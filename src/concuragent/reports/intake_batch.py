"""Source-backed batch views; nothing in this module may resume a run."""

import time
from pathlib import Path

from pydantic import ValidationError

from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.frame import Frame
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.intake import decision
from concuragent.domains.concurrency.intake.receipts import AttemptReceipt
from concuragent.domains.concurrency.study.catalog import Json
from concuragent.reports.session import query
from concuragent.storage.db import database
from concuragent.storage.intake import (
    MIN_FOLLOWUP_TOKENS,
    MIN_FOLLOWUP_TURNS,
    Item,
    Round,
    list_items,
    one,
    rounds,
)


async def round_record(home: Path, item: Item, slot: Round) -> Json:
    spec = AgentSpec.model_validate_json(slot.request)
    if spec.intake_previous != slot.prior_ref:
        raise RunError("intake_round_mismatch")
    if not slot.run_id:
        return dict(
            round=slot.number,
            run_id=None,
            status="reserved",
            reason="no_bound_run",
            prior_ref=slot.prior_ref,
            previous_entry=spec.intake_skip,
        )
    run = slot.run_id
    async with database(home) as db:
        row = await one(
            db,
            """SELECT r.plan,r.frame,s.project,a.cancel,a.deadline FROM runs r
            JOIN agent_runs a ON r.id=a.run_id JOIN sessions s ON a.session_id=s.id
            WHERE r.id=? AND a.client_key=?""",
            (run, slot.client_key),
        )
        if not row or row["project"] != item.project or row["plan"] != slot.request:
            raise RunError("intake_round_mismatch")
        frame = Frame.model_validate_json(row["frame"])
        if frame.origin != item.snapshot or spec.intake != item.module_ref:
            raise RunError("intake_round_mismatch")
        vote = await one(
            db,
            "SELECT decision,expires FROM approvals WHERE run_id=? AND turn=?",
            (run, frame.turn),
        )
        timing = await one(
            db,
            """SELECT
                count(CASE WHEN e.node='I01' THEN 1 END) AS starts,
                count(CASE WHEN e.node='I02' THEN 1 END) AS ends,
                (max(CASE WHEN e.node='I02' THEN julianday(t.at) END)
                 -min(CASE WHEN e.node='I01' THEN julianday(t.at) END))*86400000 AS machine,
                (min(CASE WHEN e.node='I01' THEN julianday(t.at) END)-2440587.5)*86400 AS begin,
                (SELECT min(expires)-600 FROM approvals WHERE run_id=?) AS requested
            FROM timeline t JOIN experiment_events e ON t.actor='worker' AND t.source_seq=e.seq
            WHERE t.run_id=?""",
            (run, run),
        )
    status = await query(home, run)
    jobs = status.get("jobs", [])
    has_done = any(j["state"] == "done" for j in jobs)
    reasons = status["error"]
    details: Json = {}
    if has_done or status["status"] in ("completed", "cancelled", "partial", "failed"):
        try:
            details = await query(home, run, "report")
        except (RunError, ValidationError, OSError) as exc:
            reasons = str(exc) if isinstance(exc, RunError) else "report_artifact_invalid"
    report = details.get("experiments", [])
    collected = report[0] if len(report) == 1 else None
    if collected and collected.get("contract_hash") != slot.plan_ref:
        raise RunError("intake_round_mismatch")
    budget = status["budget"]
    return dict(
        round=slot.number,
        run_id=run,
        status=status["status"],
        reason=reasons,
        waiting=status.get("waiting", frame.waiting),
        approval=status.get("approval"),
        vote=dict(vote) if vote else None,
        plan_ref=slot.plan_ref,
        prior_ref=slot.prior_ref,
        previous_entry=spec.intake_skip,
        evidence=collected,
        uncollected=details.get("uncollected", []),
        jobs=jobs,
        findings=details.get("findings", []),
        usage=budget,
        cancelled=bool(row["cancel"]),
        real_requests=status["real_requests"],
        mode=status["mode"],
        deadline=row["deadline"],
        remaining_tokens=max(0, budget["remaining"]),
        remaining_turns=max(0, budget["turn_limit"] - budget["turns"]),
        waiting_for_reconcile=bool(budget["unknown"] or budget["held"])
        or any(j["state"] in ("active", "queued") for j in jobs)
        or bool(details.get("uncollected"))
        or (collected is not None and not collected["cleanup"]),
        machine_ms=(
            max(0, round(timing["machine"]))
            if timing and timing["starts"] == timing["ends"] == 1
            else None
        ),
        wait_ms=(
            max(0, round((timing["begin"] - timing["requested"]) * 1000))
            if timing and timing["begin"] is not None and timing["requested"] is not None
            else None
        ),
    )


def observation(item: Item, view: Json) -> decision.Observation | None:
    job = view.get("evidence")
    if not job:
        return None
    if job["kind"] != "intake" or job["field"] != item.spec.field:
        raise RunError("intake_round_mismatch")
    control, capture = (
        AttemptReceipt.model_validate({k: v for k, v in r.items() if k != "disposition"})
        for r in job["trials"]
    )
    left, right = job["build_refs"]
    return decision.Observation(
        item.snapshot,
        view["plan_ref"],
        view["run_id"],
        job["result_ref"],
        (control, capture),
        (left, right),
        job["reason"],
        job["cleanup"],
    )


def previous_error(first: Json, ref: str | None, entry: str | None) -> str | None:
    """Recheck the link to the completed, collected pair that authorized round two."""
    pair = first.get("evidence") or {}
    if (
        first.get("round") != 1
        or first.get("status") != "completed"
        or first.get("waiting_for_reconcile")
        or not pair.get("cleanup")
        or not ref
        or not entry
        or pair.get("result_ref") != ref
        or pair.get("entry_id") != entry
        or pair.get("reason") != "target_not_covered"
        or [t["disposition"] for t in pair.get("trials", [])] != ["control_ok", "gap"]
    ):
        return str(first.get("reason") or "intake_previous_unverified")
    return None


async def verify_previous(home: Path, item: Item, first: Round, second: Round) -> None:
    try:
        record = await round_record(home, item, first)
        spec = AgentSpec.model_validate_json(second.request)
        reason = previous_error(record, second.prior_ref, spec.intake_skip)
        if spec.intake_previous != second.prior_ref:
            reason = "intake_round_mismatch"
    except (RunError, ValidationError, OSError) as exc:
        reason = str(exc) if isinstance(exc, RunError) else "report_artifact_invalid"
    if reason:
        raise RunError("intake_previous_unverified: " + reason)


async def verify_run_dependency(home: Path, run: str) -> None:
    async with database(home) as db:
        row = await one(
            db,
            """SELECT i.item_key,i.batch_id,b.project
            FROM agent_runs a JOIN intake_rounds d USING(client_key)
            JOIN intake_items i USING(item_key) JOIN intake_batches b USING(batch_id)
            WHERE a.run_id=? AND d.round_no=2""",
            (run,),
        )
        if row is None:
            return
        _, items = await list_items(db, row["project"], row["batch_id"])
        item = next(i for i in items if i.key == row["item_key"])
        slots = await rounds(db, item)
    if len(slots) != 2:
        raise RunError("intake_previous_unverified")
    await verify_previous(home, item, *slots)


def summarize_item(item: Item, records: list[Json], entries: tuple[str, ...]) -> Json:
    last = records[-1] if records else {}
    run, ref = last.get("run_id"), last.get("plan_ref")
    proof = observation(item, last)
    policy = decision.decide(
        proof,
        snapshot=item.snapshot,
        plan_ref=ref or "",
        run_id=run or "",
        round_no=last.get("round", 1),
        entries=entries,
        tokens=last.get("remaining_tokens", 0) - MIN_FOLLOWUP_TOKENS + 1,
        turns=last.get("remaining_turns", 0) - MIN_FOLLOWUP_TURNS + 1,
        seconds=item.deadline - time.time(),
        cancelled=item.cancelled or last.get("cancelled", False),
        outstanding=last.get("waiting_for_reconcile", False),
    )
    dependency_error = (
        previous_error(records[0], last.get("prior_ref"), last.get("previous_entry"))
        if last.get("round") == 2
        else None
    )
    if dependency_error:
        last = {**last, "dependency_error": dependency_error}
        records = [*records[:-1], last]
        policy = decision.Decision("reconcile", "intake_previous_unverified")
    job = last.get("evidence")
    effective = bool(
        job
        and job["cleanup"]
        and job["verdict"] in ("confirmed", "not_reproduced")
        and [t["disposition"] for t in job["trials"]] == ["control_ok", "review"]
        and policy.action != "reconcile"
    )
    if effective:
        state = "effective"
    elif policy.action == "reconcile":
        state = "reconcile"
    elif item.error or (
        job is None
        and last.get("reason")
        and last["reason"]
        not in (
            "cancelled",
            "approval_denied",
            "approval_stale",
            "intake_plan_only",
            "no_bound_run",
        )
    ):
        state = "blocked"
    elif item.cancelled and not proof:
        state = "not_started"
    elif last.get("waiting") == "approval" and not proof:
        vote = last.get("vote") or {}
        if vote.get("decision") == "deny":
            state = "denied"
        elif vote.get("expires", 0) <= time.time():
            state = "expired"
        else:
            state = "approved" if vote.get("decision") == "allow" else "waiting"
    elif last.get("reason") in ("approval_denied", "approval_stale"):
        state = "denied" if last["reason"] == "approval_denied" else "expired"
    elif job and all(t["execution"] == "not_started" for t in job["trials"]):
        state = "not_started"
    elif job and any(t["quality"] in ("invalid", "incomplete") for t in job["trials"]):
        state = "invalid"
    elif job and job["trials"][1]["disposition"] == "gap":
        state = "not_covered"
    elif job:
        state = "unresolved"
    else:
        state = "not_started"
    return dict(
        item_id=item.spec.item_id,
        module=item.spec.module,
        module_ref=item.module_ref,
        snapshot=item.snapshot,
        target=item.spec.target,
        field=item.spec.field,
        phase=item.spec.phase,
        limits=dict(tokens=item.spec.tokens, turns=item.spec.turns, seconds=item.spec.seconds),
        entries=entries,
        state=state,
        effective=effective,
        rounds=records,
        action=policy.action,
        reason=(
            "intake_previous_unverified: " + dependency_error
            if dependency_error
            else item.error or last.get("reason") or policy.reason
        ),
        verdict=job["verdict"] if job else None,
    )


async def render_batch(home: Path, project: str, key: str) -> Json:
    rows = []
    async with database(home) as db:
        batch, items = await list_items(db, project, key)
        saved = [await rounds(db, item) for item in items]
    for item, slots in zip(items, saved, strict=True):
        records: list[Json] = []
        for slot in slots:
            try:
                entry = await round_record(home, item, slot)
            except (RunError, ValidationError, OSError) as exc:
                entry = dict(
                    round=slot.number,
                    run_id=slot.run_id,
                    status="unverified",
                    prior_ref=slot.prior_ref,
                    reason=str(exc) if isinstance(exc, RunError) else "report_artifact_invalid",
                )
            records.append(entry)
        try:
            row = summarize_item(item, records, item.entries)
        except (RunError, ValidationError) as exc:
            reason = str(exc) if isinstance(exc, RunError) else "report_artifact_invalid"
            rejected = {
                "reason": reason,
                "status": "unverified",
                "round": records[-1]["round"],
                "run_id": records[-1]["run_id"],
                "unverified_evidence": records[-1].get("evidence"),
            }
            row = summarize_item(item, [*records[:-1], rejected], item.entries)
        rows.append(row)
    states: dict[str, int] = {}
    for row in rows:
        states[row["state"]] = states.get(row["state"], 0) + 1
    return dict(
        schema_version=1,
        batch_id=batch.batch_id,
        group=batch.group,
        cancelled=all(item.cancelled for item in items),
        total=len(rows),
        effective=states.get("effective", 0),
        counts=states,
        items=rows,
    )


def markdown(report: Json) -> str:
    lines = [
        f"# 送测批次 {report['batch_id']} · {report['group']}",
        f"有效完成 {report['effective']}/{report['total']}",
        "",
        " · ".join(f"{name} {count}" for name, count in report["counts"].items()),
        "",
    ]
    for item in report["items"]:
        lines.append(
            f"- **{item['item_id']}** · {item['module']} · {item['state']} · "
            f"{item['reason']} · {item['snapshot']}"
        )
        for view in item["rounds"]:
            lines.append(
                f"  - 第 {view['round']} 轮 · {view['status']} · Run {view.get('run_id') or '—'}"
            )
            if (
                (approval := view.get("approval"))
                and not view.get("cancelled")
                and not view.get("dependency_error")
            ):
                plan = approval["intake"]
                draft = plan["proposal"]
                citations = "、".join(f"{c['start']}–{c['end']}" for c in draft["citations"])
                lines.append(
                    f"    候选入口 {draft['entry_id']} · 字段 {draft['field']}"
                    f" · 引用 {citations} · 仅预览 {plan['plan_only']}"
                )
                lines.append(f"    票据 {approval['action_hash']} · 计划 {view['plan_ref']}")
            if job := view.get("evidence"):
                lines.append(
                    f"    入口 {job['entry_id']} · {job['field']} · {job['verdict']}"
                    f" · 原件 {job['result_ref']}"
                )
                lines.append(
                    "    "
                    + " · ".join(
                        f"{t['mode']}: {t['reason']} / {t['cleanup']}" for t in job["trials"]
                    )
                )
    return "\n".join(lines)
