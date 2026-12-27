import argparse
import asyncio
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from concuragent.app import workflow_cli, workflow_service
from concuragent.app.daemon import Core
from concuragent.contracts.run import RunError
from concuragent.storage.db import database
from concuragent.storage.journal import Journal
from concuragent.storage.lab_hold import LabHold, decode_hold
from concuragent.storage.recovery import verify_owner_epoch
from concuragent.storage.workflow import WorkflowStore
from concuragent.workflow import LabProbeResult, M1aDeps, M1aRunner
from concuragent.workflow.startup import ADMITTED_CURSOR

_CRASH = r"""
import os
import subprocess
import sys
from functools import partial
from pathlib import Path
from unittest.mock import Mock

from concuragent.app import workflow_cli, workflow_service
from concuragent.app.main import main
from concuragent.workflow import LabProbeResult, M1aDeps, M1aRunner, bootstrap_lab

marker = Path(sys.argv.pop(1))
boundary = sys.argv.pop(1)
workflow_service.LAB_LOCK = marker.parent / "lab-lock"
subprocess.Popen = Mock(side_effect=AssertionError("unexpected external process"))

def crash_before_owner(*_args, **_kwargs):
    os._exit(73)

def crash(_plan):
    # The real bootstrap wrapper has committed the running receipt before invoking us.
    with marker.open("a", encoding="utf-8") as stream:
        stream.write("bootstrap\n")
    os._exit(73)

deps = M1aDeps(
    probe=lambda image, digest: LabProbeResult(status="ok", image_digest=digest),
    bootstrap=partial(bootstrap_lab, executor=crash),
)
workflow_cli.M1aRunner = partial(M1aRunner, deps=deps)
if boundary == "admission":
    workflow_service.local_workflow_owner = crash_before_owner
    workflow_cli.M1aRunner = Mock(side_effect=AssertionError("worker must not start"))
raise SystemExit(main())
"""


async def _start_core(home: Path, root: Path) -> None:
    core = Core(home, root, "demo", "https://offline.invalid", 100, 2)
    stop = asyncio.Event()
    stop.set()
    await asyncio.wait_for(core.serve(stop), timeout=10)


async def _crash(home: Path, source: Path, marker: Path, boundary: str) -> None:
    result = await asyncio.to_thread(
        subprocess.run,
        [
            sys.executable,
            "-c",
            _CRASH,
            str(marker),
            boundary,
            "workflow-run",
            "--root",
            str(source),
            "--image-id",
            "sha256:" + "a" * 64,
            "--class-major",
            "52",
            "--state-dir",
            str(home),
            "--json",
        ],
        capture_output=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == 73, (result.stdout, result.stderr)


async def test_workflow_run_crash_is_reconciled_without_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, source, marker = tmp_path / "state", tmp_path / "source", tmp_path / "side-effects"
    source.mkdir()
    await _crash(home, source, marker, "bootstrap")
    assert marker.read_text(encoding="utf-8").splitlines() == ["bootstrap"]
    spawn = Mock(side_effect=AssertionError("startup must not launch external processes"))
    monkeypatch.setattr(subprocess, "Popen", spawn)
    monkeypatch.setattr(workflow_service, "LAB_LOCK", tmp_path / "lab-lock")
    path = tmp_path / "lab-lock" / "unsettled"
    raw = path.read_bytes()

    async with database(home) as db:
        store = WorkflowStore(db)
        (run,) = await db.execute_fetchall("SELECT id,status,cursor FROM runs")
        run_id = run["id"]
        hold = decode_hold(raw)
        assert isinstance(hold, LabHold)
        assert (hold.run_id, hold.state_dir, hold.source_root) == (
            run_id,
            str(home.resolve()),
            str(source.resolve()),
        )
        before = await Journal(db, run_id).load()
        assert (run["status"], run["cursor"]) == ("running", "R01")
        (lease,) = await db.execute_fetchall("SELECT owner_id,owner_epoch FROM run_leases")
        assert (hold.owner_id, hold.owner_epoch) == (lease["owner_id"], lease["owner_epoch"])
        assert hold.owner_epoch == 1
        await verify_owner_epoch(store, run_id, lease["owner_id"], lease["owner_epoch"])
        (attempt,) = await db.execute_fetchall("SELECT attempt_id,status FROM task_attempts")
        assert attempt["status"] == "running"
        (operation,) = await store.list_operations(run_id)
        assert (operation.kind, operation.state) == ("environment_bootstrap", "running")
        original_events = await store.list_events(run_id)

        await _start_core(home, source)

        assert dict(await Journal(db, run_id).load()) == dict(before)
        attempts = await db.execute_fetchall(
            "SELECT attempt_id,status,error_code FROM task_attempts"
        )
        assert [tuple(row) for row in attempts] == [
            (attempt["attempt_id"], "unknown", "process_restart")
        ]
        (reconciled,) = await store.list_operations(run_id)
        assert (reconciled.op_id, reconciled.state) == (operation.op_id, "unknown")
        events = await store.list_events(run_id)
        assert events[: len(original_events)] == original_events
        assert [event.type for event in events[len(original_events) :]] == [
            "attempt_recovered",
            "operation_reconciled",
        ]
        with pytest.raises(RunError, match="stale_owner_epoch"):
            await verify_owner_epoch(store, run_id, lease["owner_id"], lease["owner_epoch"])
        (new_lease,) = await db.execute_fetchall("SELECT owner_id,owner_epoch FROM run_leases")
        assert new_lease["owner_epoch"] == 2

        await _start_core(home, source)

        assert await store.list_events(run_id) == events
        assert await store.list_operations(run_id) == [reconciled]
        assert await db.execute_fetchall("SELECT owner_id,owner_epoch FROM run_leases") == [
            new_lease
        ]
        assert not await db.execute_fetchall("SELECT 1 FROM model_calls")

    spawn.assert_not_called()
    assert path.read_bytes() == raw
    assert marker.read_text(encoding="utf-8").splitlines() == ["bootstrap"]


async def test_standalone_start_recovers_admission_before_new_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home, source, marker = tmp_path / "state", tmp_path / "source", tmp_path / "side-effects"
    source.mkdir()
    await _crash(home, source, marker, "admission")
    lab = tmp_path / "lab-lock"
    monkeypatch.setattr(workflow_service, "LAB_LOCK", lab)
    assert not (lab / "unsettled").exists() and not marker.exists()
    async with database(home) as db:
        (run,) = await db.execute_fetchall("SELECT id,status,cursor FROM runs")
        run_id = run["id"]
        assert (run["status"], run["cursor"]) == ("running", ADMITTED_CURSOR)
        assert not await db.execute_fetchall("SELECT 1 FROM run_leases")

    probe = Mock(return_value=LabProbeResult(status="blocked", reasons=("fixture",)))
    monkeypatch.setattr(
        workflow_cli, "M1aRunner", lambda store: M1aRunner(store, M1aDeps(probe=probe))
    )
    args = argparse.Namespace(
        root=source, image_id="sha256:" + "a" * 64, class_major=52, jvm_flag=[], json=True
    )
    assert await workflow_cli.workflow_command(home, args) == 1
    assert json.loads(capsys.readouterr().out)["run_id"] != run_id
    probe.assert_called_once()
    async with database(home) as db:
        run = await Journal(db, run_id).load()
        assert (run["status"], run["cursor"]) == ("failed", "END")
        assert json.loads(run["frame"])["error"] == "process_restart_before_worker"
        assert not await db.execute_fetchall("SELECT 1 FROM run_leases WHERE run_id=?", (run_id,))
        (event,) = await WorkflowStore(db).list_events(run_id)
        assert (event.stage, event.type) == ("recovery", "workflow_finished")
    assert not (lab / "unsettled").exists() and not marker.exists()
