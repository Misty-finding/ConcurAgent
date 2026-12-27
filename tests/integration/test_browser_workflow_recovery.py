import asyncio
import sys
from dataclasses import replace
from functools import partial
from unittest.mock import Mock

import pytest

from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest
from concuragent.storage.db import database
from concuragent.storage.lab_hold import LabHold, decode_hold
from concuragent.storage.lock import writer
from concuragent.storage.workflow import OperationReceipt, OperationState, WorkflowStore
from concuragent.workflow import (
    LabProbeResult,
    bootstrap_lab,
)
from tests.integration.test_browser_workflow import (
    APPROVALS,
    IMAGE,
    START_KEY,
    Sandbox,
    approve,
    blocked_deps,
    browser,
    login,
    preview,
    start,
)
from tests.integration.test_browser_workflow import sandbox as sandbox

_CRASH_DURING_HANDOFF = """
import asyncio, os, sys
from pathlib import Path
from unittest.mock import Mock

from concuragent.app import workflow_service
from concuragent.app.workflow_browser import BrowserWorkflow, StartRequest
from concuragent.app.workflow_service import ManagedWorkflow, WorkflowConfig, execute_workflow
from concuragent.storage.lock import writer

home, root, lab = map(Path, sys.argv[1:4])
boundary, run_id, request_id, approval_id, plan_digest = sys.argv[4:]
workflow_service.LAB_LOCK = lab

async def crash():
    config = WorkflowConfig('sha256:' + 'c' * 64, 52)
    workflow = ManagedWorkflow(home, root, config, None)
    browser = BrowserWorkflow(workflow, asyncio.Lock(), asyncio.Event(), lambda: False)
    request = StartRequest(request_id=request_id, approval_id=approval_id, plan_digest=plan_digest)

    async def admit(db):
        await browser._admit(db, run_id, request)
        if boundary == 'legacy_admission':
            await db.execute("UPDATE runs SET cursor='R01' WHERE id=?", (run_id,))
        if boundary != 'published':
            os._exit(73)

    with writer(home / 'service'):
        await execute_workflow(
            home, run_id, root, home / 'artifacts', config,
            Mock(side_effect=AssertionError('worker must not start')),
            admit=admit, on_started=lambda: os._exit(73),
        )

asyncio.run(crash())
"""


@pytest.mark.parametrize("boundary", ["admission", "legacy_admission", "published"])
async def test_restart_finalizes_admission_without_dispatch(
    sandbox: Sandbox, boundary: str
) -> None:
    deps = blocked_deps()
    async with browser(sandbox.core(deps)) as client:
        await login(client, sandbox)
        sha = await preview(client)
        approved = await approve(client, sha)
        untouched = await approve(client, sha, "4" * 32)

    run_id = approved["run_id"]
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _CRASH_DURING_HANDOFF,
        str(sandbox.home),
        str(sandbox.root),
        str(sandbox.lab),
        boundary,
        run_id,
        START_KEY,
        approved["approval_id"],
        sha,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, errors = await asyncio.wait_for(process.communicate(), 15)
        assert process.returncode == 73, errors.decode(errors="replace")
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()

    path = sandbox.lab / "unsettled"
    raw = path.read_bytes() if boundary == "published" else None
    async with database(sandbox.home) as db:
        original = await WorkflowStore(db).list_events(run_id)
        leases = await db.execute_fetchall("SELECT owner_id,owner_epoch FROM run_leases")
    if raw is not None:
        hold = decode_hold(raw)
        assert isinstance(hold, LabHold)
        assert (hold.schema_version, hold.run_id, hold.state_dir, hold.source_root) == (
            1,
            run_id,
            str(sandbox.home.resolve()),
            str(sandbox.root.resolve()),
        )
        (lease,) = leases
        assert (hold.owner_id, hold.owner_epoch) == (lease["owner_id"], lease["owner_epoch"])
        lock = sandbox.home / "service" / "workflow-owners" / digest(run_id.encode())
        with writer(lock):
            async with browser(sandbox.core(deps)) as client:
                await login(client, sandbox)
                assert (await client.get(f"/api/runs/{run_id}")).json()["status"] == "running"
    else:
        assert not leases and not path.exists()

    for _ in range(2):
        async with browser(sandbox.core(deps)) as client:
            await login(client, sandbox)
            route = f"/api/runs/{run_id}"
            run = (await client.get(route)).json()
            assert (run["status"], run["workflow_status"]) == ("failed", "failed")
            assert not run["attempts"] and not run["operations"]
            assert (await start(client, approved)).json() == {"run_id": run_id, "replayed": True}
            assert (await start(client, approved, "3" * 32)).json()["detail"] == "approval_consumed"
            assert (await client.get(f"{APPROVALS}/{untouched['run_id']}")).json()[
                "status"
            ] == "approved"
            assert "process_restart_before_worker" in (await client.get(f"{route}/events")).text
            if raw is not None:
                assert (await start(client, untouched, "3" * 32)).json()["detail"] == (
                    "workflow_lab_unsettled"
                )
    async with database(sandbox.home) as db:
        current = await WorkflowStore(db).list_events(run_id)
        assert current[:-1] == original
        assert (current[-1].stage, current[-1].type) == ("recovery", "workflow_finished")
        epochs = await db.execute_fetchall("SELECT owner_epoch FROM run_leases")
        assert [row["owner_epoch"] for row in epochs] == ([2] if raw is not None else [])
    deps.probe.assert_not_called()
    if raw is not None:
        assert path.read_bytes() == raw
    else:
        assert not path.exists()


@pytest.mark.parametrize("failure", ["cleanup", "receipt_write"])
async def test_unsettled_worker_keeps_managed_hold_across_restart(
    sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    executor = Mock(return_value=None)
    cleanup = Mock(return_value=None)
    if failure == "cleanup":
        cleanup.side_effect = RunError("fixture_cleanup_failed")
    else:
        original = WorkflowStore.update_operation

        async def fail_bootstrap_settlement(
            store: WorkflowStore,
            op_id: str,
            state: OperationState,
            *,
            result_ref: str | None = None,
        ) -> OperationReceipt:
            op = await store.get_operation(op_id)
            if state == "done" and op is not None and op.kind == "environment_bootstrap":
                raise RunError("fixture_receipt_write_failed")
            return await original(store, op_id, state, result_ref=result_ref)

        monkeypatch.setattr(WorkflowStore, "update_operation", fail_bootstrap_settlement)
    deps = replace(
        blocked_deps(),
        probe=Mock(return_value=LabProbeResult(status="ok", image_digest=IMAGE)),
        bootstrap=partial(bootstrap_lab, executor=executor),
        prepare_workspace=Mock(side_effect=RunError("fixture_workspace_failed")),
        cleanup=cleanup,
    )
    core = sandbox.core(deps)
    async with browser(core) as client:
        await login(client, sandbox)
        approved = await approve(client, await preview(client))
        assert (await start(client, approved)).status_code == 200
        assert core.workflow is not None and core.workflow.task is not None
        await asyncio.wait_for(asyncio.shield(core.workflow.task), 5)
    path = sandbox.lab / "unsettled"
    raw = path.read_bytes()
    hold = decode_hold(raw)
    assert isinstance(hold, LabHold) and hold.run_id == approved["run_id"]

    async with browser(sandbox.core(deps)) as client:
        await login(client, sandbox)
        run = (await client.get(f"/api/runs/{hold.run_id}")).json()
        assert (run["status"], run["workflow_status"]) == (
            ("partial", "cleanup_pending") if failure == "cleanup" else ("failed", "failed")
        )
        assert {op["kind"]: op["state"] for op in run["operations"]} == {
            "environment_bootstrap": "done" if failure == "cleanup" else "running",
            "cleanup": "cleanup_pending" if failure == "cleanup" else "done",
        }
        assert (await start(client, approved)).json() == {"run_id": hold.run_id, "replayed": True}

    assert path.read_bytes() == raw
    executor.assert_called_once()
    cleanup.assert_called_once()
