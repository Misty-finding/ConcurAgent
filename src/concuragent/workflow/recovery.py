"""Reconcile durable receipts without replaying an ambiguous side effect."""

from collections.abc import Awaitable, Callable
from datetime import datetime
from inspect import isawaitable
from typing import Literal

from concuragent.contracts.run import RunError
from concuragent.contracts.workflow import WorkflowModel
from concuragent.storage.db import transaction
from concuragent.storage.recovery import (
    CancelRequest,
    CancelState,
    get_cancel_request,
    record_cancel_request,
    update_cancel_state,
)
from concuragent.storage.workflow import (
    OperationKind,
    OperationReceipt,
    OperationState,
    WorkflowStore,
)

type CleanupState = Literal["done", "failed", "cleanup_pending"]
type _Inspection = bool | Literal["done"] | None
type Inspector = Callable[[OperationReceipt], _Inspection | Awaitable[_Inspection]]
type Cleanup = Callable[[OperationReceipt], CleanupState | Awaitable[CleanupState]]
type ReplayDecision = Literal["execute", "skip", "needs_reconcile"]


class RecoveryAction(WorkflowModel):
    action: ReplayDecision
    op_id: str
    state: OperationState


class CleanupResult(WorkflowModel):
    op_id: str
    state: CleanupState


class RecoveryReport(WorkflowModel):
    run_id: str
    recovered_ops: tuple[str, ...] = ()
    unknown_ops: tuple[str, ...] = ()
    cleanup_results: tuple[CleanupResult, ...] = ()
    skipped_done: tuple[str, ...] = ()


async def operation_replay_guard(
    store: WorkflowStore, run_id: str, task_id: str | None, kind: OperationKind, input_hash: str
) -> RecoveryAction:
    """Classify one receipt. The caller must journal running before invoking its side effect."""
    receipt = await store.record_operation(run_id, task_id, kind, input_hash)
    action: ReplayDecision = "needs_reconcile"
    if receipt.state == "pending":
        action = "execute"
    elif receipt.state == "done":
        action = "skip"
    return RecoveryAction(action=action, op_id=receipt.op_id, state=receipt.state)


async def _interrupt_attempts(store: WorkflowStore, run_id: str, observed_at: str) -> None:
    async with transaction(store.db):
        await store._check_owner(run_id)
        rows = await store.db.execute_fetchall(
            """UPDATE task_attempts SET status='unknown', error_code='process_restart',
                finished_at=CURRENT_TIMESTAMP WHERE run_id=? AND status='running'
                RETURNING task_id,attempt_id""",
            (run_id,),
        )
        for row in rows:
            await store._append_event(
                run_id,
                "recovery",
                row["task_id"],
                "attempt_recovered",
                "unknown",
                {
                    "attempt_id": row["attempt_id"],
                    "error_code": "process_restart",
                    "observed_at": observed_at,
                },
            )


async def _operation_event(
    store: WorkflowStore, op: OperationReceipt, event: str, **refs: object
) -> None:
    await store._append_event(
        op.run_id,
        "recovery",
        op.task_id,
        event,
        op.state,
        {"op_id": op.op_id, "kind": op.kind, **refs},
    )


async def _reconcile_running(
    store: WorkflowStore, op: OperationReceipt, inspect: Inspector | None, observed_at: str
) -> OperationReceipt:
    state: OperationState = "unknown"
    error = None
    if inspect is not None:
        try:
            result = inspect(op)
            proof = await result if isawaitable(result) else result
            if proof is True or proof == "done":
                state = "done"
        except Exception as exc:
            error = type(exc).__name__
    async with transaction(store.db):
        await store._check_owner(op.run_id)
        current = await _current_operation(store, op.op_id)
        if current.state != "running":
            return current
        updated = await store._update_operation(current, state)
        await _operation_event(
            store, updated, "operation_reconciled", observed_at=observed_at, inspect_error=error
        )
        return updated


async def _current_operation(store: WorkflowStore, op_id: str) -> OperationReceipt:
    receipt = await store.get_operation(op_id)
    if receipt is None:
        raise RunError("unknown_operation")
    return receipt


async def _claim_cleanup(
    store: WorkflowStore, op: OperationReceipt, cleanup: Cleanup | None
) -> tuple[OperationReceipt, bool]:
    async with transaction(store.db):
        await store._check_owner(op.run_id)
        current = await _current_operation(store, op.op_id)
        if current.state not in ("pending", "cleanup_pending"):
            return current, False
        if current.state == "pending":
            current = await store._update_operation(current, "cleanup_pending")
        claim = await store._one(
            """SELECT 1 FROM workflow_events
            WHERE run_id=? AND stage='recovery' AND type='cleanup_claimed'
              AND json_extract(refs,'$.op_id')=? LIMIT 1""",
            (op.run_id, op.op_id),
        )
        if cleanup is None or claim is not None:
            await _operation_event(store, current, "cleanup_deferred", dispatched=claim is not None)
            return current, False
        # Commit before invoking the callback. An interrupted dispatch cannot be retried safely.
        await _operation_event(store, current, "cleanup_claimed")
        return current, True


async def _cleanup_one(
    store: WorkflowStore, op: OperationReceipt, cleanup: Cleanup | None
) -> CleanupResult:
    current, claimed = await _claim_cleanup(store, op, cleanup)
    if claimed and cleanup is not None:
        error = None
        try:
            outcome = cleanup(current)
            state = await outcome if isawaitable(outcome) else outcome
        except Exception as exc:
            state, error = "cleanup_pending", type(exc).__name__
        async with transaction(store.db):
            await store._check_owner(op.run_id)
            current = await _current_operation(store, op.op_id)
            if current.state == "cleanup_pending":
                current = await store._update_operation(current, state)
                await _operation_event(store, current, "cleanup_finished", error=error)
    report_state: CleanupState = "cleanup_pending"
    if current.state in ("done", "failed"):
        report_state = current.state
    return CleanupResult(op_id=op.op_id, state=report_state)


async def _recover_cleanups(
    store: WorkflowStore,
    run_id: str,
    cancel: CancelRequest | None,
    cleanup: Cleanup | None,
) -> tuple[CleanupResult, ...]:
    candidates = [
        op
        for op in await store.list_operations(run_id)
        if op.state == "cleanup_pending"
        or (cancel is not None and (op.kind == "cleanup" or op.op_id == cancel.cleanup_op_id))
    ]
    if cancel is not None and not candidates:
        # Stable across repeats, including a crash before linking the new receipt to the request.
        candidates = [await store.record_operation(run_id, None, "cleanup", "cancel:m1b")]
    if cancel is not None and cancel.state != "done":
        cancel = await update_cancel_state(
            store, run_id, "cleaning", cleanup_op_id=candidates[0].op_id
        )
    results = []
    for op in candidates:
        results.append(await _cleanup_one(store, op, cleanup))
    if cancel is not None and cancel.state != "done":
        state: CancelState = (
            "done" if all(result.state == "done" for result in results) else "cleanup_pending"
        )
        await update_cancel_state(store, run_id, state)
    return tuple(results)


async def reconcile_on_startup(
    store: WorkflowStore,
    run_id: str,
    *,
    now: datetime | None = None,
    inspect_side_effect: Inspector | None = None,
    cleanup: Cleanup | None = None,
) -> RecoveryReport:
    """Use after the previous worker is gone or fenced. Inspection must be read-only."""
    observed_at = (now or store.clock()).isoformat()
    await _interrupt_attempts(store, run_id, observed_at)
    recovered, unknown, skipped = [], [], []
    for op in await store.list_operations(run_id):
        if op.state == "done":
            skipped.append(op.op_id)
            await store.append_event(
                run_id, "recovery", op.task_id, "operation_skipped", "done", {"op_id": op.op_id}
            )
        elif op.state == "running":
            current = await _reconcile_running(store, op, inspect_side_effect, observed_at)
            if current.state == "done":
                recovered.append(op.op_id)
            elif current.state == "unknown":
                unknown.append(op.op_id)
        elif op.state == "unknown":
            unknown.append(op.op_id)
            await store.append_event(
                run_id,
                "recovery",
                op.task_id,
                "operation_requires_reconcile",
                "unknown",
                {"op_id": op.op_id, "kind": op.kind},
            )
    cancel = await get_cancel_request(store, run_id)
    results = await _recover_cleanups(store, run_id, cancel, cleanup)
    return RecoveryReport(
        run_id=run_id,
        recovered_ops=tuple(recovered),
        unknown_ops=tuple(unknown),
        cleanup_results=results,
        skipped_done=tuple(skipped),
    )


async def request_cancel(
    store: WorkflowStore, run_id: str, request_key: str, *, cleanup: Cleanup | None = None
) -> RecoveryReport:
    """Record cancellation and settle cleanup receipts for a quiesced or fenced worker."""
    cancel = await record_cancel_request(store, run_id, request_key)
    results = await _recover_cleanups(store, run_id, cancel, cleanup)
    return RecoveryReport(run_id=run_id, cleanup_results=results)
