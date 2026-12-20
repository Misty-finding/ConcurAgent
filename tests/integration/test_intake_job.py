import time

import pytest

from concuragent.app.control import approve
from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.intake import Citation, Proposal
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.intake import registry
from concuragent.execution import worker
from concuragent.reports.diagnosis import markdown
from concuragent.reports.session import query
from concuragent.runtime import session
from concuragent.runtime.start import start_agent
from concuragent.storage.db import database
from concuragent.storage.gc import collect_orphans

MANUAL = Proposal(
    schema_version=1,
    entry_id="t01",
    field="value:I",
    citations=(Citation(start=8, end=11), Citation(start=47, end=50)),
    reason="manual sample",
)


async def start(home, repo, *, preview=False):
    spec = AgentSpec(
        prompt="Assess shared writes",
        model="manual",
        endpoint="https://offline.invalid",
        intake=registry.REGISTRY["jvm-demo"][2],
        intake_manual=MANUAL,
        intake_plan_only=preview,
    )
    key = await start_agent(home, repo, spec, tokens=40000, turns=5)
    await session.execute(home, key)
    return key, await query(home, key)


async def test_wait_approve_worker_collect_replay_once(tmp_path, repo, local_tools, monkeypatch):
    local_tools.mode = "truncated"

    async def offline_supervisor(home, log, job_id):
        await worker.process(home, job_id)

    monkeypatch.setattr(session, "supervise", offline_supervisor)
    key, pending = await start(tmp_path, repo)
    assert pending["status"] == "waiting"
    assert pending["approval"]["intake"]["proposal"] == MANUAL.model_dump(mode="json")
    assert pending["real_requests"] == 0
    assert not local_tools.calls
    await session.execute(tmp_path, key)
    assert (await query(tmp_path, key))["calls"] == pending["calls"]
    await approve(tmp_path, key, pending["approval"]["action_hash"], "allow")
    await session.execute(tmp_path, key)
    report = await query(tmp_path, key, "report")
    assert report["status"] == "completed"
    assert report["recomputed"] == "inconclusive"
    assert "capture · 执行 returned · 质量 incomplete" in markdown(report)
    assert len(report["calls"]) == 2
    trial = report["experiments"][0]["trials"][1]
    assert (trial["execution"], trial["quality"], trial["coverage"]) == (
        "returned",
        "incomplete",
        "not_checked",
    )
    assert report["experiments"][0]["citations"] == [
        {"start": 8, "end": 11},
        {"start": 47, "end": 50},
    ]
    assert local_tools.calls == ["javac", "control", "capture"]
    job = report["experiments"][0]["job_id"]
    with pytest.raises(RunError, match="job_unavailable"):
        await worker.process(tmp_path, job)
    assert (await query(tmp_path, key, "report")) == report
    async with database(tmp_path) as db:
        rows = await db.execute_fetchall("SELECT consumed FROM wakeups WHERE job_id=?", (job,))
        assert [row[0] for row in rows] == [1]
    await collect_orphans(tmp_path)
    assert (await query(tmp_path, key, "report")) == report


async def test_ticket_expired_after_queue_preserves_unstarted_pair(
    tmp_path,
    repo,
    local_tools,
    monkeypatch,
):
    async def expired_supervisor(home, log, job_id):
        await log.db.execute(
            "UPDATE approvals SET expires=? WHERE run_id=?", (time.time() - 1, log.id)
        )
        await worker.process(home, job_id)

    monkeypatch.setattr(session, "supervise", expired_supervisor)
    key, pending = await start(tmp_path, repo)
    await approve(tmp_path, key, pending["approval"]["action_hash"], "allow")
    await session.execute(tmp_path, key)
    report = await query(tmp_path, key, "report")
    pair = report["experiments"][0]
    assert pair["reason"] == "approval_stale"
    assert {r["execution"] for r in pair["trials"]} == {"not_started"}
    assert not local_tools.calls


@pytest.mark.parametrize("preview", [False, True])
async def test_expired_or_preview_never_gets_a_worker(tmp_path, repo, local_tools, preview):
    key, pending = await start(tmp_path, repo, preview=preview)
    await approve(tmp_path, key, pending["approval"]["action_hash"], "allow")
    if not preview:
        async with database(tmp_path) as db:
            await db.execute(
                "UPDATE approvals SET expires=? WHERE run_id=?", (time.time() - 1, key)
            )
    await session.execute(tmp_path, key)
    stopped = await query(tmp_path, key)
    assert stopped["error"] == ("intake_plan_only" if preview else "approval_stale")
    assert "jobs" not in stopped and not local_tools.calls
