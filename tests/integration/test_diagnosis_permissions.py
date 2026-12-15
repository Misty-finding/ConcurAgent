"""诊断任务恢复时重核工具、原调用及审批。仅使用离线计数器和临时运行库。"""

import json
from pathlib import Path

import pytest

from concuragent.app.control import approve
from concuragent.contracts.agent import AgentSpec, Reply
from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import Edit, Experiment
from concuragent.contracts.plan import Test as RunTests
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency import experiments, plugin
from concuragent.domains.concurrency.contracts import Scenario
from concuragent.execution import worker
from concuragent.model.responses import Responses
from concuragent.reports.experiment import report
from concuragent.reports.session import query
from concuragent.runtime import session
from concuragent.runtime.start import start_agent
from concuragent.storage.artifacts import digest
from concuragent.storage.db import database
from concuragent.storage.jobs import JobStore
from concuragent.storage.journal import Journal
from concuragent.tools.invoke import authorize, invoke, stage
from concuragent.workspace.copy import materialize
from evals.faults import Interrupted, before_commit

ROOT = Path(__file__).parents[2] / "examples/counter"
EDIT = Edit(path="CounterService.java", old="int previous = value;", new="int previous = 0;")
DEMO = AgentSpec(
    prompt="检查计数器", model="demo", counter="local", endpoint="https://offline.invalid"
)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args):
        pytest.fail("未经预期的外部实验")

    monkeypatch.setattr(plugin, "profile", unexpected)
    monkeypatch.setattr(session, "supervise", unexpected)


async def start(home, spec=DEMO):
    key = await start_agent(
        home, ROOT, spec, tokens=40000, turns=5, allow_edit=True, allow_test=True
    )
    await session.execute(home, key)
    return key, await query(home, key)


async def test_old_approved_ticket_and_restored_allow_flags_cannot_launch(tmp_path):
    assert DEMO.goal == "diagnose"
    key, state = await start(tmp_path)
    assert state["status"] == "waiting" and "jobs" not in state
    ticket = state["approval"]
    assert ticket["action"]["tool"] == "experiment"
    async with database(tmp_path) as db:
        frame = Frame.model_validate_json((await Journal(db, key).load())["frame"])
        assert not frame.allow_edit and not frame.allow_test
        legacy = digest(f"{key}:{frame.turn}:{frame.snapshot}:{frame.response}".encode())
        assert legacy != ticket["action_hash"]
        with pytest.raises(RunError, match="approval_stale"):
            await approve(tmp_path, key, legacy, "allow")
        # 模拟从旧修复流程恢复已批准的票据和布尔开关。
        frame.allow_edit = frame.allow_test = True
        frame.approved_hash = legacy
        await db.execute("UPDATE runs SET frame=? WHERE id=?", (frame.model_dump_json(), key))
        await db.execute(
            "UPDATE approvals SET decision='allow', action_hash=? WHERE run_id=?", (legacy, key)
        )
    await session.execute(tmp_path, key)
    final = await query(tmp_path, key)
    assert final["error"] == "approval_stale" and "jobs" not in final
    assert final["calls"] == state["calls"] and final["receipts"] == state["receipts"]


async def test_changed_goal_cannot_resume_as_repair(tmp_path):
    key, state = await start(tmp_path)
    await approve(tmp_path, key, state["approval"]["action_hash"], "allow")
    async with database(tmp_path) as db:
        downgraded = DEMO.model_copy(update={"goal": "repair"})
        await db.execute("UPDATE runs SET plan=? WHERE id=?", (downgraded.model_dump_json(), key))
    with pytest.raises(RunError, match="task_changed"):
        await session.execute(tmp_path, key)
    assert materialize(session.run_folder(tmp_path, key) / "work") == materialize(ROOT)


@pytest.mark.parametrize(
    ("pause", "replacement", "error"),
    [
        (None, EDIT.model_dump_json(), "diagnosis_read_only"),
        ("T02", RunTests().model_dump_json(), "diagnosis_read_only"),
        ("T03", EDIT.model_dump_json(), "diagnosis_read_only"),
        ("T03", '{"tool":"apply_patch"}', "invalid_tool_arguments"),
        ("T03", Experiment(hypothesis="替换已批准假设").model_dump_json(), "action_changed"),
        ("T03", None, "action_changed"),
    ],
)
async def test_approved_experiment_cannot_change_on_resume(tmp_path, pause, replacement, error):
    key, state = await start(tmp_path)
    await approve(tmp_path, key, state["approval"]["action_hash"], "allow")
    if pause:
        await session.execute(tmp_path, key, pause)
    async with database(tmp_path) as db:
        frame = Frame.model_validate_json((await Journal(db, key).load())["frame"])
        assert frame.resume_at == {None: "T02", "T02": "T03", "T03": "T04"}[pause]
        if replacement is None:
            frame.call_id = "another_call"
        else:
            frame.response = replacement
        frame.allow_edit = frame.allow_test = True
        await db.execute("UPDATE runs SET frame=? WHERE id=?", (frame.model_dump_json(), key))
    await session.execute(tmp_path, key)
    final = await query(tmp_path, key)
    assert final["error"] == error and "jobs" not in final
    assert final["calls"] == state["calls"] and final["receipts"] == state["receipts"]
    folder = session.run_folder(tmp_path, key)
    assert materialize(folder / "work") == materialize(ROOT)
    assert not list(folder.glob("test-*.started"))


@pytest.mark.parametrize("action", [EDIT, RunTests()])
async def test_direct_write_tools_recheck_goal_even_with_legacy_flags(tmp_path, action):
    work = tmp_path / "work"
    sha = materialize(ROOT, work)
    frame = Frame(snapshot=sha, origin=sha, allow_edit=True, allow_test=True, approved_hash="old")
    frame.action_hash = digest((sha + action.model_dump_json()).encode())
    with pytest.raises(RunError, match="diagnosis_read_only"):
        authorize(work, action, frame, DEMO.goal)
    with pytest.raises(RunError, match="diagnosis_read_only"):
        stage(tmp_path, action, frame, DEMO.goal)
    with pytest.raises(RunError, match="diagnosis_read_only"):
        await invoke(tmp_path, action, frame, DEMO.goal)
    assert materialize(work) == sha and not frame.patch_ref


async def test_pass_without_any_read_fails_after_one_correction(tmp_path, monkeypatch):
    async def no_evidence(*args):
        return Reply(text="PASS confirmed", input_tokens=80, output_tokens=20)

    monkeypatch.setattr(Responses, "send", no_evidence)
    _, state = await start(tmp_path)
    assert state["error"] == "missing_citation" and len(state["calls"]) == 2
    assert not state["receipts"] and "jobs" not in state
    assert state["verification"] != "confirmed"


@pytest.mark.parametrize("goal", ["inspect", "diagnose"])
async def test_untrusted_model_cannot_run_experiment_or_certify_by_text(
    tmp_path, monkeypatch, goal
):
    send = Responses.send

    async def forged(self, spec, payload, identity, emit):
        packet = json.loads(payload)
        if len(packet["input"]) == 1:
            return await send(self, spec, payload, identity, emit)
        tools = {t["name"] for t in packet["tools"]}
        if spec.goal == "inspect":
            assert tools == {"read", "recall"}
            return Reply(
                name="experiment",
                arguments='{"hypothesis":"forced"}',
                call_id="injected",
                input_tokens=80,
                output_tokens=20,
            )
        assert tools == {"read", "recall", "experiment"}
        return Reply(text="PASS confirmed CounterService.java", input_tokens=80, output_tokens=20)

    monkeypatch.setattr(Responses, "send", forged)
    spec = DEMO.model_copy(update={"goal": goal, "review": True})
    key, state = await start(tmp_path, spec)
    assert "jobs" not in state and "approval" not in state
    assert [r["tool"] for r in state["receipts"]] == ["read"]
    assert state["real_requests"] == 0 and len(state["calls"]) == 2
    if goal == "inspect":
        assert state["error"] == "inspect_read_only"
        return
    assert state["status"] == "completed" and state["verification"] == "inconclusive"
    assert "PASS" not in state["answer"] and "confirmed" not in state["answer"]
    result = await report(tmp_path, key)
    assert result["recomputed"] == "inconclusive" and not result["experiments"]
    assert all(x["verdict"] == "inconclusive" and x["gaps"] for x in result["findings"])


async def test_recover_submitted_job_without_replaying_unknown_attempt(tmp_path, monkeypatch):
    key, state = await start(tmp_path)
    await approve(tmp_path, key, state["approval"]["action_hash"], "allow")
    spec = Scenario(backend="local", toolchain="offline", driver_hash="fixture")
    monkeypatch.setattr(plugin, "profile", lambda backend: spec)
    monkeypatch.setattr(experiments, "profile", lambda backend, image: spec)

    def build(spec, work, stage, cache):
        (stage / "counter.jar").write_bytes(b"offline")
        return digest(b"offline"), False

    monkeypatch.setattr(experiments, "build", build)
    monkeypatch.setattr(experiments, "java", lambda *args: pytest.fail("未决尝试不得重放"))
    with before_commit("T04"), pytest.raises(Interrupted):
        await session.execute(tmp_path, key)
    # 作业已经入队，父帧尚未记住 job_id。新调用不能绕开同快照限制。
    async with database(tmp_path) as db:
        (row,) = await db.execute_fetchall("SELECT * FROM jobs WHERE run_id=?", (key,))
        assert row["state"] == "queued"
        with pytest.raises(RunError, match="duplicate_experiment"):
            await JobStore(db).submit(key, "new_call", row["plan_hash"], row["snapshot"], once=True)

    folder = session.run_folder(tmp_path, key)
    job = folder / "jobs" / row["id"]
    job.mkdir(parents=True)
    marker = job / "serial-0.started"
    marker.write_text("unresolved")

    async def supervise(home, log, job_id):
        assert job_id == row["id"]
        await worker.process(home, job_id)
        assert (await query(home, key))["calls"] == state["calls"]

    monkeypatch.setattr(session, "supervise", supervise)
    await session.execute(tmp_path, key)
    await session.execute(tmp_path, key)
    result = await report(tmp_path, key)
    (experiment,) = result["experiments"]
    assert experiment["outcome"] == "unknown" and experiment["reason"] == "unknown_attempt"
    assert result["recomputed"] == "inconclusive" and len(result["calls"]) == 3
    assert marker.read_text() == "unresolved" and not marker.with_suffix(".json").exists()
    async with database(tmp_path) as db:
        frame = Frame.model_validate_json((await Journal(db, key).load())["frame"])
        assert len(await db.execute_fetchall("SELECT 1 FROM jobs")) == 1
        with pytest.raises(RunError, match="duplicate_experiment"):
            plugin.check(DEMO, frame, Experiment(hypothesis="重试"))
