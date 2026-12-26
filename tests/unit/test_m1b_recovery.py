import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from concuragent.contracts.run import RunError
from concuragent.storage.db import database
from concuragent.storage.journal import Journal
from concuragent.storage.recovery import (
    approve_ticket,
    claim_lease,
    consume_approval_ticket,
    create_approval_ticket,
    get_cancel_request,
    record_cancel_request,
    update_cancel_state,
    verify_owner_epoch,
)
from concuragent.storage.workflow import OperationKind, OperationReceipt, WorkflowStore
from concuragent.workflow.recovery import (
    CleanupState,
    operation_replay_guard,
    reconcile_on_startup,
    request_cancel,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)
TTL = timedelta(seconds=30)


class ProcessLost(BaseException):
    pass


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[WorkflowStore]:
    async with database(tmp_path) as db:
        for run_id in ("run", "other"):
            await Journal(db, run_id).create(tmp_path, "{}", "{}", 0, 0)
            await WorkflowStore(db).create_task(run_id, "task", "entry", ".", "run")
        yield WorkflowStore(db)


@pytest.mark.parametrize(
    ("kind", "proof"),
    [
        ("environment_bootstrap", False),
        ("build", True),
        ("app_launch", False),
        ("fixture_reset", False),
        ("worker_trial", False),
        ("cleanup", False),
    ],
)
async def test_crash_after_side_effect(
    store: WorkflowStore, tmp_path: Path, kind: OperationKind, proof: bool
) -> None:
    effects: list[str] = []
    inspections: list[str] = []
    attempt = await store.record_attempt("run", "task")
    unrelated = await store.record_attempt("other", "task")
    completed = await store.record_operation("run", None, "build", "completed")
    await store.update_operation(completed.op_id, "done")
    with pytest.raises(ProcessLost):
        decision = await operation_replay_guard(store, "run", "task", kind, "input")
        assert decision.action == "execute"
        await store.update_operation(decision.op_id, "running")
        effects.append(kind)
        raise ProcessLost

    def inspect(receipt: OperationReceipt) -> bool:
        inspections.append(receipt.op_id)
        return proof

    def cleanup(receipt: OperationReceipt) -> CleanupState:
        pytest.fail(f"Ambiguous original {receipt.kind} must not repeat")

    async with database(tmp_path) as db:
        restarted = WorkflowStore(db)
        first = await reconcile_on_startup(
            restarted, "run", now=NOW, inspect_side_effect=inspect, cleanup=cleanup
        )
        replay = await operation_replay_guard(restarted, "run", "task", kind, "input")
        await reconcile_on_startup(restarted, "run", inspect_side_effect=inspect, cleanup=cleanup)
        assert first.skipped_done == (completed.op_id,)
        assert replay.action == ("skip" if proof else "needs_reconcile")
        assert first.recovered_ops == ((decision.op_id,) if proof else ())
        assert first.unknown_ops == (() if proof else (decision.op_id,))
        assert inspections == [decision.op_id]
        assert effects == [kind]
        events = await restarted.list_events("run")
        assert ("attempt_recovered", "unknown", attempt.attempt_id) in {
            (event.type, event.status, json.loads(event.refs).get("attempt_id")) for event in events
        }
        rows = await db.execute_fetchall(
            "SELECT attempt_id,status,error_code FROM task_attempts ORDER BY run_id DESC"
        )
        assert [tuple(row) for row in rows] == [
            (attempt.attempt_id, "unknown", "process_restart"),
            (unrelated.attempt_id, "running", None),
        ]


async def test_cleanup_dispatch_survives_another_restart(
    store: WorkflowStore, tmp_path: Path
) -> None:
    op = await store.record_operation("run", "task", "cleanup", "owner")
    await store.update_operation(op.op_id, "cleanup_pending")
    calls: list[str] = []

    async def lose_process(receipt: OperationReceipt) -> CleanupState:
        calls.append(receipt.op_id)
        raise ProcessLost

    with pytest.raises(ProcessLost):
        await reconcile_on_startup(store, "run", cleanup=lose_process)
    async with database(tmp_path) as db:
        result = await reconcile_on_startup(WorkflowStore(db), "run", cleanup=lose_process)
    assert calls == [op.op_id]
    assert [(item.op_id, item.state) for item in result.cleanup_results] == [
        (op.op_id, "cleanup_pending")
    ]


@pytest.mark.parametrize("state", ["done", "cleanup_pending", "failed"])
async def test_cancel_replays_original_cleanup(store: WorkflowStore, state: CleanupState) -> None:
    called: list[str] = []

    def cleanup(receipt: OperationReceipt) -> CleanupState:
        called.append(receipt.op_id)
        return state

    first = await request_cancel(store, "run", "key", cleanup=cleanup)
    duplicate = await request_cancel(store, "run", "key", cleanup=cleanup)
    await reconcile_on_startup(store, "run", cleanup=cleanup)
    cancel = await get_cancel_request(store, "run")
    assert cancel is not None
    assert called == [cancel.cleanup_op_id]
    assert first.cleanup_results == duplicate.cleanup_results
    assert first.cleanup_results[0].state == state
    assert cancel.state == ("done" if state == "done" else "cleanup_pending")
    with pytest.raises(RunError, match="cancel_request_key_conflict"):
        await request_cancel(store, "other", "key", cleanup=cleanup)


async def test_epoch_fences_writes_after_expiration_and_takeover(store: WorkflowStore) -> None:
    clock = NOW
    lease = await claim_lease(store, "run", "old", lease_until=NOW + TTL, now=NOW)
    old = WorkflowStore(store.db, lease=lease, clock=lambda: clock)
    op = await old.record_operation("run", "task", "build", "hash")
    assert lease.owner_epoch == 1
    replacement = await claim_lease(store, "run", "new", lease_until=NOW + TTL, now=NOW)
    clock = NOW
    assert replacement.owner_epoch == 2
    await verify_owner_epoch(store, "run", "new", 2, now=clock)
    with pytest.raises(RunError, match="stale_owner_epoch"):
        await old.append_event("run", "build", "task", "stale", "running")
    with pytest.raises(RunError, match="stale_owner_epoch"):
        await old.append_event("other", "build", "task", "wrong-run", "running")
    with pytest.raises(RunError, match="stale_owner_epoch"):
        await store.update_operation(op.op_id, "running")
    current = WorkflowStore(store.db, lease=replacement, clock=lambda: clock)
    assert (await current.update_operation(op.op_id, "running")).state == "running"


@pytest.mark.parametrize("drift", ["plan_ref", "action_hash", "expires_at", "consumed"])
async def test_stale_approval_is_rejected(store: WorkflowStore, drift: str) -> None:
    await create_approval_ticket(store, "run", "ticket", "plan", "action", NOW + TTL, now=NOW)
    await approve_ticket(store, "run", "ticket", "plan", "action", now=NOW)
    if drift == "consumed":
        consumed = await consume_approval_ticket(store, "run", "ticket", "plan", "action", now=NOW)
        assert consumed.status == "consumed"
    with pytest.raises(RunError, match="stale_approval"):
        await consume_approval_ticket(
            store,
            "run",
            "ticket",
            "new-plan" if drift == "plan_ref" else "plan",
            "new-action" if drift == "action_hash" else "action",
            now=NOW + TTL if drift == "expires_at" else NOW,
        )
    (row,) = await store.db.execute_fetchall("SELECT status FROM approval_tickets")
    assert row["status"] == ("consumed" if drift == "consumed" else "stale")


@pytest.mark.parametrize("state", ["done", "failed"])
async def test_terminal_receipt_cannot_rewind(store: WorkflowStore, state) -> None:
    op = await store.record_operation("run", "task", "build", "input")
    final = await store.update_operation(op.op_id, state)
    assert final.finished_at is not None
    assert await store.update_operation(op.op_id, state) == final
    for forbidden in ("pending", "running", "unknown", "cleanup_pending"):
        with pytest.raises(RunError, match="invalid_operation_transition"):
            await store.update_operation(op.op_id, forbidden)
    assert await store.get_operation(op.op_id) == final


async def test_recovery_input_validation(store: WorkflowStore) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        await claim_lease(store, "run", "owner", lease_until=datetime(2026, 1, 1), now=NOW)
    with pytest.raises(RunError, match="invalid_lease"):
        await claim_lease(store, "run", "", lease_until=NOW + TTL, now=NOW)
    with pytest.raises(RunError, match="invalid_lease"):
        await claim_lease(store, "run", "owner", lease_until=NOW, now=NOW)

    with pytest.raises(RunError, match="stale_approval"):
        await create_approval_ticket(store, "run", "expired", "p", "a", NOW, now=NOW)
    await create_approval_ticket(store, "run", "duplicate", "p", "a", NOW + TTL, now=NOW)
    with pytest.raises(RunError, match="stale_approval"):
        await create_approval_ticket(store, "run", "duplicate", "p", "a", NOW + TTL, now=NOW)

    lease = await claim_lease(store, "run", "owner", lease_until=NOW + TTL, now=NOW)
    with pytest.raises(RunError, match="stale_owner_epoch"):
        await verify_owner_epoch(store, "run", "other", lease.owner_epoch, now=NOW)


async def test_cancel_validation_and_cleanup_error(store: WorkflowStore) -> None:
    with pytest.raises(RunError, match="unknown_cancel_request"):
        await update_cancel_state(store, "run", "done")
    await record_cancel_request(store, "run", "original")
    with pytest.raises(RunError, match="cancel_request_key_conflict"):
        await record_cancel_request(store, "run", "different")
    build = await store.record_operation("run", "task", "build", "not-cleanup")
    with pytest.raises(RunError, match="invalid_cancel_cleanup"):
        await update_cancel_state(store, "run", "cleaning", cleanup_op_id=build.op_id)
    cleanup_op = await store.record_operation("run", "task", "cleanup", "error")
    await store.update_operation(cleanup_op.op_id, "cleanup_pending")
    await update_cancel_state(store, "run", "cleaning", cleanup_op_id=cleanup_op.op_id)

    async def fail_cleanup(receipt: OperationReceipt) -> CleanupState:
        raise RuntimeError(receipt.op_id)

    result = await reconcile_on_startup(store, "run", cleanup=fail_cleanup)
    assert result.cleanup_results[0].state == "cleanup_pending"
