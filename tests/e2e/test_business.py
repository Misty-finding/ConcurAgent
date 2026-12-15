"""只在明确提供受信业务输入的本地 Docker 主机运行。"""

import asyncio
import os
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest

from concuragent.app.control import approve, cancel
from concuragent.contracts.agent import AgentSpec
from concuragent.domains.concurrency.business import fixtures
from concuragent.domains.concurrency.business.contract import plan
from concuragent.domains.concurrency.business.experiment import experiment
from concuragent.reports.experiment import report
from concuragent.reports.session import query
from concuragent.runtime.session import execute, run_folder
from concuragent.runtime.start import start_agent
from concuragent.workspace.copy import materialize

pytestmark = pytest.mark.docker


@pytest.fixture
def market():
    root = os.environ.get("CONCURAGENT_BUSINESS_ROOT")
    if not root:
        pytest.skip("set CONCURAGENT_BUSINESS_ROOT to the trusted group-buy-market module")
    return Path(root)


def test_dirty_business_fixture(tmp_path, market):
    work = tmp_path / "work"
    snapshot = materialize(market, work, maven=True)
    job = tmp_path / "jobs" / uuid4().hex
    job.mkdir(parents=True)
    spec = plan("dirty")
    nodes = []
    result = experiment(work, job, spec, snapshot, spec.fingerprint, nodes.append, lambda: False)
    assert result.outcome == "invalid" and result.reason == "dirty_initial_state", result
    assert result.cleanup and "E10" not in nodes
    obs = result.trials[0].data
    assert obs.initial.teams == obs.initial.locks == 1 and obs.actual is None
    assert not obs.responses and obs.verdict == "invalid"
    owner = (job / "serial.started").read_text()
    name = fixtures.scope(tmp_path.name, owner)
    assert not (fixtures.LEASES / (name + ".env")).exists()
    assert materialize(work) == snapshot


async def start(home, root, case):
    spec = AgentSpec(
        prompt="验证同单号重试",
        goal="diagnose",
        model="business-demo",
        endpoint="https://offline.invalid",
        business=case,
        seconds=1800,
    )
    key = await start_agent(home, root, spec, tokens=40000, turns=6)
    await execute(home, key)
    state = await query(home, key)
    assert "jobs" not in state and state["approval"]["action"]["tool"] == "experiment"
    await approve(home, key, state["approval"]["action_hash"], "allow")
    return key


@pytest.mark.parametrize("case", ["original", "injected"])
async def test_business_agent_lab(tmp_path, market, case):
    original = materialize(market, maven=True)
    key = await start(tmp_path, market, case)
    await execute(tmp_path, key)
    data = await report(tmp_path, key)
    jobs = data["experiments"]
    assert data["status"] == "completed", [(j["outcome"], j["reason"]) for j in jobs]
    expected = "passed" if case == "original" else "violated"
    assert [j["outcome"] for j in jobs] == [expected]
    assert data["recomputed"] == ("not_reproduced" if case == "original" else "candidate")
    assert [r["tool"] for r in data["receipts"]] == ["read"] * 4 + ["experiment"]
    assert data["real_requests"] == 0 and len(data["calls"]) == 6
    assert materialize(market, maven=True) == original == data["evidence_index"]["input_snapshot"]
    assert data["revision"] == data["evidence_index"]["snapshot"]
    assert (original == data["revision"]) == (case == "original")
    for j in jobs:
        assert j["cleanup"] and j["nodes"][-1] == "E14"
        serial, parallel = j["trials"]
        assert serial["verdict"] == "passed"
        assert parallel["entry_hits"] == 16 and parallel["threads"] >= 2
        for sample in j["trials"]:
            assert all(r == "200 0000" for r in sample["data"]["responses"])
            assert not (fixtures.LEASES / (sample["scope"] + ".env")).exists()


def running(attempt):
    return subprocess.check_output(
        ["docker", "ps", "-aq", "--filter", f"label=concuragent.attempt={attempt}"]
    ).strip()


async def test_cancel_running_business_container(tmp_path, market):
    key = await start(tmp_path, market, "original")
    task = asyncio.create_task(execute(tmp_path, key))
    try:
        async with asyncio.timeout(300):
            while True:
                state = await query(tmp_path, key)
                assert not task.done(), state.get("error")
                if state.get("jobs") and state["jobs"][0]["stage"] == "E05":
                    job = state["jobs"][0]["id"]
                    marker = run_folder(tmp_path, key) / "jobs" / job / "serial.started"
                    owner = marker.read_text()
                    if await asyncio.to_thread(running, owner):
                        break
                await asyncio.sleep(0.4)
    finally:
        if not task.done():
            await cancel(tmp_path, key)
        await task
    data = await report(tmp_path, key)
    assert data["status"] == "cancelled" and len(data["calls"]) == 5
    assert data["recomputed"] == "inconclusive" and data["real_requests"] == 0
    result = data["experiments"][0]
    assert result["outcome"] == "cancelled" and result["cleanup"] and "E10" not in result["nodes"]
    assert not await asyncio.to_thread(running, owner)
    assert not (fixtures.LEASES / (fixtures.scope(key, owner) + ".env")).exists()
