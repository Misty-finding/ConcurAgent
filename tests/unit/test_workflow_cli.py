import argparse
import asyncio
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from concuragent.api import BffConfig, create_bff_app
from concuragent.app import workflow_cli, workflow_service
from concuragent.app.main import main
from concuragent.storage.artifacts import get
from concuragent.storage.lab_hold import LabHold, decode_hold
from concuragent.storage.lock import writer
from concuragent.storage.workflow import WorkflowStore
from concuragent.workflow import LabProbeResult, M1aDeps, M1aRunner, bootstrap_lab, runner

IMAGE = "sha256:" + "a" * 64


@pytest.fixture(autouse=True)
def isolate_lab_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workflow_service, "LAB_LOCK", tmp_path / "lab-lock")


@pytest.fixture
def cli_args(tmp_path: Path) -> list[str]:
    source = tmp_path / "source"
    source.mkdir()
    (source / "README.md").write_text("fixture", encoding="utf-8")
    return [
        "concuragent",
        "workflow-run",
        "--root",
        str(source),
        "--image-id",
        IMAGE,
        "--class-major",
        "52",
        "--state-dir",
        str(tmp_path / "state"),
        "--json",
    ]


@pytest.mark.parametrize("blocked", [True, False])
def test_workflow_command_persists_results_for_bff(
    cli_args: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    blocked: bool,
) -> None:
    def probe(image: str, image_digest: str) -> LabProbeResult:
        assert image == image_digest == IMAGE
        if blocked:
            return LabProbeResult(status="blocked", reasons=("docker_daemon_unavailable",))
        return LabProbeResult(status="ok", image_digest=IMAGE)

    def boot(_plan: object) -> None:
        raise RuntimeError("fake bootstrap failure")

    deps = M1aDeps(
        probe=probe,
        bootstrap=partial(bootstrap_lab, executor=boot),
        cleanup=lambda *_: None,
    )
    monkeypatch.setattr(workflow_cli, "M1aRunner", partial(M1aRunner, deps=deps))
    monkeypatch.setattr(sys, "argv", cli_args)
    assert main() == 1
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == ("blocked" if blocked else "failed")
    assert output["error"] == (
        "docker_daemon_unavailable" if blocked else "environment_bootstrap_failed"
    )
    run_id = output["run_id"]
    source, home = tmp_path / "source", tmp_path / "state"
    assert {path.name for path in source.iterdir()} == {"README.md"}
    with closing(sqlite3.connect(home / "state.sqlite3")) as db:
        assert db.execute("SELECT id,root,status,cursor FROM runs").fetchall() == [
            (run_id, str(source), "failed", "END")
        ]
        assert db.execute("SELECT * FROM pools").fetchall() == [(run_id, 0, 0)]
        assert db.execute("SELECT COUNT(*) FROM agent_runs").fetchone() == (0,)
        assert db.execute("SELECT COUNT(*) FROM model_calls").fetchone() == (0,)
        assert db.execute("SELECT * FROM workflow_schema_meta").fetchall() == [(run_id, 1)]
        owner, epoch, expiry, claimed = db.execute(
            "SELECT owner_id,owner_epoch,lease_until,updated_at FROM run_leases WHERE run_id=?",
            (run_id,),
        ).fetchone()
        assert owner.startswith("local-workflow:") and epoch == 1
        # The 45-minute stage budget includes both builds and trials. Actual tool timeouts
        # can exceed that budget, so exercise a clock well beyond the nominal duration.
        assert datetime.fromisoformat(expiry) > datetime.fromisoformat(claimed) + timedelta(hours=2)

    if blocked:
        assert main() == 1
        repeat = json.loads(capsys.readouterr().out)
        assert repeat["run_id"] != run_id
        assert repeat["manifest_ref"] != output["manifest_ref"]

    config = BffConfig(port=8123)
    with TestClient(create_bff_app(home, config), base_url=config.origin) as client:
        url = urlsplit(json.loads((home / "bff.json").read_bytes())["bootstrap_url"])
        assert client.get(f"{url.path}?{url.query}", follow_redirects=False).status_code == 303
        detail = client.get(f"/api/runs/{run_id}")
        assert detail.status_code == 200
        assert detail.json()["status"] == "failed"
        operations = {op["kind"]: op["state"] for op in detail.json()["operations"]}
        assert operations == (
            {} if blocked else {"environment_bootstrap": "failed", "cleanup": "done"}
        )
        report = client.get(f"/api/runs/{run_id}/report")
        assert report.status_code == 200
        folder = home / "artifacts"
        assert report.json() == json.loads(get(folder, output["report_ref"]))
        assert output["error"] in report.json()["gaps"]
        manifest = client.get(f"/api/runs/{run_id}/artifacts/{output['manifest_ref']}")
        assert manifest.status_code == 200
        assert manifest.json()["run_id"] == run_id

    monkeypatch.setattr(sys, "argv", ["concuragent", "resume", run_id, *cli_args[-3:]])
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["error"] == "workflow_resume_unsupported"


@pytest.mark.parametrize("index", [2, 4, 6])
def test_workflow_command_requires_explicit_inputs(
    cli_args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, index: int
) -> None:
    monkeypatch.setattr(sys, "argv", cli_args[:index] + cli_args[index + 2 :])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    assert not (tmp_path / "state").exists()


def test_workflow_command_rejects_image_tag(
    cli_args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli_args[5] = "concuragent-maven:17"
    monkeypatch.setattr(sys, "argv", cli_args)
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    assert not (tmp_path / "state").exists()


def test_workflow_command_refuses_core_writer_lock(cli_args: list[str], tmp_path: Path) -> None:
    home = tmp_path / "state"
    service = home / "service"
    service.mkdir(parents=True)
    command = """
from unittest.mock import patch
from concuragent.app.main import main

with patch("concuragent.app.workflow_cli.M1aRunner") as runner:
    code = main()
    runner.assert_not_called()
    raise SystemExit(code)
"""
    with writer(service):
        result = subprocess.run(
            [sys.executable, "-c", command, *cli_args[1:]],
            capture_output=True,
            encoding="utf-8",
            timeout=30,
        )
    assert result.returncode == 1, result.stderr
    assert json.loads(result.stdout)["error"] == "run_busy"
    assert not (home / "state.sqlite3").exists()


def test_workflow_command_finalizes_run_if_report_write_raises(
    cli_args: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def blocked(_image: str, _image_digest: str) -> LabProbeResult:
        return LabProbeResult(status="blocked", reasons=("docker_daemon_unavailable",))

    def bad_report(*_args: object) -> None:
        raise OSError("fake report write failure")

    monkeypatch.setattr(workflow_cli, "M1aRunner", partial(M1aRunner, deps=M1aDeps(probe=blocked)))
    monkeypatch.setattr(runner, "persist_report", bad_report)
    monkeypatch.setattr(sys, "argv", cli_args)
    assert main() == 1
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "failed"
    assert output["error"] == "OSError"
    assert output["report_ref"] is None
    hold = decode_hold((tmp_path / "lab-lock" / "unsettled").read_bytes())
    assert isinstance(hold, LabHold) and hold.run_id == output["run_id"]
    with closing(sqlite3.connect(tmp_path / "state" / "state.sqlite3")) as db:
        assert db.execute(
            "SELECT status,cursor FROM runs WHERE id=?", (output["run_id"],)
        ).fetchone() == (
            "failed",
            "END",
        )
        assert db.execute(
            "SELECT type FROM workflow_events ORDER BY seq DESC LIMIT 1"
        ).fetchone() == ("report_failed",)
        assert db.execute("SELECT COUNT(*) FROM operation_receipts").fetchone() == (0,)


def test_workflow_command_cannot_finalize_after_lease_expiry(
    cli_args: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class ExpiringRunner:
        def __init__(self, store: WorkflowStore) -> None:
            self.store = store

        async def run(self, run_id: str, *_args: object, **_options: object) -> None:
            await self.store.db.execute(
                "UPDATE run_leases SET lease_until=updated_at WHERE run_id=?", (run_id,)
            )
            raise OSError("fake runner failure")

    monkeypatch.setattr(workflow_cli, "M1aRunner", ExpiringRunner)
    monkeypatch.setattr(sys, "argv", cli_args)
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["error"] == "stale_owner_epoch"
    with closing(sqlite3.connect(tmp_path / "state" / "state.sqlite3")) as db:
        assert db.execute("SELECT status,cursor FROM runs").fetchall() == [("running", "R01")]


async def test_workflow_command_waits_for_runner_on_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    class WaitingRunner:
        def __init__(self, _store: WorkflowStore) -> None:
            pass

        async def run(self, *_args: object, **_options: object) -> None:
            started.set()
            await release.wait()
            raise OSError("fake runner failure")

    monkeypatch.setattr(workflow_cli, "M1aRunner", WaitingRunner)
    source, home = tmp_path / "source", tmp_path / "state"
    source.mkdir()
    args = argparse.Namespace(root=source, image_id=IMAGE, class_major=52, jvm_flag=[], json=True)
    command = asyncio.create_task(workflow_cli.workflow_command(home, args))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        command.cancel()
        done, _ = await asyncio.wait({command}, timeout=0.1)
        assert not done
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(command, timeout=5)

    with closing(sqlite3.connect(home / "state.sqlite3")) as db:
        ((status, cursor, frame),) = db.execute("SELECT status,cursor,frame FROM runs")
        assert (status, cursor) == ("failed", "END")
        assert json.loads(frame)["error"] == "OSError"
