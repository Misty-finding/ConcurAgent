import pytest

from concuragent.contracts.run import RunError
from concuragent.storage.db import database, transaction
from concuragent.storage.jobs import JobStore
from concuragent.storage.journal import Journal


async def test_late_worker_and_early_completion(tmp_path):
    async with database(tmp_path) as db:
        await Journal(db, "run").create(tmp_path, "{}", "{}", 0, 0)
        jobs = JobStore(db)
        key = await jobs.submit("run", "1", "plan", "source")
        assert key == await jobs.submit("run", "1", "plan", "source")
        with pytest.raises(RunError, match="conflict"):
            await jobs.submit("run", "1", "plan", "new")
        old = await jobs.claim(key, "A", 0, 10)
        with pytest.raises(RunError, match="unavailable"):
            await jobs.claim(key, "B", 9, 10)
        new = await jobs.claim(key, "B", 10, 10)
        assert new.recovery and not old.recovery
        with pytest.raises(RunError, match="stale"):
            await jobs.complete(old, 11, "late")
        await jobs.complete(new, 12, "result")
    async with database(tmp_path) as db:
        jobs = JobStore(db)
        assert (await jobs.inspect("run", key))["result_ref"] == "result"
        async with transaction(db):
            assert await jobs.consume("run", key)
            assert not await jobs.consume("run", key)
        other = await jobs.submit("run", "2", "plan", "source")
        await jobs.cancel(other)
        assert (await jobs.inspect("run", other))["state"] == "cancelled"
        with pytest.raises(RunError, match="unknown_job"):
            await jobs.inspect("different", other)


async def test_renewal_fences_old_workers_and_rollback_preserves_wakeup(tmp_path):
    async with database(tmp_path) as db:
        await Journal(db, "run").create(tmp_path, "{}", "{}", 0, 0)
        jobs = JobStore(db)
        job = await jobs.submit("run", "1", "plan", "v1")
        with pytest.raises(RunError, match="invalid_lease"):
            await jobs.claim(job, "", 1, 0)
        lease = await jobs.claim(job, "a", 1, 5)
        await jobs.renew(lease, 4, 8)
        with pytest.raises(RunError, match="job_unavailable"):
            await jobs.claim(job, "b", 7, 10)
        await jobs.complete(lease, 8, "result")
        with pytest.raises(RunError, match="stale_lease"):
            await jobs.renew(lease, 9, 5)
        with pytest.raises(RunError, match="transaction_required"):
            await jobs.consume("run", job)
        with pytest.raises(RuntimeError, match="interrupted"):
            async with transaction(db):
                assert await jobs.consume("run", job)
                raise RuntimeError("interrupted")
        async with transaction(db):
            assert await jobs.consume("run", job)
