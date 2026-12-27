import asyncio
import json
import socket
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import httpx
import pytest

from concuragent.api import BffConfig
from concuragent.app import workflow_browser, workflow_plan, workflow_service
from concuragent.app.daemon import Core
from concuragent.app.main import main
from concuragent.app.workflow_plan import WorkflowPlan, plan_digest
from concuragent.app.workflow_service import WorkflowConfig
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.business import fixtures, maven
from concuragent.domains.concurrency.business.oracle import EXPECTED, Observation
from concuragent.infra import lab
from concuragent.projects.adapter import BuildBundle, TrialMode
from concuragent.projects.group_buy import GroupBuySuiteAdapter
from concuragent.storage.artifacts import digest
from concuragent.storage.db import database
from concuragent.storage.lock import writer
from concuragent.storage.workflow import WorkflowStore
from concuragent.transport.rpc import Client
from concuragent.workflow import (
    BuildEvidence,
    BuildSpec,
    LabProbeResult,
    M1aDeps,
    TrialEvidence,
    bootstrap_lab,
)
from concuragent.workspace.copy import materialize

IMAGE = "sha256:" + "c" * 64
UNIT = "group-buy-market"
APP = f"{UNIT}-app"
PLAN = "/api/workflow/plan"
APPROVALS = "/api/workflow/approvals"
APPROVE_KEY, START_KEY = "1" * 32, "2" * 32


def write(root: Path, path: str, value: str) -> Path:
    dest = root / path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(value, encoding="utf-8")
    return dest


@dataclass
class Sandbox:
    home: Path
    root: Path
    unit: Path
    lab: Path
    env: Path

    def core(self, deps: M1aDeps) -> Core:
        return Core(
            self.home,
            self.root,
            "demo",
            "https://offline.invalid",
            1,
            1,
            provider=Mock(side_effect=AssertionError("model is forbidden")),
            workflow=WorkflowConfig(IMAGE, 52, ("-Dfixture.secret=private-test-value",)),
            workflow_deps=deps,
        )


@pytest.fixture
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Sandbox:
    home, root, lock = tmp_path / "state", tmp_path / "source", tmp_path / "lock"
    unit = root / UNIT
    compose = write(tmp_path, "local-lab/compose.yaml", "name: mock-lab")
    env = write(tmp_path, "local-lab/lab.env", "LAB_PASSWORD=mock-credential")
    monkeypatch.setattr(workflow_service, "LAB_LOCK", lock)
    monkeypatch.setattr(lab, "ENV", env)
    monkeypatch.setattr(lab, "LAB", compose.parent)
    monkeypatch.setattr(workflow_plan, "_BOOTSTRAP_ENV", env)
    pom = f"<project><artifactId>{UNIT}</artifactId><modules><module>{APP}</module></modules></project>"
    write(unit, "pom.xml", pom)
    write(unit, f"{APP}/pom.xml", "<project/>")
    write(unit, maven.BOOT + "Application.java", "class Application {}")
    write(unit, maven.BOOT + "config/RedisClientConfig.java", "class RedisClientConfig {}")
    write(
        unit,
        maven.DCC,
        "\n".join(f'@DCCValue("k{i}:default") private String f{i};' for i in range(5)),
    )
    for _, path, target in maven.TARGETS:
        write(
            unit,
            path,
            f"class Entry {{\n    public void lockMarketPayOrder() {{\n        {target}\n    }}\n}}\n",
        )
    ddl = "\n".join(f"CREATE TABLE t{i} (\n  id INT\n) ENGINE=InnoDB;" for i in range(10))
    write(unit, fixtures.SCHEMA, ddl)
    monkeypatch.setattr(fixtures, "DDL_HASH", digest(ddl.encode()))
    return Sandbox(home, root, unit, lock, env)


def blocked_deps() -> M1aDeps:
    forbidden = Mock(side_effect=AssertionError("worker effects are forbidden"))
    return M1aDeps(
        probe=Mock(return_value=LabProbeResult(status="blocked", reasons=("mock_probe",))),
        bootstrap=forbidden,
        prepare_workspace=forbidden,
        instrument=forbidden,
        build=forbidden,
        run_trial=forbidden,
        cleanup=forbidden,
    )


@asynccontextmanager
async def browser(core: Core, *, enabled: bool = True) -> AsyncIterator[httpx.AsyncClient]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        config = BffConfig(port=listener.getsockname()[1])
    stop = asyncio.Event()
    server = asyncio.create_task(core.serve(stop, bff=config, bff_managed_m1a=enabled))
    try:
        await asyncio.wait_for(core.ready.wait(), 5)
        async with httpx.AsyncClient(base_url=config.origin, trust_env=False) as client:
            yield client
    finally:
        stop.set()
        await asyncio.wait_for(server, 10)


async def login(client: httpx.AsyncClient, sandbox: Sandbox) -> None:
    url = json.loads((sandbox.home / "bff.json").read_bytes())["bootstrap_url"]
    assert (await client.get(url)).status_code == 303
    session = (await client.get("/api/session")).json()
    client.headers.update(
        {"Origin": str(client.base_url).rstrip("/"), "X-CSRF-Token": session["csrf_token"]}
    )


async def preview(client: httpx.AsyncClient) -> str:
    response = await client.post(PLAN, json={"unit_id": UNIT})
    assert response.status_code == 200, response.text
    return str(response.json()["plan_digest"])


async def approve(client: httpx.AsyncClient, sha: str, key: str = APPROVE_KEY) -> dict[str, Any]:
    response = await client.post(APPROVALS, json={"plan_digest": sha, "request_id": key})
    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()
    return result


async def start(
    client: httpx.AsyncClient, approval: dict[str, Any], key: str = START_KEY
) -> httpx.Response:
    return await client.post(
        f"/api/workflow/runs/{approval['run_id']}/start",
        json={
            "plan_digest": approval["plan_digest"],
            "approval_id": approval["approval_id"],
            "request_id": key,
        },
    )


async def test_default_read_only_and_trusted_opt_in(sandbox: Sandbox) -> None:
    core = sandbox.core(blocked_deps())
    with pytest.raises(RunError, match="managed_m1a_requires_bff_and_workflow_config"):
        await core.serve(asyncio.Event(), bff_managed_m1a=True)

    async with browser(core, enabled=False) as client:
        await login(client, sandbox)
        assert (await client.post(PLAN, json={"unit_id": UNIT})).status_code == 404
        assert (await client.post(APPROVALS, json={})).status_code == 404
        assert (await client.get("/api/workflow/project")).status_code == 404

    async with browser(core) as client:
        assert (await client.get("/api/workflow/project")).status_code == 401
        assert (await client.post(PLAN, json={"unit_id": UNIT})).status_code == 401
        await login(client, sandbox)
        project = await client.get("/api/workflow/project")
        assert project.json() == {"root": str(sandbox.root), "unit_id": UNIT}
        for headers in (
            {"X-CSRF-Token": "wrong"},
            {"Origin": "http://127.0.0.1:1"},
            {"Host": "localhost"},
        ):
            assert (
                await client.post(PLAN, json={"unit_id": UNIT}, headers=headers)
            ).status_code == 403
        for body in (
            {"unit_id": "s-pay-mall-ddd"},
            *({"unit_id": UNIT, key: str(sandbox.root)} for key in ("root", "image_id", "command")),
        ):
            assert (await client.post(PLAN, json=body)).status_code == 422
        response = await client.post(PLAN, json={"unit_id": UNIT})
        assert response.status_code == 200, response.text
        doc = response.json()
        assert doc["plan_digest"] == await preview(client)
        plan = WorkflowPlan.model_validate_json(json.dumps(doc["plan"]))
        assert doc["plan_digest"] == plan_digest(plan) and not plan.blockers
        assert plan.unit.module_inventory[0].module_id == APP
        assert plan.scenario.entry.endswith("/lock_market_pay_order")
        assert {action.id for action in plan.actions} == {
            "environment",
            "fixture",
            "instrumentation",
            "execution",
        }
        assert "private-test-value" not in response.text and "mock-credential" not in response.text
        assert (await client.get("/api/runs")).json()["runs"] == []
        for route in ("cancel", "pause", "resume", "reconcile", "approvals/fake"):
            assert (await client.post(f"/api/runs/{'3' * 32}/{route}", json={})).status_code == 404
    assert not (sandbox.home / "state.sqlite3").exists() and not sandbox.lab.exists()


@pytest.mark.parametrize("bff", [False, True])
def test_cli_requires_explicit_bff_and_pinned_workflow(
    sandbox: Sandbox, bff: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["concuragent", "serve", "--root", str(sandbox.root), "--demo", "--bff-managed-m1a"]
    if bff:
        argv.append("--bff")
    monkeypatch.setattr(sys, "argv", argv)
    assert main() == 1
    assert ("--workflow-image-id" if bff else "--bff") in capsys.readouterr().err
    assert not sandbox.lab.exists()


async def test_invalid_fixture_has_read_only_plan_but_cannot_be_approved(sandbox: Sandbox) -> None:
    write(sandbox.unit, fixtures.SCHEMA, "not the pinned fixture")
    deps = blocked_deps()
    async with browser(sandbox.core(deps)) as client:
        await login(client, sandbox)
        response = await client.post(PLAN, json={"unit_id": UNIT})
        assert response.status_code == 200
        assert response.json()["plan"]["blockers"] == ["schema_drift"]
        refused = await client.post(
            APPROVALS,
            json={"plan_digest": response.json()["plan_digest"], "request_id": APPROVE_KEY},
        )
        assert refused.status_code == 409 and refused.json()["detail"] == "workflow_plan_blocked"
    assert not deps.probe.called and not sandbox.lab.exists()
    assert not (sandbox.home / "state.sqlite3").exists()


async def test_approval_and_start_have_durable_idempotency_and_run_frozen_source(
    sandbox: Sandbox,
) -> None:
    original = (sandbox.unit / "pom.xml").read_text(encoding="utf-8")
    modes: list[TrialMode] = []

    def prepare(source: Path, work: Path) -> str:
        assert sandbox.home in source.parents and source.name == UNIT
        # Editing the live tree after capture must not change what the worker uses.
        write(sandbox.unit, "pom.xml", "changed after the snapshot")
        assert (source / "pom.xml").read_text(encoding="utf-8") == original
        return materialize(source, work, maven=True)

    def build(work: Path, stage: Path, spec: BuildSpec, mode: TrialMode) -> BuildEvidence:
        assert spec.image == spec.image_digest == IMAGE and spec.observed_class_major == 52
        assert spec.observed_jvm_flags == ("-Dfixture.secret=private-test-value",)
        assert (work / "pom.xml").read_text(encoding="utf-8") == original
        stage.mkdir()
        raw = mode.encode()
        (stage / "app.jar").write_bytes(raw)
        return BuildEvidence(
            bundle=BuildBundle(key="b" * 64, sha=digest(raw)), class_major=52, maven_version="3.9.9"
        )

    def trial(
        _work: Path,
        _stage: Path,
        _run: str,
        _owner: str,
        _image: str,
        _bundle: BuildBundle,
        mode: TrialMode,
    ) -> TrialEvidence:
        modes.append(mode)
        return TrialEvidence(
            fixture_digest=GroupBuySuiteAdapter().fixture_digest(),
            observation=Observation(
                mode=mode,
                responses=["200 0000"] * (2 if mode == "serial" else 16),
                marks=(
                    []
                    if mode == "serial"
                    else [f"CA_MARK entry {i % 2}" for i in range(16)] + ["CA_MARK lock 1"]
                ),
                actual=EXPECTED,
                elapsed_ms=5,
                replica="caught_up",
                stock="0",
                reservation="leader",
                background_verified=True,
            ),
        )

    deps = M1aDeps(
        probe=Mock(return_value=LabProbeResult(status="ok", image_digest=IMAGE)),
        bootstrap=partial(bootstrap_lab, executor=lambda _: None),
        prepare_workspace=prepare,
        instrument=Mock(return_value=()),
        build=build,
        run_trial=trial,
        cleanup=Mock(),
    )
    core = sandbox.core(deps)
    async with browser(core) as client:
        await login(client, sandbox)
        sha = await preview(client)
        issued, repeated = await asyncio.gather(approve(client, sha), approve(client, sha))
        assert issued == repeated and issued["status"] == "approved"
        assert (await client.get(APPROVALS)).json() == [issued]
        assert (await client.get(f"/api/runs/{issued['run_id']}")).json()["status"] == "waiting"
        assert not sandbox.lab.exists()
        assert (
            await client.post(APPROVALS, json={"request_id": APPROVE_KEY, "plan_digest": "f" * 64})
        ).json()["detail"] == "request_id_conflict"
        other = await approve(client, sha, "4" * 32)
        assert (
            await start(client, dict(issued, approval_id=other["approval_id"]))
        ).status_code == 404
        assert (await start(client, dict(issued, plan_digest="f" * 64))).json()[
            "detail"
        ] == "stale_approval"
        a, b = await asyncio.gather(start(client, issued), start(client, issued))
        assert a.status_code == b.status_code == 200, (a.text, b.text)
        assert a.json()["run_id"] == b.json()["run_id"] == issued["run_id"]
        assert {a.json()["replayed"], b.json()["replayed"]} == {True, False}
        assert (await start(client, issued, "3" * 32)).json()["detail"] == "approval_consumed"
        assert (await start(client, other)).json()["detail"] == "request_id_conflict"
        assert core.workflow is not None and core.workflow.task is not None
        await asyncio.wait_for(asyncio.shield(core.workflow.task), 5)
        assert (await client.get(f"/api/runs/{issued['run_id']}/report")).json()[
            "cleanup_state"
        ] == "done"
        assert (await client.get(f"/api/workflow/approvals/{issued['run_id']}")).json()[
            "status"
        ] == "consumed"
        with pytest.raises(RunError, match="unknown_run"):
            await Client(sandbox.home).call("run.resume", run_id=issued["run_id"])

    async with browser(sandbox.core(deps)) as client:
        await login(client, sandbox)
        assert (await start(client, issued)).json() == {
            "run_id": issued["run_id"],
            "replayed": True,
        }
        assert (await approve(client, sha))["status"] == "consumed"
        after = (await client.get(f"{APPROVALS}/{issued['run_id']}")).json()
        assert after["plan"] == issued["plan"]
    assert modes == ["serial", "parallel"] and deps.probe.call_count == 1
    assert not (sandbox.lab / "unsettled").exists()
    async with database(sandbox.home) as db:
        assert not await db.execute_fetchall("SELECT * FROM model_calls")
        events = await db.execute_fetchall(
            "SELECT type FROM workflow_events WHERE run_id=? ORDER BY seq", (issued["run_id"],)
        )
        assert [row["type"] for row in events[:3]] == [
            "managed_plan_approved",
            "managed_workflow_admitted",
            "attempt_started",
        ]


@pytest.mark.parametrize("change", ["source", "image", "jvm", "lab", "artifacts", "expiry"])
async def test_stale_approval_cannot_dispatch(
    change: str, sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    deps = blocked_deps()
    core = sandbox.core(deps)
    async with browser(core) as client:
        await login(client, sandbox)
        sha = await preview(client)
        approved = await approve(client, sha)
        assert core.workflow is not None
        if change == "source":
            path = sandbox.unit / "pom.xml"
            path.write_bytes(path.read_bytes() + b"\n")
        elif change == "image":
            core.workflow.config = replace(core.workflow.config, image_id="sha256:" + "d" * 64)
        elif change == "jvm":
            core.workflow.config = replace(core.workflow.config, jvm_flags=("-Dother=true",))
        elif change == "lab":
            sandbox.env.write_text("LAB_PASSWORD=rotated", encoding="utf-8")
        elif change == "artifacts":
            core.workflow.artifacts = sandbox.home / "alternate-artifacts"
        else:
            future = workflow_browser.utc_now() + timedelta(minutes=11)
            monkeypatch.setattr(workflow_browser, "utc_now", lambda: future)
        response = await start(client, approved)
        assert response.status_code == 409
        assert response.json()["detail"] == (
            "stale_approval" if change == "expiry" else "stale_plan"
        )
        assert (await client.get(f"{APPROVALS}/{approved['run_id']}")).json()["status"] == "stale"
        if change != "expiry":
            assert (
                await client.post(APPROVALS, json={"plan_digest": sha, "request_id": "5" * 32})
            ).json()["detail"] == "stale_plan"
    assert not deps.probe.called and not sandbox.lab.exists()


async def test_admission_rolls_back_ticket_and_run_if_audit_insert_fails(
    sandbox: Sandbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deps = blocked_deps()
    core = sandbox.core(deps)
    async with browser(core) as client:
        await login(client, sandbox)
        approved = await approve(client, await preview(client))
        sandbox.lab.mkdir()
        with writer(sandbox.lab):
            assert (await start(client, approved)).json()["detail"] == "run_busy"

        original = WorkflowStore._append_event

        async def fail_admission(
            self, run_id, stage, task_id, event_type, status, refs, elapsed_ms=0
        ):
            if event_type == "managed_workflow_admitted":
                raise RunError("injected_admission_failure")
            return await original(
                self, run_id, stage, task_id, event_type, status, refs, elapsed_ms
            )

        with monkeypatch.context() as patch:
            patch.setattr(WorkflowStore, "_append_event", fail_admission)
            response = await start(client, approved)
            assert (
                response.status_code == 409
                and response.json()["detail"] == "injected_admission_failure"
            )
        assert (await client.get(f"{APPROVALS}/{approved['run_id']}")).json()[
            "status"
        ] == "approved"
        run = (await client.get(f"/api/runs/{approved['run_id']}")).json()
        assert run["status"] == "waiting" and not run["attempts"]
        assert not deps.probe.called and not (sandbox.lab / "unsettled").exists()
        assert (await start(client, approved)).status_code == 200
    assert deps.probe.call_count == 1


async def test_change_during_snapshot_copy_blocks_every_worker_effect(
    sandbox: Sandbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deps = blocked_deps()
    freeze = workflow_browser.freeze_source

    def drift(plan: WorkflowPlan, destination: Path) -> Path:
        path = sandbox.unit / "pom.xml"
        path.write_bytes(path.read_bytes() + b"\n")
        return freeze(plan, destination)

    monkeypatch.setattr(workflow_browser, "freeze_source", drift)
    core = sandbox.core(deps)
    async with browser(core) as client:
        await login(client, sandbox)
        approved = await approve(client, await preview(client))
        assert (await start(client, approved)).status_code == 200
        assert core.workflow is not None and core.workflow.task is not None
        await asyncio.wait_for(asyncio.shield(core.workflow.task), 5)
        run = f"/api/runs/{approved['run_id']}"
        assert (await client.get(run)).json()["status"] == "failed"
        assert "stale_plan" in (await client.get(f"{run}/events")).text
    assert not deps.probe.called and not (sandbox.lab / "unsettled").exists()
