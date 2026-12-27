"""Opt-in, session-authenticated control routes for persisted runs."""

import json
from asyncio import Lock, to_thread
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC
from pathlib import Path
from typing import Annotated, Literal
from weakref import WeakValueDictionary

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from concuragent.contracts.run import RunError
from concuragent.contracts.workflow import ReviewConclusion
from concuragent.storage.db import transaction
from concuragent.storage.recovery import (
    ApprovalTicket,
    CancelState,
    approve_ticket,
    get_cancel_request,
)
from concuragent.storage.workflow import WorkflowStore
from concuragent.workflow.recovery import (
    Cleanup,
    Inspector,
    RecoveryReport,
    reconcile_on_startup,
    request_cancel,
)

from .auth import require_session
from .routes_read import _SHA, _artifact_linked, _read_artifact, _read_store, _run_row

router = APIRouter(prefix="/api/runs/{run_id}", dependencies=[Depends(require_session)])


class ApprovalDecision(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    decision: Literal["approve", "reject"]
    plan_ref: str = Field(min_length=1)
    action_hash: str = Field(min_length=1)


class ControlRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    request_key: str = Field(min_length=1)


def _review_from_json(value: object) -> object:
    # JSON arrays represent the strict workflow contract's tuple fields.
    return (
        ReviewConclusion.model_validate_json(json.dumps(value))
        if isinstance(value, dict)
        else value
    )


class ReviewRequest(ControlRequest):
    review: Annotated[ReviewConclusion, BeforeValidator(_review_from_json)]


class Recorded(BaseModel):
    status: Literal["recorded"] = "recorded"
    idempotent_replay: bool


class CancelReport(RecoveryReport):
    cleanup_state: CancelState


class Evidence(BaseModel):
    run_id: str
    ref: str
    sha256: str
    size_bytes: int
    text: str


@asynccontextmanager
async def _control_store(request: Request, run_id: str) -> AsyncIterator[WorkflowStore]:
    home: Path = request.app.state.home
    path = home / "state.sqlite3"
    if not await to_thread(path.is_file):
        raise HTTPException(404, "run_not_found")
    # Core initializes the database. Control requests open separate writer connections.
    async with aiosqlite.connect(path.as_uri() + "?mode=rw", uri=True, isolation_level=None) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA foreign_keys=ON")
        await db.execute("PRAGMA synchronous=FULL")
        store = WorkflowStore(db)
        await _run_row(store, run_id, request)
        try:
            yield store
        except RunError as exc:
            if str(exc) in {"stale_owner_epoch", "cancel_request_key_conflict"}:
                raise HTTPException(409, str(exc)) from None
            raise


async def _reject_ticket(
    store: WorkflowStore, run_id: str, approval_hash: str, body: ApprovalDecision
) -> ApprovalTicket | None:
    """Decide rejection inside the caller's audit transaction."""
    stamp = store.clock().astimezone(UTC).isoformat(timespec="microseconds")
    row = await store._one(
        """UPDATE approval_tickets SET status='rejected', decided_at=?
        WHERE approval_hash=? AND run_id=? AND status='pending' AND plan_ref=?
          AND action_hash=? AND expires_at>? RETURNING *""",
        (stamp, approval_hash, run_id, body.plan_ref, body.action_hash, stamp),
    )
    if row is not None:
        return ApprovalTicket(**dict(row))
    await store.db.execute(
        """UPDATE approval_tickets SET status='stale', decided_at=?
        WHERE approval_hash=? AND run_id=? AND status IN ('pending','approved')
          AND (plan_ref<>? OR action_hash<>? OR expires_at<=?)""",
        (stamp, approval_hash, run_id, body.plan_ref, body.action_hash, stamp),
    )
    return None


async def _approval_error(store: WorkflowStore, run_id: str, approval_hash: str) -> str:
    existing = await store._one(
        "SELECT 1 FROM approval_tickets WHERE approval_hash=? AND run_id=?",
        (approval_hash, run_id),
    )
    return "unknown_approval" if existing is None else "stale_approval"


@router.post("/approvals/{approval_hash}")
async def decide_approval(
    run_id: str, approval_hash: str, body: ApprovalDecision, request: Request
) -> ApprovalTicket:
    async with _control_store(request, run_id) as store:
        ticket = None
        if body.decision == "approve":
            try:
                ticket = await approve_ticket(
                    store, run_id, approval_hash, body.plan_ref, body.action_hash
                )
            except RunError as exc:
                if str(exc) != "stale_approval":
                    raise
        refs: dict[str, object] = {"approval_hash": approval_hash, **body.model_dump()}
        error = None
        async with transaction(store.db):
            await store._check_owner(run_id)
            if body.decision == "reject":
                ticket = await _reject_ticket(store, run_id, approval_hash, body)
            if ticket is None:
                error = await _approval_error(store, run_id, approval_hash)
                refs["error_code"] = error
            await store._append_event(
                run_id,
                "control",
                None,
                "approval_decision",
                ticket.status if ticket else "conflict",
                refs,
            )
        if ticket is None:
            raise HTTPException(409, error)
        return ticket


async def _keyed_event(
    store: WorkflowStore, run_id: str, event_type: str, request_key: str
) -> aiosqlite.Row | None:
    return await store._one(
        """SELECT json_extract(refs,'$.report') AS report FROM workflow_events
        WHERE run_id=? AND stage='control' AND type=? AND json_extract(refs,'$.request_key')=?
        LIMIT 1""",
        (run_id, event_type, request_key),
    )


async def _record_once(
    request: Request,
    run_id: str,
    event_type: str,
    request_key: str,
    refs: Mapping[str, object],
) -> Recorded:
    async with _control_store(request, run_id) as store, transaction(store.db):
        if await _keyed_event(store, run_id, event_type, request_key) is not None:
            return Recorded(idempotent_replay=True)
        await store._check_owner(run_id)
        await store._append_event(
            run_id, "control", None, event_type, "recorded", {**refs, "request_key": request_key}
        )
        return Recorded(idempotent_replay=False)


def _recovery_lock(request: Request, run_id: str) -> Lock:
    locks: WeakValueDictionary[str, Lock] = request.app.state.recovery_locks
    return locks.setdefault(run_id, Lock())


@router.post("/cancel")
async def cancel_run(run_id: str, body: ControlRequest, request: Request) -> CancelReport:
    cleanup: Cleanup | None = request.app.state.cleanup
    async with _recovery_lock(request, run_id), _control_store(request, run_id) as store:
        report = await request_cancel(store, run_id, body.request_key, cleanup=cleanup)
        cancel = await get_cancel_request(store, run_id)
        assert cancel is not None  # request_cancel recorded it before running cleanup.
        return CancelReport(**report.model_dump(), cleanup_state=cancel.state)


@router.post("/pause")
async def pause_run(run_id: str, body: ControlRequest, request: Request) -> Recorded:
    return await _record_once(request, run_id, "pause_requested", body.request_key, {})


@router.post("/resume")
async def resume_run(run_id: str, body: ControlRequest, request: Request) -> Recorded:
    return await _record_once(request, run_id, "resume_requested", body.request_key, {})


@router.post("/reconcile")
async def reconcile_run(run_id: str, body: ControlRequest, request: Request) -> RecoveryReport:
    cleanup: Cleanup | None = request.app.state.cleanup
    inspect_side_effect: Inspector | None = request.app.state.inspect_side_effect
    async with _recovery_lock(request, run_id), _control_store(request, run_id) as store:
        prior = await _keyed_event(store, run_id, "reconcile_completed", body.request_key)
        if prior is not None:
            return RecoveryReport.model_validate_json(prior["report"])
        report = await reconcile_on_startup(
            store, run_id, inspect_side_effect=inspect_side_effect, cleanup=cleanup
        )
        await store.append_event(
            run_id,
            "control",
            None,
            "reconcile_completed",
            "done",
            {"request_key": body.request_key, "report": report.model_dump(mode="json")},
        )
        return report


@router.get("/evidence/{ref:path}")
async def read_evidence(run_id: str, ref: str, request: Request) -> Evidence:
    if not _SHA.fullmatch(ref):
        raise HTTPException(400, "bad_reference")
    folder: Path = request.app.state.artifacts_dir
    async with _read_store(request) as store:
        await _run_row(store, run_id, request)
        if not await _artifact_linked(store, folder, run_id, ref):
            raise HTTPException(404, "artifact_not_found")
    text = await _read_artifact(folder, ref, failure="artifact_not_found")
    return Evidence(run_id=run_id, ref=ref, sha256=ref, size_bytes=len(text.encode()), text=text)


@router.post("/reviews")
async def record_review(run_id: str, body: ReviewRequest, request: Request) -> Recorded:
    return await _record_once(
        request,
        run_id,
        "review_conclusion",
        body.request_key,
        {"review": body.review.model_dump(mode="json")},
    )
