import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import pytest

from concuragent.app.daemon import Core
from concuragent.contracts.run import RunError
from concuragent.storage.db import database
from concuragent.storage.journal import Journal
from concuragent.storage.lock import writer
from concuragent.storage.recovery import claim_lease, record_cancel_request, verify_owner_epoch
from concuragent.storage.workflow import WorkflowStore
from concuragent.workflow.startup import local_workflow_owner

TTL = timedelta(minutes=20)


@asynccontextmanager
async def boot(home: Path, root: Path) -> AsyncIterator[Core]:
    core = Core(home, root, "demo", "https://offline.invalid", 100, 2)
    stop = asyncio.Event()
    service = asyncio.create_task(core.serve(stop))
    try:
        await asyncio.wait_for(core.ready.wait(), timeout=5)
        yield core
    finally:
        stop.set()
        await asyncio.wait_for(service, timeout=5)


async def seed(store: WorkflowStore, root: Path, *runs: str) -> None:
    for run in runs:
        plan = "{}" if run == "legacy-plan" else '{"workflow":"single-entry-m1a"}'
        await Journal(store.db, run).create(root, plan, "{}", 0, 0)
        if run != "no-version":
            await store.set_schema_version(run, 1)
        await store.create_task(run, "task", "entry", str(root), "run")


async def start(store: WorkflowStore, run: str) -> None:
    await store.transition_task(run, "task", "running")
    await store.record_attempt(run, "task")
    op = await store.record_operation(run, "task", "app_launch", "input")
    await store.update_operation(op.op_id, "running")


async def test_boot_recovers_crashed_local_owner_once(tmp_path: Path) -> None:
    home, root = tmp_path / "state", tmp_path / "project"
    (home / "service").mkdir(parents=True)
    async with database(home) as db:
        await seed(WorkflowStore(db), root, "dead")
    # Exit without running the context's cleanup. The kernel must release the worker lock.
    code = """
import asyncio, os, sys
from datetime import timedelta
from pathlib import Path
from concuragent.storage.lock import writer
from concuragent.storage.recovery import record_cancel_request
from concuragent.workflow.startup import local_workflow_owner

async def crash():
    home = Path(sys.argv[1])
    with writer(home / 'service'):
        async with local_workflow_owner(home, 'dead', ttl=timedelta(minutes=20)) as store:
            await store.transition_task('dead', 'task', 'running')
            await store.record_attempt('dead', 'task')
            op = await store.record_operation('dead', 'task', 'app_launch', 'input')
            await store.update_operation(op.op_id, 'running')
            await record_cancel_request(store, 'dead', 'cancel')
            os._exit(0)

asyncio.run(crash())
"""
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", code, str(home), stderr=asyncio.subprocess.PIPE
    )
    try:
        _, errors = await asyncio.wait_for(proc.communicate(), timeout=15)
        assert proc.returncode == 0, errors.decode(errors="replace")
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()

    async with database(home) as db:
        before = await Journal(db, "dead").load()
        (prior,) = await db.execute_fetchall("SELECT owner_id,owner_epoch FROM run_leases")
        await verify_owner_epoch(WorkflowStore(db), "dead", prior["owner_id"], prior["owner_epoch"])

    async with boot(home, root), database(home) as db:
        store = WorkflowStore(db)
        assert dict(await Journal(db, "dead").load()) == dict(before)
        attempts = await db.execute_fetchall("SELECT status,error_code FROM task_attempts")
        assert [tuple(row) for row in attempts] == [("unknown", "process_restart")]
        assert {op.kind: op.state for op in await store.list_operations("dead")} == {
            "app_launch": "unknown",
            "cleanup": "cleanup_pending",
        }
        events = await store.list_events("dead")
        assert {"attempt_recovered", "operation_reconciled", "cleanup_deferred"} <= {
            event.type for event in events
        }
        assert not any(event.type == "cleanup_claimed" for event in events)
        with pytest.raises(RunError, match="stale_owner_epoch"):
            await verify_owner_epoch(store, "dead", prior["owner_id"], prior["owner_epoch"])
        assert not (home / "bff.json").exists()

    async with boot(home, root), database(home) as db:
        assert await WorkflowStore(db).list_events("dead") == events


async def test_boot_skips_live_unproven_and_out_of_scope_runs(tmp_path: Path) -> None:
    home, root = tmp_path / "state", tmp_path / "project"
    async with database(home) as db:
        store = WorkflowStore(db)
        runs = ("live", "opaque", "legacy-plan", "no-version", "legacy-agent", "completed")
        await seed(store, root, *runs)
        await seed(store, tmp_path / "other", "other-root")
        for run_id in ("opaque", "legacy-plan", "no-version"):
            await start(store, run_id)
        now = store.clock()
        await claim_lease(store, "opaque", "unidentified", now=now - TTL, lease_until=now)

    for run_id in ("legacy-agent", "completed", "other-root"):
        async with local_workflow_owner(home, run_id, ttl=TTL) as store:
            await start(store, run_id)
    async with database(home) as db:
        await db.execute("UPDATE runs SET status='completed' WHERE id='completed'")
        await db.execute("INSERT INTO sessions(id,project) VALUES('legacy',?)", (str(root),))
        await db.execute("""INSERT INTO agent_runs(run_id,session_id,client_key,goal_hash,deadline)
            VALUES('legacy-agent','legacy','legacy-key','goal',0)""")

    async with local_workflow_owner(home, "live", ttl=TTL) as worker:
        await start(worker, "live")
        await worker.db.execute(
            "UPDATE run_leases SET lease_until=? WHERE run_id='live'",
            ((worker.clock() - TTL).isoformat(timespec="microseconds"),),
        )
        async with boot(home, root), database(home) as db:
            attempts = await db.execute_fetchall("SELECT DISTINCT status FROM task_attempts")
            assert [row["status"] for row in attempts] == ["running"]
            ops = await db.execute_fetchall("SELECT DISTINCT state FROM operation_receipts")
            assert [row["state"] for row in ops] == ["running"]
            (live,) = await db.execute_fetchall(
                "SELECT owner_epoch FROM run_leases WHERE run_id='live'"
            )
            assert live["owner_epoch"] == 1


async def test_core_writer_is_acquired_before_recovery(tmp_path: Path) -> None:
    home, root = tmp_path / "state", tmp_path / "project"
    (home / "service").mkdir(parents=True)
    async with database(home) as db:
        await seed(WorkflowStore(db), root, "dead")
    async with local_workflow_owner(home, "dead", ttl=TTL) as store:
        await start(store, "dead")
        await record_cancel_request(store, "dead", "cancel")
    core = Core(home, root, "demo", "https://offline.invalid", 100, 2)
    with writer(home / "service"), pytest.raises(RunError, match="run_busy"):
        await core.serve(asyncio.Event())
    async with database(home) as db:
        (attempt,) = await db.execute_fetchall("SELECT status FROM task_attempts")
        assert attempt["status"] == "running"
