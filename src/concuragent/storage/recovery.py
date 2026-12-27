"""Transactional leases, approval tickets and cancellation records for M1b."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

from concuragent.contracts.run import RunError
from concuragent.storage.db import transaction

if TYPE_CHECKING:
    from concuragent.storage.workflow import WorkflowStore

type ApprovalState = Literal["pending", "approved", "rejected", "stale", "consumed"]
type CancelState = Literal["requested", "cleaning", "done", "cleanup_pending"]


@dataclass(frozen=True, slots=True)
class RunLease:
    run_id: str
    owner_id: str
    owner_epoch: int
    lease_until: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class ApprovalTicket:
    approval_hash: str
    run_id: str
    plan_ref: str
    action_hash: str
    status: ApprovalState
    expires_at: str
    created_at: str
    decided_at: str | None


@dataclass(frozen=True, slots=True)
class CancelRequest:
    run_id: str
    request_key: str
    state: CancelState
    cleanup_op_id: str | None
    created_at: str
    updated_at: str


def utc_now() -> datetime:
    return datetime.now(UTC)


def _timestamp(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("recovery timestamps must be timezone-aware")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


async def claim_lease(
    store: WorkflowStore,
    run_id: str,
    owner_id: str,
    *,
    lease_until: datetime,
    now: datetime | None = None,
    expected_epoch: int | None = None,
) -> RunLease:
    """Allocate a new epoch and fence the previous owner, if any."""
    until = _timestamp(lease_until)
    async with transaction(store.db):
        stamp = _timestamp(now or store.clock())
        if not owner_id or until <= stamp:
            raise RunError("invalid_lease")
        if expected_epoch is not None:
            current = await store._one(
                "SELECT owner_epoch FROM run_leases WHERE run_id=?", (run_id,)
            )
            if (current["owner_epoch"] if current else 0) != expected_epoch:
                raise RunError("lease_busy")
        row = await store._one(
            """INSERT INTO run_leases(run_id,owner_id,owner_epoch,lease_until,updated_at)
            VALUES(?,?,1,?,?)
            ON CONFLICT(run_id) DO UPDATE SET owner_id=excluded.owner_id,
                owner_epoch=run_leases.owner_epoch+1, lease_until=excluded.lease_until,
                updated_at=excluded.updated_at
            RETURNING *""",
            (run_id, owner_id, until, stamp),
        )
        if row is None:
            raise RunError("lease_busy")
        return RunLease(**dict(row))


async def verify_owner_epoch(
    store: WorkflowStore,
    run_id: str,
    owner_id: str,
    owner_epoch: int,
    *,
    now: datetime | None = None,
) -> None:
    row = await store._one(
        """SELECT 1 FROM run_leases WHERE run_id=? AND owner_id=? AND owner_epoch=?
        AND lease_until>?""",
        (run_id, owner_id, owner_epoch, _timestamp(now or store.clock())),
    )
    if row is None:
        raise RunError("stale_owner_epoch")


async def create_approval_ticket(
    store: WorkflowStore,
    run_id: str,
    approval_hash: str,
    plan_ref: str,
    action_hash: str,
    expires_at: datetime,
    *,
    now: datetime | None = None,
) -> ApprovalTicket:
    async with transaction(store.db):
        await store._check_owner(run_id)
        stamp, expiry = _timestamp(now or store.clock()), _timestamp(expires_at)
        if expiry <= stamp:
            raise RunError("stale_approval")
        row = await store._one(
            """INSERT INTO approval_tickets(
                approval_hash,run_id,plan_ref,action_hash,status,expires_at,created_at
            ) VALUES(?,?,?,?,'pending',?,?) ON CONFLICT(approval_hash) DO NOTHING RETURNING *""",
            (approval_hash, run_id, plan_ref, action_hash, expiry, stamp),
        )
        if row is None:
            raise RunError("stale_approval")
        return ApprovalTicket(**dict(row))


async def _decide_ticket(
    store: WorkflowStore,
    run_id: str,
    approval_hash: str,
    plan_ref: str,
    action_hash: str,
    status: Literal["approved", "consumed"],
    now: datetime | None,
) -> ApprovalTicket:
    expected = "pending" if status == "approved" else "approved"
    async with transaction(store.db):
        await store._check_owner(run_id)
        stamp = _timestamp(now or store.clock())
        row = await store._one(
            """UPDATE approval_tickets SET status=?, decided_at=?
            WHERE approval_hash=? AND run_id=? AND status=? AND plan_ref=?
                AND action_hash=? AND expires_at>? RETURNING *""",
            (status, stamp, approval_hash, run_id, expected, plan_ref, action_hash, stamp),
        )
        if row is not None:
            return ApprovalTicket(**dict(row))
        # Commit invalidation before raising. Never erase consumed or rejected evidence.
        await store.db.execute(
            """UPDATE approval_tickets SET status='stale', decided_at=?
            WHERE approval_hash=? AND run_id=? AND status IN ('pending','approved')
                AND (plan_ref<>? OR action_hash<>? OR expires_at<=?)""",
            (stamp, approval_hash, run_id, plan_ref, action_hash, stamp),
        )
    raise RunError("stale_approval")


async def approve_ticket(
    store: WorkflowStore,
    run_id: str,
    approval_hash: str,
    plan_ref: str,
    action_hash: str,
    *,
    now: datetime | None = None,
) -> ApprovalTicket:
    return await _decide_ticket(
        store, run_id, approval_hash, plan_ref, action_hash, "approved", now
    )


async def consume_approval_ticket(
    store: WorkflowStore,
    run_id: str,
    approval_hash: str,
    plan_ref: str,
    action_hash: str,
    *,
    now: datetime | None = None,
) -> ApprovalTicket:
    return await _decide_ticket(
        store, run_id, approval_hash, plan_ref, action_hash, "consumed", now
    )


async def get_cancel_request(store: WorkflowStore, run_id: str) -> CancelRequest | None:
    row = await store._one("SELECT * FROM cancel_requests WHERE run_id=?", (run_id,))
    return None if row is None else CancelRequest(**dict(row))


async def record_cancel_request(
    store: WorkflowStore, run_id: str, request_key: str
) -> CancelRequest:
    async with transaction(store.db):
        await store._check_owner(run_id)
        row = await store._one("SELECT * FROM cancel_requests WHERE request_key=?", (request_key,))
        if row is not None and row["run_id"] != run_id:
            raise RunError("cancel_request_key_conflict")
        existing = await get_cancel_request(store, run_id)
        if existing is not None:
            if existing.request_key != request_key:
                raise RunError("cancel_request_key_conflict")
            return existing
        stamp = _timestamp(store.clock())
        row = await store._write_one(
            """INSERT INTO cancel_requests(run_id,request_key,state,created_at,updated_at)
            VALUES(?,?,'requested',?,?) RETURNING *""",
            (run_id, request_key, stamp, stamp),
        )
        await store._append_event(run_id, "recovery", None, "cancel_requested", "requested", {})
        return CancelRequest(**dict(row))


async def update_cancel_state(
    store: WorkflowStore, run_id: str, state: CancelState, *, cleanup_op_id: str | None = None
) -> CancelRequest:
    async with transaction(store.db):
        await store._check_owner(run_id)
        current = await get_cancel_request(store, run_id)
        if current is None:
            raise RunError("unknown_cancel_request")
        if current.state == "done":
            return current
        if cleanup_op_id is not None:
            op = await store.get_operation(cleanup_op_id)
            if op is None or op.run_id != run_id or op.kind != "cleanup":
                raise RunError("invalid_cancel_cleanup")
        op_id = current.cleanup_op_id or cleanup_op_id
        if op_id == current.cleanup_op_id and (
            state == current.state or (current.state == "cleanup_pending" and state == "cleaning")
        ):
            return current
        row = await store._write_one(
            """UPDATE cancel_requests SET state=?, cleanup_op_id=?, updated_at=?
            WHERE run_id=? RETURNING *""",
            (state, op_id, _timestamp(store.clock()), run_id),
        )
        await store._append_event(run_id, "recovery", None, "cancel_state", state, {"op_id": op_id})
        return CancelRequest(**dict(row))
