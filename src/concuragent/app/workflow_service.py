"""Local M1a execution shared by Core and the standalone CLI."""

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from stat import S_ISREG
from typing import Final
from uuid import uuid4

import aiosqlite

from concuragent.contracts.frame import Frame
from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import publish
from concuragent.storage.db import database, transaction
from concuragent.storage.journal import Journal
from concuragent.storage.lab_hold import LabHold, encode_hold
from concuragent.storage.lock import writer
from concuragent.storage.workflow import WorkflowStore
from concuragent.transport.rpc import Data
from concuragent.workflow import M1aDeps, M1aOutcome, M1aRunner
from concuragent.workflow.startup import ADMITTED_CURSOR, local_workflow_owner

WORKFLOW_KIND: Final = "single-entry-m1a"
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
_REQUEST_ID = re.compile(r"[0-9a-f]{32}")
# Both launchers use the same checkout lab, even with different SQLite state directories.
LAB_LOCK = Path(__file__).resolve().parents[3] / ".concuragent" / "m1a-lab"
# The OS lock, rather than this lease's expiry, proves the local worker has stopped.
_LOCAL_OWNER_TTL = timedelta(days=365)
_TERMINAL = {
    "done": "completed",
    "blocked": "failed",
    "failed": "failed",
    "cleanup_pending": "partial",
}
type Admit = Callable[[aiosqlite.Connection], Awaitable[None]]
type PrepareSource = Callable[[], Path]


@dataclass(frozen=True, slots=True)
class WorkflowConfig:
    image_id: str
    class_major: int
    jvm_flags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not IMAGE_ID.fullmatch(self.image_id):
            raise RunError("image_digest_unlocked")


class ManagedWorkflow:
    """One admitted M1a job; only Core can supply its configuration."""

    def __init__(
        self, home: Path, root: Path, config: WorkflowConfig, deps: M1aDeps | None
    ) -> None:
        self.home, self.root, self.config = home, root, config
        self.artifacts = home / "artifacts"
        self.deps = deps
        self.task: asyncio.Task[None] | None = None

    @property
    def active(self) -> bool:
        return self.task is not None and not self.task.done()

    async def start(self, params: Data, *, legacy_busy: bool) -> Data:
        # Called under Core's admission gate, while its service writer is held.
        request = params.get("request_id")
        if params.keys() != {"request_id"} or not isinstance(request, str):
            raise RunError("invalid_workflow_request")
        if not _REQUEST_ID.fullmatch(request):
            raise RunError("invalid_workflow_request")
        previous = await find_request(self.home, self.root, request)
        if previous is not None:
            return {"run_id": previous, "replayed": True}
        if self.active or legacy_busy:
            raise RunError("run_busy")
        return await self.launch(uuid4().hex, request_id=request)

    async def launch(
        self,
        run_id: str,
        *,
        request_id: str | None = None,
        admit: Admit | None = None,
        prepare_source: PrepareSource | None = None,
        config: WorkflowConfig | None = None,
        deps: M1aDeps | None = None,
    ) -> Data:
        """Launch under Core's gate. A browser admission is persisted before dispatch."""
        started = asyncio.get_running_loop().create_future()
        self.task = asyncio.create_task(
            self._drive(
                run_id,
                request_id,
                started,
                admit,
                prepare_source,
                config or self.config,
                deps or self.deps,
            )
        )
        error = await asyncio.shield(started)
        if error is not None:
            raise RunError(error)
        return {"run_id": run_id, "replayed": False}

    async def _drive(
        self,
        run_id: str,
        request: str | None,
        started: asyncio.Future[str | None],
        admit: Admit | None,
        prepare_source: PrepareSource | None,
        config: WorkflowConfig,
        deps: M1aDeps | None,
    ) -> None:
        def runner(store: WorkflowStore) -> M1aRunner:
            return M1aRunner(store) if deps is None else M1aRunner(store, deps)

        try:
            await execute_workflow(
                self.home,
                run_id,
                self.root,
                self.artifacts,
                config,
                runner,
                request_id=request,
                admit=admit,
                prepare_source=prepare_source,
                on_started=lambda: started.set_result(None),
            )
        except Exception as exc:
            if not started.done():
                started.set_result(
                    str(exc) if isinstance(exc, RunError) else "workflow_start_failed"
                )
            else:
                logging.getLogger(__name__).error(
                    "M1a worker could not finalize run %s (%s)", run_id, type(exc).__name__
                )


async def wait_quiescent[T](task: asyncio.Task[T]) -> T:
    """Defer caller cancellation until the protected task has stopped."""
    interrupted = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            interrupted = True
    result = task.result()
    if interrupted:
        raise asyncio.CancelledError
    return result


async def validate_outputs(home: Path, source: Path, artifacts: Path, work: Path) -> None:
    if not await asyncio.to_thread(source.is_dir):
        raise RunError("invalid_source_root")
    if await asyncio.to_thread(
        lambda: any(
            path.resolve().is_relative_to(source)
            for path in (home, home / "service", artifacts, work, LAB_LOCK)
        )
    ):
        raise RunError("outputs_inside_source")


async def find_request(home: Path, source: Path, request_id: str) -> str | None:
    async with database(home) as db:
        async with db.execute(
            """SELECT id FROM runs WHERE root=? AND CASE WHEN json_valid(plan) THEN
            json_extract(plan,'$.workflow')=? AND json_extract(plan,'$.request_id')=? END
            LIMIT 1""",
            (str(source), WORKFLOW_KIND, request_id),
        ) as cursor:
            row = await cursor.fetchone()
    return str(row["id"]) if row else None


async def execute_workflow(
    home: Path,
    run_id: str,
    source: Path,
    artifacts: Path,
    config: WorkflowConfig,
    runner_factory: Callable[[WorkflowStore], M1aRunner],
    *,
    request_id: str | None = None,
    admit: Admit | None = None,
    prepare_source: PrepareSource | None = None,
    on_started: Callable[[], None] = lambda: None,
) -> tuple[M1aOutcome | None, str | None]:
    """Caller holds the service writer and must wait for this entire coroutine."""
    home, source = await asyncio.to_thread(lambda: (home.resolve(), source.resolve()))
    work = home / "runs" / run_id / "work"
    await validate_outputs(home, source, artifacts, work)
    plan = {
        "workflow": WORKFLOW_KIND,
        "image_id": config.image_id,
        "class_major": config.class_major,
        "jvm_flags": config.jvm_flags,
    }
    if request_id is not None:
        plan["request_id"] = request_id
    frame = Frame(snapshot="", origin="")
    await asyncio.to_thread(LAB_LOCK.mkdir, mode=0o700, parents=True, exist_ok=True)
    with writer(LAB_LOCK):
        unsettled = LAB_LOCK / "unsettled"
        try:
            unsettled.lstat()
        except FileNotFoundError:
            pass
        else:
            raise RunError("workflow_lab_unsettled")
        async with database(home) as db:
            if admit is None:
                await Journal(db, run_id).create(
                    source,
                    json.dumps(plan),
                    frame.model_dump_json(),
                    0,
                    0,
                    workflow_version=1,
                    initial_cursor=ADMITTED_CURSOR,
                )
            else:
                await admit(db)
        async with local_workflow_owner(home, run_id, ttl=_LOCAL_OWNER_TTL) as store:
            lease = store.lease
            assert lease is not None
            hold = LabHold(
                hold_id=uuid4().hex,
                run_id=run_id,
                state_dir=str(home),
                source_root=str(source),
                owner_id=lease.owner_id,
                owner_epoch=lease.owner_epoch,
                created_at=store.clock(),
            )
            # A process exit can release the OS lock before its container work settles.
            # Leave this hold for explicit local reconciliation if cleanup is unproven.
            raw_hold = encode_hold(hold)
            await asyncio.to_thread(publish, unsettled, raw_hold)
            on_started()
            return await _run_owned(
                store,
                run_id,
                source,
                artifacts,
                work,
                config,
                frame,
                runner_factory,
                unsettled=unsettled,
                raw_hold=raw_hold,
                managed=request_id is not None or admit is not None,
                prepare_source=prepare_source,
            )


def _release_own_hold(path: Path, expected: bytes) -> None:
    """A live launcher may remove only the exact hold it published under this lock."""
    try:
        if S_ISREG(path.lstat().st_mode) and path.read_bytes() == expected:
            path.unlink()
    except FileNotFoundError:
        pass


async def _run_owned(
    store: WorkflowStore,
    run_id: str,
    source: Path,
    artifacts: Path,
    work: Path,
    config: WorkflowConfig,
    frame: Frame,
    runner_factory: Callable[[WorkflowStore], M1aRunner],
    *,
    unsettled: Path,
    raw_hold: bytes,
    managed: bool,
    prepare_source: PrepareSource | None = None,
) -> tuple[M1aOutcome | None, str | None]:
    outcome: M1aOutcome | None = None
    status = "failed"
    error: str | None = "interrupted"
    preparing = prepare_source is not None
    try:
        if prepare_source is not None:
            source = await asyncio.to_thread(prepare_source)
        preparing = False
        # Commit the handoff before invoking the worker. The admitted cursor proves
        # no worker was dispatched even if the process already published a hold.
        async with transaction(store.db):
            await store._check_owner(run_id)
            dispatched = await store.db.execute(
                "UPDATE runs SET cursor='R01' WHERE id=? AND status='running' AND cursor=?",
                (run_id, ADMITTED_CURSOR),
            )
            if dispatched.rowcount != 1:
                raise RunError("stale_checkpoint")
        outcome = await runner_factory(store).run(
            run_id,
            source,
            image=config.image_id,
            image_digest=config.image_id,
            observed_class_major=config.class_major,
            observed_jvm_flags=config.jvm_flags,
            artifacts_dir=artifacts,
            work_root=work,
        )
    except Exception as exc:
        error = str(exc) if isinstance(exc, RunError) else type(exc).__name__
    else:
        status, error = _TERMINAL[outcome.status], outcome.error_code
    finally:
        frame.outcome, frame.error = status, error
        async with transaction(store.db):
            await store._check_owner(run_id)
            updated = await store.db.execute(
                """UPDATE runs SET status=?, cursor='END', frame=?
                WHERE id=? AND status='running'""",
                (status, frame.model_dump_json(), run_id),
            )
            if updated.rowcount != 1:
                raise RunError("stale_checkpoint")
            if managed:
                await store._append_event(
                    run_id,
                    "workflow",
                    None,
                    "workflow_finished",
                    outcome.status if outcome else "failed",
                    {"reason": error},
                    0,
                )
    # A rejected source-only preparation cannot have touched the lab. A worker
    # outcome is evidence of live cleanup, but unresolved receipts veto release.
    settled = outcome is not None and outcome.status != "cleanup_pending"
    if settled:
        settled = not any(
            op.state in {"running", "unknown", "cleanup_pending"}
            for op in await store.list_operations(run_id)
        )
    if preparing or settled:
        await asyncio.to_thread(_release_own_hold, unsettled, raw_hold)
    return outcome, error
