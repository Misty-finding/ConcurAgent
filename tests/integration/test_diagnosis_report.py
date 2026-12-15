"""离线锁单验收。固定外部回执，使用真实审批、作业、签收与内容寻址工件。"""

import asyncio
import json
import os

import pytest

from concuragent.app.control import approve, cancel
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.business import contract
from concuragent.execution import supervisor, worker
from concuragent.reports.experiment import markdown, report
from concuragent.reports.session import query
from concuragent.runtime import session
from concuragent.runtime.start import start_agent
from concuragent.storage.artifacts import get, put
from concuragent.storage.db import database
from concuragent.storage.gc import collect_orphans
from concuragent.storage.journal import Journal
from evals.faults import Interrupted
from tests.integration import test_business_agent as business

market = business.market


@pytest.fixture
def offline(tmp_path, market, monkeypatch):
    home = tmp_path / "state"

    async def supervise(root, log, job):
        await worker.process(root, job)

    monkeypatch.setattr(
        contract,
        "plan",
        lambda case: contract.Business(
            case=case, image="builder", runtime="runtime", driver_hash="v1"
        ),
    )
    monkeypatch.setattr(worker, "business_experiment", business.simulate)
    monkeypatch.setattr(session, "supervise", supervise)

    async def launch(case="original"):
        spec = business.demo(case).model_copy(update={"goal": "diagnose"})
        key = await start_agent(home, market, spec, tokens=40000, turns=6)
        await session.execute(home, key)
        waiting = await query(home, key)
        await approve(home, key, waiting["approval"]["action_hash"], "allow")
        await session.execute(home, key)
        return home, key

    return launch


async def test_replay_and_scoped_evidence_after_gc(offline):
    home, first = await offline()
    _, other = await offline("injected")
    data = await report(home, first)
    assert data["status"] == "completed" and data["recomputed"] == "not_reproduced"
    assert data["verification"] == data["reviews"][0]["verdict"] == "not_reproduced"
    assert data["experiments"][0]["outcome"] == "passed"
    assert "not_reproduced" in markdown(data)
    idx = data["evidence_index"]
    assert idx["variant"] == "original" and idx["run_id"] == first
    assert idx["result_ref"] in idx["input_refs"] and len(idx["locations"]) == 4
    objects = session.run_folder(home, first) / "objects"
    orphan = put(objects, "unreferenced")
    for item in objects.iterdir():
        os.utime(item, (1, 1))
    assert await collect_orphans(home, days=1) >= 1
    assert not (objects / orphan).exists()
    assert await report(home, first) == data
    assert (await report(home, other))["recomputed"] == "candidate"
    for ref in (data["diagnosis_ref"], idx["result_ref"]):
        # 即使另一运行目录里存在相同内容，也必须先验证索引所属运行。
        put(session.run_folder(home, other) / "objects", get(objects, ref))
        with pytest.raises(RunError, match="unknown_receipt"):
            await query(home, other, "evidence", ref=ref)
        raw = await query(home, first, "evidence", ref=ref)
        assert raw["text"] == get(objects, ref)


@pytest.mark.parametrize(
    "mutation,error",
    [
        ("ticket", "approval_stale"),
        ("goal", "task_changed"),
        ("case", "task_changed"),
        ("decision", "approval_stale"),
        ("receipt", "receipt_mismatch"),
        ("verification", "assertion_mismatch"),
        ("pass", "assertion_mismatch"),
        ("finding", "assertion_mismatch"),
        ("source", "missing_artifact"),
        ("scope", "unbound_observation"),
        ("primary", "assertion_mismatch"),
        ("summary", "assertion_mismatch"),
    ],
)
async def test_offline_report_rejects_rehashed_forgery(offline, mutation, error):
    home, key = await offline()
    objects = session.run_folder(home, key) / "objects"
    async with database(home) as db:
        frame = json.loads((await Journal(db, key).load())["frame"])
        assert frame["verification"] == "not_reproduced"
        item = frame["history"][-1]
        if mutation in {"goal", "case"}:
            plan = json.loads((await Journal(db, key).load())["plan"])
            plan.update({"goal": "repair"} if mutation == "goal" else {"business": "injected"})
            await db.execute("UPDATE runs SET plan=? WHERE id=?", (json.dumps(plan), key))
        elif mutation == "ticket":
            await db.execute("UPDATE approvals SET action_hash='old' WHERE run_id=?", (key,))
        elif mutation == "decision":
            await db.execute("UPDATE approvals SET decision='deny' WHERE run_id=?", (key,))
        elif mutation == "receipt":
            item["hypothesis"] = "改写假设"
        elif mutation == "verification":
            frame["verification"] = "confirmed"
        elif mutation == "pass":
            frame["diagnosis_ref"] = put(objects, "PASS")
        elif mutation == "finding":
            forged = json.loads(get(objects, frame["diagnosis_ref"]))
            forged["findings"][0]["verdict"] = forged["reviews"][0]["verdict"] = "confirmed"
            frame["diagnosis_ref"] = put(
                objects, json.dumps(forged, separators=(",", ":"), ensure_ascii=False)
            )
            frame["verification"] = "confirmed"
        elif mutation == "source":
            (objects / frame["history"][0]["ref"]).unlink()
        else:
            # 同时更新父帧和持久化回执，避免只命中二者的一致性检查。
            if mutation == "summary":
                item["ref"] = put(objects, "PASS")
                item["preview"] = "PASS"
            else:
                raw = json.loads(get(objects, item["result_ref"]))
                if mutation == "scope":
                    raw["trials"][1]["scope"] = "ca" + "0" * 24
                else:
                    raw["trials"][1]["data"]["actual"]["locks"] = 3
                item["result_ref"] = put(objects, json.dumps(raw))
                await db.execute(
                    "UPDATE jobs SET result_ref=? WHERE id=?", (item["result_ref"], item["job_id"])
                )
            await db.execute(
                "UPDATE calls SET receipt=? WHERE run_id=? AND turn=?",
                (json.dumps(item), key, item["turn"]),
            )
        await db.execute("UPDATE runs SET frame=? WHERE id=?", (json.dumps(frame), key))
    with pytest.raises(RunError, match=error):
        await report(home, key)


async def test_cancelled_worker_receipt_recovered_once(offline, monkeypatch):
    submitted = []

    def cancelled(work, job, spec, snapshot, sha, emit, stopped):
        assert stopped()
        emit("E14")
        return contract.Result(
            job_id=job.name,
            snapshot=snapshot,
            scenario=spec,
            contract_hash=sha,
            outcome="cancelled",
            reason="cancelled",
            cleanup=True,
            nodes=["E14"],
        )

    async def supervise(home, log, job):
        submitted.append((home, log.id, job))
        await cancel(home, log.id)
        await worker.process(home, job)
        pending = await report(home, log.id)
        assert pending["status"] == "waiting" and not pending["experiments"]
        assert pending["uncollected"][0]["outcome"] == "cancelled"
        assert len(pending["calls"]) == 5 and pending["recomputed"] == "inconclusive"

        raise Interrupted

    def no_replay(*args, **kwargs):
        pytest.fail("恢复时不应再次启动已完成的作业")

    monkeypatch.setattr(worker, "business_experiment", cancelled)
    monkeypatch.setattr(session, "supervise", supervise)
    # 作业终态已提交，父帧在 R12 签收前中断。恢复使用真实监督器。
    with pytest.raises(Interrupted):
        await offline()
    [(home, key, job_id)] = submitted
    monkeypatch.setattr(session, "supervise", supervisor.supervise)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_replay)
    await session.execute(home, key)
    data = await report(home, key)
    assert data["status"] == data["error"] == "cancelled"
    assert data["recomputed"] == "inconclusive" and not data["uncollected"]
    (job,) = data["experiments"]
    assert job["cleanup"] and job["outcome"] == "cancelled"
    assert data["receipts"][-1]["result_ref"] == job["result_ref"]
    assert len(data["calls"]) == 5 and data["budget"]["used"] == 500
    assert not data["real_requests"]
    await session.execute(home, key)
    assert job_id == job["job_id"] and await report(home, key) == data
    async with database(home) as db:
        assert not await db.execute_fetchall("SELECT 1 FROM wakeups WHERE consumed=0")
