from pathlib import Path

import pytest

from concuragent.budget.ledger import usage
from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import get, put
from concuragent.storage.db import database
from concuragent.storage.journal import Change, Journal


async def test_denied_reservation_rolls_back_state_and_event(tmp_path: Path) -> None:
    async with database(tmp_path) as db:
        journal = Journal(db, "case")
        await journal.create(tmp_path, "{}", "{}", 10, 1)
        await journal.save(0, "R01", "R05", "running", "{}")
        with pytest.raises(RunError, match="token_limit"):
            await journal.save(1, "R05", "R06", "running", "{}", Change(1, 11))
        assert (await journal.load())["cursor"] == "R05"
        assert len(await journal.events()) == 1
        await journal.save(1, "R05", "R06", "running", "{}", Change(1, 10))
    async with database(tmp_path) as db:
        with pytest.raises(RunError, match="stale_checkpoint"):
            await Journal(db, "case").save(1, "R05", "R06", "running", "{}", Change(1, 10))
        assert (await usage(db, "case"))["held"] == 10


def test_modified_artifact_is_rejected(tmp_path: Path) -> None:
    key = put(tmp_path, "one")
    (tmp_path / key).write_text("two")
    with pytest.raises(RunError, match="corrupt_artifact"):
        get(tmp_path, key)
