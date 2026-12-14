"""过期的业务作业由真实的 SQLite worker 接管，停止信号必须传到驱动。"""

import asyncio
import threading
import time
from uuid import uuid4

import pytest

from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.business import experiment as e
from concuragent.execution.worker import process
from concuragent.storage.artifacts import get
from concuragent.storage.db import database
from concuragent.storage.jobs import JobStore
from concuragent.storage.journal import Journal
from concuragent.workspace.copy import materialize


@pytest.mark.parametrize("signal", ["cancelled", "timeout"])
async def test_recovered_worker_stops_and_publishes_cleanup(tmp_path, monkeypatch, signal):
    run = uuid4().hex
    folder = tmp_path / "runs" / run
    work = folder / "work"
    xml = work / e.source.XML
    xml.parent.mkdir(parents=True)
    xml.write_text('<mapper><update id="updateAddLockCount">update t</update></mapper>')
    spec = e.Business(image="build", runtime="run", driver_hash="1")
    entered, interrupted = threading.Event(), threading.Event()
    cleaned = []

    def drive(*args):
        entered.set()
        assert interrupted.wait(5)
        e.checkpoint.get()()
        pytest.fail("stop signal missed")

    monkeypatch.setattr(e, "plan", lambda _: spec)
    monkeypatch.setattr(e.lab, "check", lambda: None)
    monkeypatch.setattr(e.fixtures, "fixture", lambda _: None)
    monkeypatch.setattr(e.maven, "overlay", lambda _: None)
    monkeypatch.setattr(e.maven, "build", lambda *_: e.maven.Bundle(key="k", sha="h"))
    monkeypatch.setattr(e.trial, "drive", drive)
    monkeypatch.setattr(e.trial, "cleanup", lambda *args: cleaned.append(args))

    async with database(tmp_path) as db:
        await Journal(db, run).create(work, "{}", "{}", 0, 0)
        await db.execute("INSERT INTO sessions(id,project) VALUES(?, 'project')", (run,))
        await db.execute(
            """INSERT INTO agent_runs(run_id,session_id,client_key,goal_hash,deadline)
            VALUES(?,?,'key','goal',?)""",
            (run, run, time.time() + 60),
        )
        jobs = JobStore(db)
        key = await jobs.submit(
            run,
            "call",
            spec.fingerprint,
            materialize(work),
            profile=spec.model_dump_json(),
            kind="business",
        )
        old = await jobs.claim(key, "crashed", 0, 1)
        worker = asyncio.create_task(process(tmp_path, key))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            with pytest.raises(RunError, match="stale_lease"):
                await jobs.complete(old, int(time.time()), "lost")
            await db.execute(
                "UPDATE agent_runs SET cancel=?,deadline=? WHERE run_id=?",
                (int(signal == "cancelled"), 0, run),
            )
        finally:
            interrupted.set()
            await worker
        row = await jobs.inspect(run, key)
        assert row["epoch"] == 2 and row["state"] == "done"
        result = e.Result.model_validate_json(get(folder / "objects", row["result_ref"]))
        assert result.outcome == signal and result.cleanup and result.nodes[-1] == "E14"
        assert len(cleaned) == 1 and cleaned[0][:2] == (run, folder / "jobs" / key)
        assert not await db.execute_fetchall("SELECT * FROM model_calls")
