"""四处受限读取 → 审批 → 真实队列与持久化 worker → 参考编辑与重新验证。"""

import asyncio
import json
from pathlib import Path

import pytest

from concuragent.app.control import approve
from concuragent.app.daemon import Core
from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import Experiment, Read, Receipt
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency import plugin
from concuragent.domains.concurrency.business import contract, maven, oracle, project, source
from concuragent.execution import worker
from concuragent.reports.session import query
from concuragent.runtime import session
from concuragent.runtime.start import start_agent
from concuragent.storage.artifacts import digest, get
from concuragent.storage.db import database
from concuragent.workspace.copy import materialize


@pytest.fixture
def market(tmp_path: Path):
    root = tmp_path / "market"
    for path, symbol in project.FOCUS.items():
        target = root / path
        target.parent.mkdir(parents=True)
        text = symbol + "\n"
        if path == source.REPO:
            text += "        " + source.ANCHOR + "\n"
        target.write_text(text, encoding="utf8")
    (root / "pom.xml").write_text(
        "<project><artifactId>group-buy-market</artifactId>"
        "<modules><module>group-buy-market-app</module></modules></project>"
    )
    (root / "group-buy-market-app/pom.xml").write_text(
        "<project><artifactId>group-buy-market-app</artifactId>"
        "<mainClass>cn.bugstack.Application</mainClass></project>"
    )
    (root / "private.env").write_text("excluded")
    return root


def simulate(work, job, spec, snapshot, sha, emit, stopped):
    assert not stopped() and not (work / "private.env").exists()
    bad = "isHeldByCurrentThread" in (work / source.REPO).read_text()
    result = contract.Result(
        job_id=job.name,
        snapshot=snapshot,
        scenario=spec,
        contract_hash=sha,
        outcome="violated" if bad else "passed",
        cleanup=True,
        sql=source.Statement(text_hash="sql", dynamic=False),
    )
    for mark, path in (("entry", source.ENTRY), ("lock", source.LOCK)):
        result.probes.append(
            maven.Anchor(path=path, mark=mark, line=1, mapped_line=2, calls=(), source_hash="hash")
        )
    for mode in ("serial", "parallel"):
        emit("E10")
        serial = mode == "serial"
        attempt = digest((job.name + mode).encode())[:32]
        result.trials.append(
            contract.Sample(
                attempt_id=attempt,
                scope=contract.fixtures.scope(job.parent.parent.name, attempt),
                snapshot=snapshot,
                contract_hash=sha,
                build=maven.Bundle(sha=digest(attempt.encode()), key=attempt),
                data=oracle.Observation(
                    mode=mode,
                    responses=["200 0000"] * (2 if serial else 16),
                    marks=(
                        []
                        if serial
                        else [f"CA_MARK entry {i%8}" for i in range(16)] + ["CA_MARK lock 1"]
                    ),
                    elapsed_ms=50,
                    replica="lag",
                    stock="0",
                    reservation="leader",
                    actual=oracle.State(orders=1, teams=1, locks=2 if bad and not serial else 1),
                    background_verified=True,
                ),
            )
        )
    emit("E14")
    return result


def demo(case="injected"):
    return AgentSpec(
        prompt="验证幂等性",
        model="business-demo",
        business=case,
        goal="repair",
        endpoint="https://offline.invalid",
        review=True,
    )


async def test_business_approval_resume_and_matching_calls(tmp_path, market, monkeypatch):
    home = tmp_path / "state"
    before = materialize(market, maven=True)
    key = await start_agent(home, market, demo(), tokens=40000, turns=9)
    calls = []

    async def supervise(state, log, job):
        paused = await query(state, key)
        calls.append(len(paused["calls"]))
        assert paused["waiting"] == "job" and paused["status"] == "waiting"
        await worker.process(state, job)
        assert len((await query(state, key))["calls"]) == calls[-1]

    monkeypatch.setattr(
        contract,
        "plan",
        lambda case: contract.Business(
            case=case, image="builder", runtime="runtime", driver_hash="v1"
        ),
    )
    monkeypatch.setattr(session, "supervise", supervise)
    monkeypatch.setattr(worker, "business_experiment", simulate)
    for tool in ("experiment", "edit", "experiment"):
        await session.execute(home, key)
        state = await query(home, key)
        approval = state["approval"]
        assert approval["action"]["tool"] == tool
        await approve(home, key, approval["action_hash"], "allow")
    await session.execute(home, key)
    assert calls == [5, 7]
    final = await query(home, key)
    assert final["status"] == "completed" and final["verification"] == "verified"
    assert final["revision"] == before == materialize(market, maven=True)
    assert [r["exit_code"] for r in final["receipts"] if r["tool"] == "experiment"] == [1, 0]
    assert len(final["calls"]) == 9 and final["calls"][-1]["role"] == "review"
    assert final["real_requests"] == 0 and final["budget"]["used"] == 900
    async with database(home) as db:
        rows = await db.execute_fetchall("SELECT request_hash FROM model_calls ORDER BY turn")
        assert not await db.execute_fetchall("SELECT 1 FROM wakeups WHERE consumed=0")
    objects = session.run_folder(home, key) / "objects"
    for i, row in enumerate(rows[1:-1], 1):
        packet = json.loads(get(objects, row[0]))
        _, call, output = packet["input"]
        assert call["call_id"] == output["call_id"] == f"gb_{i}"
        assert json.loads(output["output"])["turn"] == i
    assert len(json.loads(get(objects, rows[-1][0]))["input"]) == 1


async def test_budget_stops_before_trial_and_rejects_wrong_module(tmp_path, market):
    home = tmp_path / "home"
    key = await start_agent(home, market, demo("original"), tokens=40000, turns=3)
    await session.execute(home, key)
    state = await query(home, key)
    assert state["error"] == "turn_limit" and "jobs" not in state
    (market / "pom.xml").write_text("<project/>")
    with pytest.raises(RunError, match="invalid_maven_project"):
        await start_agent(home, market, demo(), tokens=40000, turns=10)


def test_business_requires_scope_reads_and_a_current_violation():
    spec = demo()
    f = Frame(origin="a", snapshot="a")
    with pytest.raises(RunError, match="outside_business_scope"):
        plugin.check(spec, f, Read(path="pom.xml"))
    with pytest.raises(RunError, match="read_before_trial"):
        plugin.check(spec, f, Experiment(hypothesis="test"))
    f.history = [
        Receipt(turn=1, tool="read", before="a", after="a", path=p, ref="r", preview="")
        for p in project.FOCUS
    ]
    f.history.append(
        Receipt(turn=5, tool="experiment", before="a", after="a", exit_code=2, ref="r", preview="")
    )
    with pytest.raises(RunError, match="reproduce_before_edit"):
        plugin.check(spec, f, source.repair())
    with pytest.raises(RunError, match="duplicate_experiment"):
        plugin.check(spec, f, Experiment(hypothesis="retry"))
    with pytest.raises(ValueError):
        AgentSpec.model_validate({**spec.model_dump(), "counter": "docker"})


async def test_business_rpc_cannot_silently_start_a_lab_job(tmp_path, market):
    core = Core(tmp_path / "state", market, "demo", "https://offline.invalid", 40000, 8)
    params = dict(prompt="lock order", client_key="client", business="original")
    task = await core.dispatch("run.start", params)
    await asyncio.gather(*core.pending.values())
    assert await core.dispatch("run.start", params) == task
    key = task["run_id"]
    state = await core.dispatch("run.status", {"run_id": key})
    assert state["status"] == "waiting" and "jobs" not in state
    assert [row["path"] for row in state["receipts"]] == list(project.FOCUS)
    await core.dispatch(
        "approval.resolve",
        dict(run_id=key, action_hash=state["approval"]["action_hash"], decision="deny"),
    )
    await asyncio.gather(*core.pending.values())
    result = await query(core.home, key)
    assert result["error"] == "approval_denied" and "jobs" not in result
    assert len(result["calls"]) == 5 and result["real_requests"] == 0


async def test_diagnose_approved_violation_closes_without_edit(tmp_path, market, monkeypatch):
    """仅模拟外部观测。审批、队列、worker、重启、回执和报告走生产代码。"""
    from concuragent.reports.experiment import markdown, report

    home = tmp_path / "state"
    before = materialize(market, maven=True)
    spec = AgentSpec.model_validate({**demo().model_dump(), "goal": "diagnose"})
    key = await start_agent(home, market, spec, tokens=40000, turns=6, allow_edit=True)
    folder = session.run_folder(home, key)
    frozen = materialize(folder / "work")
    jobs = []

    async def supervise(state, log, job):
        paused = await query(state, key)
        assert paused["waiting"] == "job" and len(paused["calls"]) == 5
        jobs.append(job)
        await worker.process(state, job)
        assert (await query(state, key))["calls"] == paused["calls"]

    monkeypatch.setattr(
        contract,
        "plan",
        lambda case: contract.Business(
            case=case, image="builder", runtime="runtime", driver_hash="v1"
        ),
    )
    monkeypatch.setattr(session, "supervise", supervise)
    monkeypatch.setattr(worker, "business_experiment", simulate)
    await session.execute(home, key)
    state = await query(home, key)
    assert [r["path"] for r in state["receipts"]] == list(project.FOCUS)
    assert state["approval"]["action"]["tool"] == "experiment" and "jobs" not in state
    await session.execute(home, key)
    assert (await query(home, key))["calls"] == state["calls"] and not jobs
    await approve(home, key, state["approval"]["action_hash"], "allow")
    await session.execute(home, key)
    await session.execute(home, key)
    final = await query(home, key)
    assert final["status"] == "completed" and final["verification"] == "candidate", final["error"]
    assert len(jobs) == 1 and [r["tool"] for r in final["receipts"]] == ["read"] * 4 + [
        "experiment"
    ]
    assert final["revision"] == frozen == materialize(folder / "work")
    assert before == materialize(market, maven=True)
    assert len(final["calls"]) == 6 and final["real_requests"] == 0
    assert final["budget"]["used"] == 600 and not final["budget"]["held"]
    async with database(home) as db:
        rows = await db.execute_fetchall("SELECT request_hash FROM model_calls ORDER BY turn")
        assert not await db.execute_fetchall("SELECT 1 FROM wakeups WHERE consumed=0")
    for i, row in enumerate(rows):
        packet = json.loads(get(folder / "objects", row[0]))
        assert {t["name"] for t in packet["tools"]} == {"read", "recall", "experiment"}
        if i:
            _, call, output = packet["input"]
            assert call["call_id"] == output["call_id"] == f"gb_{i}"
            assert json.loads(output["output"])["turn"] == i
    data = await report(home, key)
    assert data["recomputed"] == "candidate" and data["experiments"][0]["outcome"] == "violated"
    assert data["schema_version"] == 1 and data["evidence_index"]["run_id"] == key
    finding, race, atomic = data["findings"]
    assert finding["claim"] == "business_concurrency" and finding["verdict"] == "candidate"
    assert race["verdict"] == atomic["verdict"] == "inconclusive"
    assert finding["gaps"] and finding["counter_evidence"] and finding["recipe"]
    assert "人工注入" in markdown(data) and "candidate" in markdown(data)
    core = Core(home, market, spec.model, spec.endpoint, 40000, 6)
    assert await core.dispatch("report.get", {"run_id": key}) == data
    ref = data["experiments"][0]["result_ref"]
    (folder / "objects" / ref).write_bytes(b"{}")
    with pytest.raises(RunError, match="corrupt_artifact"):
        await report(home, key)
