"""Local workflow ownership and ledger-only restart recovery."""

from asyncio import to_thread
from collections.abc import AsyncIterator
from contextlib import ExitStack, asynccontextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from concuragent.contracts.frame import Frame
from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest
from concuragent.storage.db import database, transaction
from concuragent.storage.lock import writer
from concuragent.storage.recovery import claim_lease
from concuragent.storage.workflow import WorkflowStore

from .recovery import reconcile_on_startup

ADMITTED_CURSOR = "M1A_ADMITTED"
_LOCAL = "local-workflow:"
_OWNER_RACES = {"run_busy", "lease_busy", "stale_owner_epoch"}
_ADMISSIONS = """SELECT r.id, r.frame, lease.owner_epoch FROM runs r
JOIN workflow_schema_meta meta ON meta.run_id=r.id
LEFT JOIN run_leases lease ON lease.run_id=r.id
WHERE r.root=? AND r.status='running' AND meta.schema_version=1
AND (lease.run_id IS NULL OR lease.owner_id GLOB ?)
AND CASE WHEN json_valid(r.plan) THEN
  json_extract(r.plan,'$.workflow')='single-entry-m1a' AND (
    r.cursor=? OR (
      r.cursor='R01' AND lease.run_id IS NULL
      AND json_type(r.plan,'$.browser_start_request')='text'
      AND EXISTS (
        SELECT 1 FROM approval_tickets t JOIN workflow_events e ON e.run_id=t.run_id
        WHERE t.run_id=r.id AND t.status='consumed'
        AND t.approval_hash=json_extract(r.plan,'$.browser_approval_id')
        AND e.stage='approval' AND e.type='managed_workflow_admitted' AND e.status='consumed'
        AND json_extract(e.refs,'$.plan_digest')=t.plan_ref
        AND json_extract(e.refs,'$.action')='execute_m1a'
      )
    )
  )
END
AND NOT EXISTS (SELECT 1 FROM agent_runs a WHERE a.run_id=r.id)
AND NOT EXISTS (SELECT 1 FROM run_tasks t WHERE t.run_id=r.id)
AND NOT EXISTS (SELECT 1 FROM task_attempts a WHERE a.run_id=r.id)
AND NOT EXISTS (SELECT 1 FROM operation_receipts op WHERE op.run_id=r.id)
AND NOT EXISTS (SELECT 1 FROM cancel_requests c WHERE c.run_id=r.id)"""
_CANDIDATES = """SELECT r.id, lease.owner_epoch FROM runs r
JOIN workflow_schema_meta meta ON meta.run_id=r.id
JOIN run_leases lease ON lease.run_id=r.id
WHERE r.root=? AND r.status='running' AND meta.schema_version=1 AND lease.owner_id GLOB ?
AND NOT EXISTS (SELECT 1 FROM agent_runs a WHERE a.run_id=r.id)
AND (
  EXISTS (SELECT 1 FROM task_attempts a WHERE a.run_id=r.id AND a.status='running')
  OR EXISTS (SELECT 1 FROM operation_receipts op WHERE op.run_id=r.id AND op.state='running')
  OR EXISTS (SELECT 1 FROM cancel_requests c WHERE c.run_id=r.id
             AND c.state IN ('requested','cleaning'))
)"""


def _lock_dir(home: Path, run_id: str) -> Path:
    return home / "service" / "workflow-owners" / digest(run_id.encode())


async def _claim(store: WorkflowStore, run_id: str, epoch: int, ttl: timedelta) -> WorkflowStore:
    now = store.clock()
    lease = await claim_lease(
        store,
        run_id,
        f"{_LOCAL}{uuid4().hex}",
        lease_until=now + ttl,
        now=now,
        expected_epoch=epoch,
    )
    return replace(store, lease=lease)


@asynccontextmanager
async def local_workflow_owner(
    home: Path, run_id: str, *, ttl: timedelta
) -> AsyncIterator[WorkflowStore]:
    """Own a new local workflow through its last write and external operation.

    Use only the yielded store for writes, and quiesce spawned work before leaving the context.
    Lease expiry alone cannot prove a worker has stopped, so the lock is held independently.
    """
    folder = _lock_dir(home, run_id)
    await to_thread(folder.mkdir, mode=0o700, parents=True, exist_ok=True)
    with writer(folder):
        async with database(home) as db:
            store = WorkflowStore(db)
            row = await store._one(
                """SELECT 1 FROM workflow_schema_meta m
                WHERE m.run_id=? AND m.schema_version=1
                AND NOT EXISTS (SELECT 1 FROM agent_runs a WHERE a.run_id=m.run_id)""",
                (run_id,),
            )
            if row is None:
                raise RunError("workflow_owner_unproven")
            yield await _claim(store, run_id, 0, ttl)


async def _recover_admissions(store: WorkflowStore, home: Path, root: Path) -> None:
    # The explicit cursor predates worker dispatch. Older browser admissions used
    # R01, but their committed approval audit and no lease prove they never handed off.
    params = (str(root), _LOCAL + "*", ADMITTED_CURSOR)
    for candidate in await store.db.execute_fetchall(_ADMISSIONS + " ORDER BY r.id", params):
        run_id, epoch = candidate["id"], candidate["owner_epoch"]
        folder = _lock_dir(home, run_id)
        try:
            with ExitStack() as locks:
                if await to_thread((folder / "writer.lock").is_file):
                    locks.enter_context(writer(folder))
                elif epoch is not None:
                    # Never fence a leased worker without its existing OS lock.
                    continue
                current = await store._one(
                    _ADMISSIONS + " AND r.id=? AND lease.owner_epoch IS ?", (*params, run_id, epoch)
                )
                if current is None:
                    continue
                try:
                    frame = Frame.model_validate_json(current["frame"])
                except ValidationError:
                    continue
                owned = (
                    store
                    if epoch is None
                    else await _claim(store, run_id, epoch, timedelta(minutes=5))
                )
                async with transaction(owned.db):
                    if await owned._one(_ADMISSIONS + " AND r.id=?", (*params, run_id)) is None:
                        continue
                    await owned._check_owner(run_id)
                    frame.outcome, frame.error = "failed", "process_restart_before_worker"
                    await owned.db.execute(
                        "UPDATE runs SET status='failed', cursor='END', frame=? WHERE id=?",
                        (frame.model_dump_json(), run_id),
                    )
                    await owned._append_event(
                        run_id,
                        "recovery",
                        None,
                        "workflow_finished",
                        "failed",
                        {"reason": frame.error},
                    )
        except RunError as exc:
            if str(exc) not in _OWNER_RACES:
                raise


async def recover_workflow_runs(home: Path, root: Path) -> None:
    """Recover under the service lock without inspecting or changing the shared lab."""
    if not (home / "state.sqlite3").is_file():
        return
    async with database(home) as db:
        store = WorkflowStore(db)
        await _recover_admissions(store, home, root)
        params = (str(root), _LOCAL + "*")
        for candidate in await db.execute_fetchall(_CANDIDATES + " ORDER BY r.id", params):
            run_id, epoch = candidate["id"], candidate["owner_epoch"]
            folder = _lock_dir(home, run_id)
            # A restored database without its lock files is not proof of ownership.
            if not await to_thread((folder / "writer.lock").is_file):
                continue
            try:
                with writer(folder):
                    current = await store._one(
                        _CANDIDATES + " AND r.id=? AND lease.owner_epoch=?",
                        (*params, run_id, epoch),
                    )
                    if current is not None:
                        fenced = await _claim(store, run_id, epoch, timedelta(minutes=5))
                        await reconcile_on_startup(fenced, run_id)
            except RunError as exc:
                if str(exc) not in _OWNER_RACES:
                    raise
