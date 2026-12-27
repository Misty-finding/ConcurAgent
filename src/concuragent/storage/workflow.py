"""Persistence contracts for migration 012, independent of the legacy Journal."""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import uuid4

import aiosqlite

from concuragent.contracts.run import RunError
from concuragent.storage.db import transaction
from concuragent.storage.recovery import RunLease, utc_now, verify_owner_epoch

type TaskStatus = Literal["pending", "running", "done", "failed", "cancelled"]
type AttemptOutcome = Literal["done", "failed", "cancelled", "unknown"]
type AttemptStatus = Literal["running", AttemptOutcome]
type OperationKind = Literal[
    "app_launch", "fixture_reset", "worker_trial", "cleanup", "build", "environment_bootstrap"
]
type OperationState = Literal["pending", "running", "done", "failed", "unknown", "cleanup_pending"]
type _Params = tuple[str | int | None, ...]

_TASK_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    "pending": frozenset({"running", "cancelled"}),
    "running": frozenset({"done", "failed", "cancelled"}),
    "failed": frozenset({"running"}),
    "done": frozenset(),
    "cancelled": frozenset(),
}


_OPERATION_TRANSITIONS: dict[OperationState, frozenset[OperationState]] = {
    "pending": frozenset({"running", "done", "failed", "unknown", "cleanup_pending"}),
    "running": frozenset({"done", "failed", "unknown", "cleanup_pending"}),
    "cleanup_pending": frozenset({"done", "failed", "unknown"}),
    "unknown": frozenset({"cleanup_pending", "done", "failed"}),
    "done": frozenset(),
    "failed": frozenset(),
}


@dataclass(frozen=True, slots=True)
class Task:
    run_id: str
    task_id: str
    kind: str
    unit_path: str
    stage: str
    status: TaskStatus
    checkpoint_ref: str | None
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class TaskAttempt:
    attempt_id: str
    run_id: str
    task_id: str
    attempt_no: int
    status: AttemptStatus
    artifact_ref: str | None
    error_code: str | None
    started_at: str
    finished_at: str | None


@dataclass(frozen=True, slots=True)
class OperationReceipt:
    op_id: str
    run_id: str
    task_id: str
    kind: OperationKind
    input_hash: str
    state: OperationState
    result_ref: str | None
    started_at: str
    finished_at: str | None


@dataclass(frozen=True, slots=True)
class WorkflowEvent:
    run_id: str
    seq: int
    ts: str
    stage: str
    task_id: str
    type: str
    status: str
    refs: str
    elapsed_ms: int


@dataclass(frozen=True, slots=True)
class WorkflowStore:
    """Use a connection from database(); concurrent writers need separate connections."""

    db: aiosqlite.Connection
    lease: RunLease | None = None
    clock: Callable[[], datetime] = utc_now

    async def _check_owner(self, run_id: str) -> None:
        """Check ownership inside the same transaction as the write."""
        lease = self.lease
        if lease is None:
            if await self._one("SELECT 1 FROM run_leases WHERE run_id=?", (run_id,)) is None:
                return
            raise RunError("stale_owner_epoch")
        if run_id != lease.run_id:
            raise RunError("stale_owner_epoch")
        await verify_owner_epoch(self, run_id, lease.owner_id, lease.owner_epoch, now=self.clock())

    async def _one(self, sql: str, params: _Params) -> aiosqlite.Row | None:
        async with self.db.execute(sql, params) as cursor:
            return await cursor.fetchone()

    async def _write_one(self, sql: str, params: _Params) -> aiosqlite.Row:
        (row,) = await self.db.execute_fetchall(sql, params)
        return row

    async def create_task(
        self,
        run_id: str,
        task_id: str,
        kind: str,
        unit_path: str,
        stage: str,
        *,
        checkpoint_ref: str | None = None,
    ) -> Task:
        async with transaction(self.db):
            await self._check_owner(run_id)
            row = await self._write_one(
                """INSERT INTO run_tasks(run_id,task_id,kind,unit_path,stage,checkpoint_ref)
                VALUES(?,?,?,?,?,?) RETURNING *""",
                (run_id, task_id, kind, unit_path, stage, checkpoint_ref),
            )
        return Task(**dict(row))

    async def get_task(self, run_id: str, task_id: str) -> Task | None:
        row = await self._one(
            "SELECT * FROM run_tasks WHERE run_id=? AND task_id=?", (run_id, task_id)
        )
        return None if row is None else Task(**dict(row))

    async def list_tasks(self, run_id: str) -> list[Task]:
        rows = await self.db.execute_fetchall(
            "SELECT * FROM run_tasks WHERE run_id=? ORDER BY task_id", (run_id,)
        )
        return [Task(**dict(row)) for row in rows]

    async def transition_task(
        self, run_id: str, task_id: str, status: TaskStatus, *, checkpoint_ref: str | None = None
    ) -> Task:
        async with transaction(self.db):
            await self._check_owner(run_id)
            task = await self.get_task(run_id, task_id)
            if task is None:
                raise RunError("unknown_task")
            if status not in _TASK_TRANSITIONS[task.status]:
                raise RunError("invalid_task_transition")
            row = await self._write_one(
                """UPDATE run_tasks SET status=?, checkpoint_ref=coalesce(?,checkpoint_ref),
                updated_at=CURRENT_TIMESTAMP WHERE run_id=? AND task_id=? RETURNING *""",
                (status, checkpoint_ref, run_id, task_id),
            )
        return Task(**dict(row))

    async def record_attempt(
        self,
        run_id: str,
        task_id: str,
        attempt_no: int | None = None,
        *,
        attempt_id: str | None = None,
    ) -> TaskAttempt:
        async with transaction(self.db):
            await self._check_owner(run_id)
            row = await self._write_one(
                """INSERT INTO task_attempts(attempt_id,run_id,task_id,attempt_no)
                SELECT ?,?,?,coalesce(?,max(attempt_no)+1,1)
                FROM task_attempts WHERE run_id=? AND task_id=? RETURNING *""",
                (
                    attempt_id if attempt_id is not None else uuid4().hex,
                    run_id,
                    task_id,
                    attempt_no,
                    run_id,
                    task_id,
                ),
            )
        return TaskAttempt(**dict(row))

    async def finish_attempt(
        self,
        attempt_id: str,
        status: AttemptOutcome,
        *,
        artifact_ref: str | None = None,
        error_code: str | None = None,
    ) -> TaskAttempt:
        async with transaction(self.db):
            attempt = await self._one(
                "SELECT run_id FROM task_attempts WHERE attempt_id=?", (attempt_id,)
            )
            if attempt is None:
                raise RunError("attempt_not_running")
            await self._check_owner(attempt["run_id"])
            row = await self._one(
                """UPDATE task_attempts SET status=?, artifact_ref=?, error_code=?,
                finished_at=CURRENT_TIMESTAMP WHERE attempt_id=? AND status='running' RETURNING *""",
                (status, artifact_ref, error_code, attempt_id),
            )
            if row is None:
                raise RunError("attempt_not_running")
        return TaskAttempt(**dict(row))

    async def record_operation(
        self,
        run_id: str,
        task_id: str | None,
        kind: OperationKind,
        input_hash: str,
        *,
        op_id: str | None = None,
    ) -> OperationReceipt:
        """Return the original receipt on replay, including its current state."""
        key = (run_id, task_id or "", kind, input_hash)
        async with transaction(self.db):
            await self._check_owner(run_id)
            row = await self._one(
                """SELECT * FROM operation_receipts
                WHERE run_id=? AND task_id=? AND kind=? AND input_hash=?""",
                key,
            )
            if row is None:
                identifier = op_id if op_id is not None else uuid4().hex
                row = await self._write_one(
                    """INSERT INTO operation_receipts(op_id,run_id,task_id,kind,input_hash)
                    VALUES(?,?,?,?,?) RETURNING *""",
                    (identifier, *key),
                )
        return OperationReceipt(**dict(row))

    async def update_operation(
        self, op_id: str, state: OperationState, *, result_ref: str | None = None
    ) -> OperationReceipt:
        """Advance a receipt; updating unknown is an explicit reconciliation decision."""
        async with transaction(self.db):
            current = await self.get_operation(op_id)
            if current is None:
                raise RunError("unknown_operation")
            await self._check_owner(current.run_id)
            return await self._update_operation(current, state, result_ref)

    async def _update_operation(
        self, current: OperationReceipt, state: OperationState, result_ref: str | None = None
    ) -> OperationReceipt:
        if state != current.state and state not in _OPERATION_TRANSITIONS[current.state]:
            raise RunError("invalid_operation_transition")
        row = await self._write_one(
            """UPDATE operation_receipts SET state=?, result_ref=coalesce(?,result_ref),
            finished_at=CASE WHEN ? IN ('done','failed')
                             THEN coalesce(finished_at,CURRENT_TIMESTAMP) ELSE NULL END
            WHERE op_id=? RETURNING *""",
            (state, result_ref, state, current.op_id),
        )
        return OperationReceipt(**dict(row))

    async def get_operation(self, op_id: str) -> OperationReceipt | None:
        row = await self._one("SELECT * FROM operation_receipts WHERE op_id=?", (op_id,))
        return None if row is None else OperationReceipt(**dict(row))

    async def list_operations(
        self, run_id: str, *, state: OperationState | None = None
    ) -> list[OperationReceipt]:
        if state is None:
            rows = await self.db.execute_fetchall(
                "SELECT * FROM operation_receipts WHERE run_id=? ORDER BY started_at,op_id",
                (run_id,),
            )
        else:
            rows = await self.db.execute_fetchall(
                """SELECT * FROM operation_receipts WHERE run_id=? AND state=?
                ORDER BY started_at,op_id""",
                (run_id, state),
            )
        return [OperationReceipt(**dict(row)) for row in rows]

    async def append_event(
        self,
        run_id: str,
        stage: str,
        task_id: str | None,
        event_type: str,
        status: str,
        refs: str | Mapping[str, object] = "{}",
        elapsed_ms: int = 0,
    ) -> WorkflowEvent:
        async with transaction(self.db):
            await self._check_owner(run_id)
            return await self._append_event(
                run_id, stage, task_id, event_type, status, refs, elapsed_ms
            )

    async def admit_stage(
        self, run_id: str, task_id: str, stage: str, status: str, refs: Mapping[str, object]
    ) -> None:
        async with transaction(self.db):
            await self._check_owner(run_id)
            updated = await self.db.execute(
                """UPDATE run_tasks SET stage=?, updated_at=CURRENT_TIMESTAMP
                WHERE run_id=? AND task_id=? AND status='running'""",
                (stage, run_id, task_id),
            )
            if updated.rowcount != 1:
                raise RunError("task_not_running")
            await self._append_event(run_id, stage, task_id, "stage_admittance", status, refs, 0)

    async def _append_event(
        self,
        run_id: str,
        stage: str,
        task_id: str | None,
        event_type: str,
        status: str,
        refs: str | Mapping[str, object],
        elapsed_ms: int = 0,
    ) -> WorkflowEvent:
        refs_text = refs if isinstance(refs, str) else json.dumps(dict(refs), allow_nan=False)
        row = await self._write_one(
            """INSERT INTO workflow_events(run_id,seq,stage,task_id,type,status,refs,elapsed_ms)
            SELECT ?,coalesce(max(seq),0)+1,?,?,?,?,?,?
            FROM workflow_events WHERE run_id=? RETURNING *""",
            (run_id, stage, task_id or "", event_type, status, refs_text, elapsed_ms, run_id),
        )
        return WorkflowEvent(**dict(row))

    async def list_events(
        self, run_id: str, *, after_seq: int = 0, limit: int | None = None
    ) -> list[WorkflowEvent]:
        rows = await self.db.execute_fetchall(
            "SELECT * FROM workflow_events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?",
            (run_id, after_seq, limit if limit is not None else -1),
        )
        return [WorkflowEvent(**dict(row)) for row in rows]

    async def get_schema_version(self, run_id: str) -> int:
        row = await self._one(
            """SELECT coalesce(m.schema_version,1) AS schema_version
            FROM runs r LEFT JOIN workflow_schema_meta m ON m.run_id=r.id WHERE r.id=?""",
            (run_id,),
        )
        if row is None:
            raise RunError("unknown_run")
        return int(row["schema_version"])

    async def set_schema_version(self, run_id: str, version: int) -> None:
        if type(version) is not int or version < 1:
            raise RunError("invalid_schema_version")
        async with transaction(self.db):
            await self._check_owner(run_id)
            row = await self._one(
                """INSERT INTO workflow_schema_meta(run_id,schema_version)
                SELECT id,? FROM runs WHERE id=?
                ON CONFLICT(run_id) DO UPDATE SET schema_version=excluded.schema_version
                RETURNING schema_version""",
                (version, run_id),
            )
            if row is None:
                raise RunError("unknown_run")
