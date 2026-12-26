import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Literal

import pytest

from concuragent.contracts.run import RunError
from concuragent.storage.db import database
from concuragent.storage.journal import Journal
from concuragent.storage.workflow import WorkflowStore


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[WorkflowStore]:
    async with database(tmp_path) as db:
        for key in ("run", "other"):
            await Journal(db, key).create(tmp_path, "{}", "{}", 0, 0)
        yield WorkflowStore(db)


async def test_task_transitions_preserve_checkpoint(store: WorkflowStore) -> None:
    first = await store.create_task("run", "a", "analysis", "module", "build")
    second = await store.create_task("run", "b", "analysis", "another", "build")
    await store.create_task("other", "a", "analysis", "module", "build")
    assert first.status == "pending" and first.checkpoint_ref is None
    assert first.created_at == first.updated_at
    assert await store.list_tasks("run") == [first, second]

    with pytest.raises(RunError, match="invalid_task_transition"):
        await store.transition_task("run", "a", "done")
    assert await store.get_task("run", "a") == first
    running = await store.transition_task("run", "a", "running", checkpoint_ref="checkpoint")
    assert running.status == "running" and running.checkpoint_ref == "checkpoint"
    assert (await store.transition_task("run", "a", "failed")).status == "failed"
    assert (await store.transition_task("run", "a", "running")).status == "running"
    done = await store.transition_task("run", "a", "done")
    assert done.status == "done" and done.checkpoint_ref == "checkpoint"
    assert await store.get_task("run", "a") == done
    with pytest.raises(RunError, match="invalid_task_transition"):
        await store.transition_task("run", "a", "running")

    assert (await store.transition_task("run", "b", "cancelled")).status == "cancelled"
    assert await store.get_task("run", "missing") is None
    with pytest.raises(RunError, match="unknown_task"):
        await store.transition_task("run", "missing", "running")


async def test_allocate_and_finish_attempts(store: WorkflowStore) -> None:
    await store.create_task("run", "a", "analysis", "module", "run")
    await store.create_task("run", "b", "analysis", "another", "run")
    first = await store.record_attempt("run", "a", attempt_id="attempt-1")
    assert (first.attempt_id, first.attempt_no, first.status) == ("attempt-1", 1, "running")
    assert first.started_at and first.finished_at is None
    failed = await store.finish_attempt(first.attempt_id, "failed", error_code="timeout")
    assert failed.status == "failed" and failed.error_code == "timeout" and failed.finished_at

    with pytest.raises(RunError, match="attempt_not_running"):
        await store.finish_attempt(first.attempt_id, "done")
    with pytest.raises(RunError, match="attempt_not_running"):
        await store.finish_attempt("missing", "done")
    retry = await store.record_attempt("run", "a")
    assert retry.attempt_no == 2 and retry.attempt_id != first.attempt_id
    done = await store.finish_attempt(retry.attempt_id, "done", artifact_ref="artifact")
    assert done.status == "done" and done.artifact_ref == "artifact" and done.finished_at
    assert (await store.record_attempt("run", "b")).attempt_no == 1
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        await store.record_attempt("run", "a", 2)


async def test_operation_replay_and_lookup(store: WorkflowStore) -> None:
    receipt = await store.record_operation("run", None, "app_launch", "hash", op_id="launch")
    assert (receipt.op_id, receipt.task_id, receipt.state) == ("launch", "", "pending")
    assert receipt.started_at and receipt.finished_at is None
    running = await store.update_operation(receipt.op_id, "running")
    assert running.state == "running" and running.finished_at is None
    unknown = await store.update_operation(receipt.op_id, "unknown", result_ref="evidence")
    assert unknown.state == "unknown" and unknown.finished_at is None
    pending = await store.update_operation(receipt.op_id, "cleanup_pending")
    assert pending.state == "cleanup_pending" and pending.result_ref == "evidence"
    done = await store.update_operation(receipt.op_id, "done", result_ref="result")
    assert done.state == "done" and done.result_ref == "result" and done.finished_at

    replay = await store.record_operation("run", None, "app_launch", "hash", op_id="second-launch")
    assert replay == await store.get_operation(receipt.op_id) == done
    assert await store.get_operation("second-launch") is None
    with pytest.raises(RunError, match="unknown_operation"):
        await store.update_operation("second-launch", "failed")
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        await store.record_operation("run", None, "app_launch", "different", op_id="launch")

    await store.create_task("run", "task", "analysis", "module", "environment")
    another_task = await store.record_operation("run", "task", "app_launch", "hash")
    another_kind = await store.record_operation("run", None, "cleanup", "hash")
    another_run = await store.record_operation("other", None, "app_launch", "hash")
    assert {row.op_id for row in await store.list_operations("run")} == {
        done.op_id,
        another_task.op_id,
        another_kind.op_id,
    }
    assert await store.list_operations("other") == [another_run]
    assert await store.list_operations("run", state="done") == [done]


async def test_sequences_and_exclusive_resume_cursor(store: WorkflowStore) -> None:
    await store.create_task("run", "task", "analysis", "module", "build")
    first = await store.append_event("run", "build", "task", "started", "running", {"log": "ref"})
    assert first.seq == 1 and first.ts and first.type == "started"
    assert json.loads(first.refs) == {"log": "ref"}
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        await store.append_event("run", "build", None, "invalid", "running", "not-json")
    second = await store.append_event("run", "build", None, "finished", "done", "[]", 5)
    assert (second.seq, second.task_id, second.refs, second.elapsed_ms) == (2, "", "[]", 5)
    assert (await store.append_event("other", "build", None, "started", "running")).seq == 1
    assert await store.list_events("run") == [first, second]
    assert await store.list_events("run", after_seq=first.seq) == [second]
    assert await store.list_events("run", after_seq=second.seq) == []


async def test_concurrent_connections_allocate_once(store: WorkflowStore, tmp_path: Path) -> None:
    await store.create_task("run", "a", "analysis", "module", "build")
    async with database(tmp_path) as db:
        peer = WorkflowStore(db)
        events = await asyncio.gather(
            store.append_event("run", "build", "a", "start", "running"),
            peer.append_event("run", "build", "a", "log", "running"),
        )
        receipts = await asyncio.gather(
            store.record_operation("run", "a", "build", "same-hash"),
            peer.record_operation("run", "a", "build", "same-hash"),
        )
        attempts = await asyncio.gather(
            store.record_attempt("run", "a"), peer.record_attempt("run", "a")
        )
    assert sorted(row.seq for row in events) == [1, 2]
    assert receipts[0] == receipts[1] and await store.list_operations("run") == [receipts[0]]
    assert sorted(row.attempt_no for row in attempts) == [1, 2]


async def test_explicit_schema_version_is_per_run(store: WorkflowStore) -> None:
    assert await store.get_schema_version("run") == 1
    before = dict(await Journal(store.db, "run").load())
    await store.set_schema_version("run", 2)
    await store.set_schema_version("run", 3)
    assert await store.get_schema_version("run") == 3
    assert await store.get_schema_version("other") == 1
    assert dict(await Journal(store.db, "run").load()) == before
    with pytest.raises(RunError, match="unknown_run"):
        await store.get_schema_version("missing")
    with pytest.raises(RunError, match="unknown_run"):
        await store.set_schema_version("missing", 2)
    with pytest.raises(RunError, match="invalid_schema_version"):
        await store.set_schema_version("run", 0)
    with pytest.raises(RunError, match="invalid_schema_version"):
        await store.set_schema_version("run", True)


@pytest.mark.parametrize(
    ("statement", "constraint"),
    [
        ("INSERT INTO workflow_schema_meta VALUES('missing',2)", "FOREIGN KEY"),
        ("INSERT INTO workflow_schema_meta VALUES('run',0)", "CHECK"),
        (
            "INSERT INTO run_tasks(run_id,task_id,kind,unit_path,stage) "
            "VALUES('missing','a','analysis','module','run')",
            "FOREIGN KEY",
        ),
        ("UPDATE run_tasks SET status='bogus' WHERE run_id='run'", "CHECK"),
        (
            "INSERT INTO task_attempts(attempt_id,run_id,task_id,attempt_no) "
            "VALUES('x','other','a',1)",
            "FOREIGN KEY",
        ),
        (
            "INSERT INTO task_attempts(attempt_id,run_id,task_id,attempt_no) VALUES('x','run','a',0)",
            "CHECK",
        ),
        (
            "INSERT INTO operation_receipts(op_id,run_id,task_id,kind,input_hash) "
            "VALUES('x','missing','','build','y')",
            "FOREIGN KEY",
        ),
        (
            "INSERT INTO operation_receipts(op_id,run_id,task_id,kind,input_hash) "
            "VALUES('x','run','','bogus','y')",
            "CHECK",
        ),
        (
            "INSERT INTO operation_receipts(op_id,run_id,task_id,kind,input_hash,state) "
            "VALUES('x','run','','worker_trial','y','bogus')",
            "CHECK",
        ),
        (
            "INSERT INTO workflow_events(run_id,seq,stage,task_id,type,status) "
            "VALUES('missing',1,'run','','start','running')",
            "FOREIGN KEY",
        ),
        (
            "INSERT INTO workflow_events(run_id,seq,stage,task_id,type,status,elapsed_ms) "
            "VALUES('run',1,'run','','start','running',-1)",
            "CHECK",
        ),
    ],
)
async def test_sql_constraints(
    store: WorkflowStore, statement: str, constraint: Literal["CHECK", "FOREIGN KEY"]
) -> None:
    await store.create_task("run", "a", "analysis", "module", "run")
    with pytest.raises(sqlite3.IntegrityError, match=constraint):
        await store.db.execute(statement)
