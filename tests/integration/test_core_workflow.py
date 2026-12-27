import asyncio
import json
import shutil
import socket
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from concuragent.api import BffConfig
from concuragent.app import workflow_service
from concuragent.app.daemon import Core
from concuragent.app.workflow_service import WorkflowConfig
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.business.oracle import EXPECTED, Observation
from concuragent.projects.adapter import BuildBundle, TrialMode
from concuragent.projects.group_buy import GroupBuySuiteAdapter
from concuragent.storage.artifacts import digest
from concuragent.storage.db import database
from concuragent.storage.journal import Journal
from concuragent.storage.lab_hold import LabHold, decode_hold, encode_hold
from concuragent.storage.lock import writer
from concuragent.transport.rpc import Client
from concuragent.workflow import (
    BuildEvidence,
    BuildSpec,
    LabProbeResult,
    M1aDeps,
    TrialEvidence,
    bootstrap_lab,
)

IMAGE = "sha256:" + "a" * 64
REQUEST = "1" * 32


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    lock = tmp_path / "lab"
    monkeypatch.setattr(workflow_service, "LAB_LOCK", lock)
    return lock


@asynccontextmanager
async def browser_for(home: Path, config: BffConfig) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=config.origin, trust_env=False, timeout=5) as browser:
        bootstrap = json.loads((home / "bff.json").read_bytes())["bootstrap_url"]
        assert (await browser.get(bootstrap)).status_code == 303
        yield browser


def bff_config() -> BffConfig:
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        return BffConfig(port=reservation.getsockname()[1])


def make_core(home: Path, root: Path, deps: M1aDeps | None) -> Core:
    return Core(
        home,
        root,
        "demo",
        "https://offline.invalid",
        100,
        2,
        provider=Mock(side_effect=AssertionError("M1a must not call the model")),
        workflow=(
            WorkflowConfig(IMAGE, 52, ("-Dtest.note=private-fixture-value",)) if deps else None
        ),
        workflow_deps=deps,
    )


async def test_core_workflow_socket_reads_live_run_and_replays_request(
    tmp_path: Path, lab: Path
) -> None:
    home, root, artifacts = tmp_path / "state", tmp_path / "source", tmp_path / "evidence"
    # A fixture with Maven metadata; all adapter processes are injected below.
    unit = root / "group-buy-market"
    app = unit / "group-buy-market-app"
    entry = app / "src/main/java/cn/bugstack/Application.java"
    entry.parent.mkdir(parents=True)
    entry.write_text("class Application {}", encoding="utf-8")
    (app / "pom.xml").write_text("<project/>", encoding="utf-8")
    pom = "<project><modules><module>group-buy-market-app</module></modules></project>"
    (unit / "pom.xml").write_text(pom, encoding="utf-8")

    async with database(home) as db:
        await Journal(db, "legacy").create(root, "{}", "{}", 0, 0)
        await Journal(db, "outside").create(tmp_path / "outside", "{}", "{}", 0, 0)

    loop = asyncio.get_running_loop()
    blocked, release = asyncio.Event(), threading.Event()
    finished_modes: list[str] = []
    cleaned: list[str] = []

    def probe(image: str, image_digest: str) -> LabProbeResult:
        assert image == image_digest == IMAGE
        return LabProbeResult(status="ok", image_digest=IMAGE)

    def prepare(source: Path, work: Path) -> str:
        shutil.copytree(source, work)
        return digest(pom.encode())

    def instrument(work: Path, _catalog: Path, **_options: str) -> tuple[()]:
        (work / "pom.xml").write_text("instrumented copy", encoding="utf-8")
        return ()

    def build(_work: Path, stage: Path, spec: BuildSpec, mode: TrialMode) -> BuildEvidence:
        assert spec.image == spec.image_digest == IMAGE
        stage.mkdir()
        raw = mode.encode()
        (stage / "app.jar").write_bytes(raw)
        return BuildEvidence(
            bundle=BuildBundle(key="a" * 64, sha=digest(raw)), class_major=52, maven_version="3.9.9"
        )

    def trial(
        work: Path,
        _stage: Path,
        _run: str,
        _owner: str,
        _image: str,
        _bundle: BuildBundle,
        mode: TrialMode,
    ) -> TrialEvidence:
        if mode == "parallel":
            loop.call_soon_threadsafe(blocked.set)
            assert release.wait(15)
            assert (work / "pom.xml").read_text(encoding="utf-8") == "instrumented copy"
        finished_modes.append(mode)
        marks = [f"CA_MARK entry {i % 2}" for i in range(16)] + ["CA_MARK lock 1"]
        return TrialEvidence(
            fixture_digest=GroupBuySuiteAdapter().fixture_digest(),
            observation=Observation(
                mode=mode,
                responses=["200 0000"] * (2 if mode == "serial" else 16),
                marks=marks if mode == "parallel" else [],
                actual=EXPECTED,
                elapsed_ms=19,
                replica="caught_up",
                stock="0",
                reservation="leader",
                background_verified=True,
            ),
        )

    deps = M1aDeps(
        probe=probe,
        bootstrap=partial(bootstrap_lab, executor=lambda _: None),
        prepare_workspace=prepare,
        instrument=instrument,
        build=build,
        run_trial=trial,
        cleanup=lambda _run, _job, owner: cleaned.append(owner),
    )
    core, stop, config = make_core(home, root, deps), asyncio.Event(), bff_config()
    server = asyncio.create_task(core.serve(stop, bff=config, bff_artifacts=artifacts))
    rpc = Client(home)
    try:
        await asyncio.wait_for(core.ready.wait(), 5)
        assert (await rpc.call("core.info"))["capabilities"]["workflow_start"] is True
        with pytest.raises(RunError, match="invalid_workflow_request"):
            await rpc.call("workflow.start", request_id=REQUEST, image_id=IMAGE)
        async with browser_for(home, config) as browser:
            session = (await browser.get("/api/session")).json()
            headers = {"Origin": config.origin, "X-CSRF-Token": session["csrf_token"]}
            assert (await browser.post("/api/runs", headers=headers, json={})).status_code == 405
            first, second = await asyncio.gather(
                rpc.call("workflow.start", request_id=REQUEST),
                rpc.call("workflow.start", request_id=REQUEST),
            )
            run_id = first["run_id"]
            assert second["run_id"] == run_id and first["replayed"] != second["replayed"]
            await asyncio.wait_for(blocked.wait(), 5)
            with pytest.raises(RunError, match="run_busy"):
                await rpc.call("workflow.start", request_id="2" * 32)
            with pytest.raises(RunError, match="run_busy"):
                await rpc.call("run.start")
            with pytest.raises(RunError, match="run_busy"), writer(lab):
                pytest.fail("M1a yielded the shared lab while a trial was running")
            hold = decode_hold((lab / "unsettled").read_bytes())
            assert isinstance(hold, LabHold)
            async with database(home) as db:
                (lease,) = await db.execute_fetchall(
                    "SELECT owner_id,owner_epoch FROM run_leases WHERE run_id=?", (run_id,)
                )
            assert (
                hold.run_id,
                hold.state_dir,
                hold.source_root,
                hold.owner_id,
                hold.owner_epoch,
            ) == (
                run_id,
                str(home.resolve()),
                str(root.resolve()),
                lease["owner_id"],
                lease["owner_epoch"],
            )
            with (
                pytest.raises(RunError, match="run_busy"),
                writer(home / "service" / "workflow-owners" / digest(run_id.encode())),
            ):
                pytest.fail("M1a yielded the owner OS lock during the trial")

            route = f"/api/runs/{run_id}"
            detail = (await browser.get(route)).json()
            assert (detail["status"], detail["workflow_status"], detail["current_stage"]) == (
                "running",
                "running",
                "run",
            )
            assert detail["tasks"][0]["stage"] == "run"
            assert detail["stage_admissions"][-1]["mode"] == "parallel"
            (attempt,) = detail["attempts"]
            trials = [row for row in detail["operations"] if row["kind"] == "worker_trial"]
            assert {row["state"] for row in trials} == {"done", "running"}
            assert attempt["status"] == "running"
            cursor = detail["event_cursor"]
            assert (await browser.get(f"{route}/events", params={"after_seq": cursor})).text == ""
            events = (await browser.get(f"{route}/events", params={"after_seq": cursor - 1})).text
            assert events.startswith(f"id: {cursor}\nevent: worker_trial\n")
            assert "private-fixture-value" not in (await browser.get(f"{route}/events")).text
            assert (await browser.get(f"{route}/report")).status_code == 404
            assert (await browser.get("/api/runs/outside")).status_code == 404
            assert (await browser.get("/api/runs/outside/events")).status_code == 404

            page = (await browser.get("/api/runs", params={"limit": 1})).json()
            assert [row["run_id"] for row in page["runs"]] == [run_id]
            older = (await browser.get("/api/runs", params={"before": page["next_before"]})).json()
            assert [row["run_id"] for row in older["runs"]] == ["legacy"]
            assert older["next_before"] is None
            legacy = (await browser.get("/api/runs/legacy")).json()
            assert legacy["kind"] == "legacy" and legacy["workflow_status"] is None
            assert legacy["event_cursor"] == 0 and legacy["stage_admissions"] == []
            filtered = await browser.get(
                "/api/runs", params={"status": "running", "kind": "single-entry-m1a"}
            )
            assert [row["run_id"] for row in filtered.json()["runs"]] == [run_id]
            assert (await browser.get("/api/runs", params={"limit": 101})).status_code == 422

            release.set()
            async with asyncio.timeout(5):
                while (final := (await browser.get(route)).json())["status"] == "running":
                    pass
            assert (final["workflow_status"], final["current_stage"]) == ("done", None)
            assert final["attempts"][0]["attempt_id"] == attempt["attempt_id"]
            assert final["attempts"][0]["status"] == "done"
            assert {row["op_id"] for row in trials} <= {
                row["op_id"] for row in final["operations"] if row["state"] == "done"
            }
            report = (await browser.get(f"{route}/report")).json()
            assert report["cleanup_state"] == "done" and len(report["trials"]) == 2
            assert report["budget_summary"]["requests_used"] == 0
            first_batch = await browser.get(
                f"{route}/events", params={"named": "false", "limit": 1, "after_seq": cursor}
            )
            assert first_batch.text.splitlines()[0] == f"id: {cursor + 1}"
            tail = await browser.get(
                f"{route}/events",
                params={"after_seq": cursor},
                headers={"Last-Event-ID": str(cursor + 1)},
            )
            assert [
                int(line[4:]) for line in tail.text.splitlines() if line.startswith("id: ")
            ] == (list(range(cursor + 2, final["event_cursor"] + 1)))
            assert "event: workflow_finished" in tail.text
    finally:
        release.set()
        stop.set()
        await asyncio.wait_for(server, 10)

    restarted = make_core(home, root, deps)
    stop = asyncio.Event()
    server = asyncio.create_task(restarted.serve(stop))
    try:
        await asyncio.wait_for(restarted.ready.wait(), 5)
        assert await rpc.call("workflow.start", request_id=REQUEST) == {
            "run_id": run_id,
            "replayed": True,
        }
    finally:
        stop.set()
        await asyncio.wait_for(server, 10)
    assert finished_modes == ["serial", "parallel"] and len(set(cleaned)) == 2
    assert (unit / "pom.xml").read_text(encoding="utf-8") == pom
    assert not (lab / "unsettled").exists()
    async with database(home) as db:
        assert len(await db.execute_fetchall("SELECT id FROM runs")) == 3
        assert not await db.execute_fetchall("SELECT * FROM model_calls")
        (owner,) = await db.execute_fetchall(
            "SELECT owner_epoch FROM run_leases WHERE run_id=?", (run_id,)
        )
        assert owner["owner_epoch"] == 1


@pytest.mark.parametrize("cancel", [False, True])
async def test_core_shutdown_holds_writer_until_blocking_work_exits(
    tmp_path: Path, lab: Path, cancel: bool
) -> None:
    home, root = tmp_path / "state", tmp_path / "source"
    root.mkdir()
    waiting, released = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def probe(_image: str, _digest: str) -> LabProbeResult:
        loop.call_soon_threadsafe(waiting.set)
        assert released.wait(15)
        return LabProbeResult(status="blocked", reasons=("test_blocked",))

    deps = M1aDeps(probe=probe)
    core, stop = make_core(home, root, deps), asyncio.Event()
    server = asyncio.create_task(core.serve(stop, bff=bff_config()))
    try:
        await asyncio.wait_for(core.ready.wait(), 5)
        run_id = (await Client(home).call("workflow.start", request_id=REQUEST))["run_id"]
        await asyncio.wait_for(waiting.wait(), 5)
        alternate = make_core(tmp_path / "alternate", root, deps)
        alternate_stop = asyncio.Event()
        other = asyncio.create_task(alternate.serve(alternate_stop))
        try:
            await asyncio.wait_for(alternate.ready.wait(), 5)
            with pytest.raises(RunError, match="run_busy"):
                await Client(alternate.home).call("workflow.start", request_id=REQUEST)
        finally:
            alternate_stop.set()
            await asyncio.wait_for(other, 5)

        if cancel:
            server.cancel()
        else:
            stop.set()
        async with asyncio.timeout(5):
            while core.ready.is_set() or (home / "core.json").exists():  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        assert not server.done() and (lab / "unsettled").is_file()
        with pytest.raises(RunError, match="run_busy"), writer(home / "service"):
            pytest.fail("Core yielded its writer lock before the probe exited")
    finally:
        stop.set()
        released.set()
        with suppress(asyncio.CancelledError):
            await asyncio.wait_for(server, 10)
    with writer(home / "service"), writer(lab):
        assert not (lab / "unsettled").exists()
    async with database(home) as db:
        row = await Journal(db, run_id).load()
        assert row["status"] == "failed" and row["cursor"] == "END"


@pytest.mark.parametrize("kind", ["legacy", "invalid", "attributed"])
async def test_unsettled_lab_rejects_a_new_run_in_a_different_home(
    tmp_path: Path, lab: Path, kind: str
) -> None:
    home, root = tmp_path / "state", tmp_path / "source"
    await asyncio.to_thread(lab.mkdir)
    await asyncio.to_thread(root.mkdir)
    hold = lab / "unsettled"
    raw = {
        "legacy": b"a" * 32,
        "invalid": b'{"schema_version":1,',
        "attributed": encode_hold(
            LabHold(
                hold_id="b" * 32,
                run_id="a" * 32,
                state_dir=str((tmp_path / "missing-state").resolve()),
                source_root=str(root.resolve()),
                owner_id="local-workflow:" + "c" * 32,
                owner_epoch=1,
                created_at=datetime(2020, 1, 1, tzinfo=UTC),
            )
        ),
    }[kind]
    hold.write_bytes(raw)
    probe = Mock(side_effect=AssertionError("lab must be reconciled before dispatch"))
    core, stop = make_core(home, root, M1aDeps(probe=probe)), asyncio.Event()
    server = asyncio.create_task(core.serve(stop))
    try:
        await asyncio.wait_for(core.ready.wait(), 5)
        with pytest.raises(RunError, match="workflow_lab_unsettled"):
            await Client(home).call("workflow.start", request_id=REQUEST)
    finally:
        stop.set()
        await asyncio.wait_for(server, 10)
    probe.assert_not_called()
    assert hold.read_bytes() == raw
    async with database(home) as db:
        assert not await db.execute_fetchall("SELECT id FROM runs")
