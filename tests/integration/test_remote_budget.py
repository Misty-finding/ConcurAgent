import asyncio
from pathlib import Path

import pytest

from concuragent.budget.remote import Charge, Request, account, reconcile
from concuragent.contracts.agent import Reply
from concuragent.contracts.run import RunError
from concuragent.storage.db import database
from concuragent.storage.journal import Change, Journal


async def test_atomic_ticket_and_late_usage(tmp_path: Path) -> None:
    async with database(tmp_path) as db, database(tmp_path) as other:
        log = Journal(db, "r")
        await log.create(tmp_path, "{}", "{}", 2000, 2)
        await log.save(0, "R01", "R05", "running", "{}")
        charge = Charge(1, "agent", b"frozen", 500)
        await log.save(1, "R05", "R06", "running", "{}", Change(charge=charge))
        request = Request(db, "r", 1)
        with pytest.raises(RunError, match="request_changed"):
            await request.claim(b"other")
        result = await asyncio.gather(
            request.claim(b"frozen"),
            Request(other, "r", 1).claim(b"frozen"),
            return_exceptions=True,
        )
        assert result.count(None) == 1
        assert (await account(db, "r"))["unknown"] == charge.bound
        reply = Reply(text="ok")
        await request.finish(reply, 25)
        assert await request.claim(b"frozen") == reply
        with pytest.raises(RunError, match="duplicate"):
            await request.finish(reply, 25)
        with pytest.raises(RunError, match="not_reconcilable"):
            await reconcile(db, "r-1", 133)
        await log.save(2, "R06", "END", "partial", "{}")
        await reconcile(db, "r-1", 133)
        assert (await account(db, "r"))["remaining"] == 1867
        with pytest.raises(RunError, match="not_reconcilable"):
            await reconcile(other, "r-1", 0)
