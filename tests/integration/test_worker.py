from pathlib import Path

import pytest

from concuragent.domains.concurrency.build import profile
from concuragent.domains.concurrency.contracts import Evidence
from concuragent.execution.supervisor import supervise
from concuragent.execution.worker import process
from concuragent.storage.artifacts import digest, get
from concuragent.storage.db import database
from concuragent.storage.jobs import JobStore
from concuragent.storage.journal import Change, Journal
from concuragent.workspace.copy import materialize


@pytest.mark.jvm
@pytest.mark.parametrize("worker", ["direct", "process"])
async def test_worker_publishes_before_parent_wait(tmp_path: Path, worker: str) -> None:
    source = Path(__file__).parents[2] / "examples/counter"
    folder = tmp_path / "runs" / "parent"
    revision = materialize(source, folder / "work")
    spec = profile("local").model_dump_json()
    async with database(tmp_path) as db:
        journal = Journal(db, "parent")
        await journal.create(source, "{}", "{}", 0, 0)
        store = JobStore(db)
        key = await store.submit("parent", "call", digest(spec.encode()), revision, profile=spec)
        if worker == "direct":
            await process(tmp_path, key)
        else:
            await supervise(tmp_path, journal, key)
        await supervise(tmp_path, journal, key)
        job = await store.inspect("parent", key)
        result = Evidence.model_validate_json(get(folder / "objects", str(job["result_ref"])))
        assert result.outcome == "violated" and result.nodes[-1] == "E14"
        await journal.save(0, "R01", "R02", "running", "{}", Change(wake_job=key))
        assert (await journal.load())["revision"] == 1
