"""无模型调用的实验子进程，按持久计划领取作业。"""

import asyncio
import sqlite3
import sys
import time
from pathlib import Path
from uuid import uuid4

from concuragent.contracts.jobs import Lease
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.business.contract import Business, Result
from concuragent.domains.concurrency.business.experiment import experiment as business_experiment
from concuragent.domains.concurrency.business.project import native
from concuragent.domains.concurrency.contracts import Evidence, Scenario
from concuragent.domains.concurrency.experiments import experiment
from concuragent.storage.artifacts import put
from concuragent.storage.db import database
from concuragent.storage.jobs import JobStore

TTL = 60


def run_trial(home: Path, lease: Lease, row: sqlite3.Row) -> Evidence | Result:
    """SQLite 连接属于当前工作线程，事件写入必须匹配当前租约。"""
    folder = home / "runs" / row["run_id"]
    job = folder / "jobs" / lease.job_id
    job.mkdir(exist_ok=True, parents=True)
    db = sqlite3.connect(home / "state.sqlite3", isolation_level=None)
    try:

        def emit(node: str) -> None:
            cursor = db.execute(
                """INSERT INTO experiment_events(job_id,epoch,node)
                SELECT id,epoch,? FROM jobs WHERE id=? AND epoch=? AND owner=? AND state='active'
                AND lease_until>?""",
                (node, lease.job_id, lease.epoch, lease.owner, int(time.time())),
            )
            if not cursor.rowcount:
                raise RunError("stale_lease")

        def cancelled() -> bool:
            task = db.execute(
                "SELECT cancel,deadline FROM agent_runs WHERE run_id=?", (row["run_id"],)
            ).fetchone()
            owned = db.execute(
                "SELECT 1 FROM jobs WHERE id=? AND owner=? AND epoch=? AND state='active' AND lease_until>?",
                (lease.job_id, lease.owner, lease.epoch, int(time.time())),
            ).fetchone()
            if not owned:
                raise RunError("stale_lease")
            if task and not task[0] and task[1] < time.time() and row["kind"] == "business":
                raise RunError("deadline")
            return bool(task and (task[0] or task[1] < time.time()))

        if row["kind"] == "business":
            return business_experiment(
                native(folder / "work"),
                job,
                Business.model_validate_json(row["profile"]),
                row["snapshot"],
                row["plan_hash"],
                emit,
                cancelled,
            )
        spec = Scenario.model_validate_json(row["profile"])
        return experiment(
            folder / "work", job, spec, row["snapshot"], row["plan_hash"], emit, cancelled
        )
    finally:
        db.close()


async def process(home: Path, job_id: str) -> None:
    async with database(home) as db:
        store = JobStore(db)
        async with db.execute(
            """SELECT jobs.*,experiments.profile,experiments.kind FROM jobs JOIN experiments
            ON jobs.id=experiments.job_id WHERE jobs.id=? AND experiments.kind IN ('counter','business')""",
            (job_id,),
        ) as cursor:
            row = await cursor.fetchone()
        if not row:
            raise RunError("unknown_job")
        lease = await store.claim(job_id, uuid4().hex, int(time.time()), TTL)
        task = asyncio.create_task(asyncio.to_thread(run_trial, home, lease, row))
        while True:
            done, _ = await asyncio.wait({task}, timeout=TTL // 4)
            if done:
                result = task.result()
                break
            await store.renew(lease, int(time.time()), TTL)
        content = result.model_dump_json()
        ref = await asyncio.to_thread(put, home / "runs" / row["run_id"] / "objects", content)
        await store.complete(lease, int(time.time()), ref)


if __name__ == "__main__":
    asyncio.run(process(Path(sys.argv[1]), sys.argv[2]))
