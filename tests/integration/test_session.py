from pathlib import Path

import pytest

from concuragent.budget.ledger import usage
from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import Plan
from concuragent.runtime.session import create_run, execute
from concuragent.storage.db import database
from concuragent.storage.journal import Journal

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
PLAN = Plan.model_validate_json((EXAMPLES / "repair.json").read_bytes())


async def test_committed_response_survives_resume(tmp_path: Path) -> None:
    key = await create_run(tmp_path, EXAMPLES / "repair", PLAN, allow_edit=True, allow_test=True)
    await execute(tmp_path, key, "R07")
    async with database(tmp_path) as db:
        journal = Journal(db, key)
        row = await journal.load()
        assert row["status"] == "paused"
        assert Frame.model_validate_json(row["frame"]).resume_at == "R08"
        assert (await usage(db, key))["held"] == 0
    await execute(tmp_path, key)
    await execute(tmp_path, key)
    async with database(tmp_path) as db:
        journal = Journal(db, key)
        row = await journal.load()
        assert row["status"] == "completed", row["frame"]
        assert (await usage(db, key))["turns"] == len(PLAN.steps)
        events = await journal.events()
        assert sum(e["node"] == "R06" for e in events) == len(PLAN.steps)
        assert {e["node"] for e in events} >= {f"R{i:02}" for i in range(1, 13)}


@pytest.mark.parametrize(
    ("tokens", "turns", "edit", "test", "error"),
    [
        (0, 10, True, True, "token_limit"),
        (10000, 1, True, True, "turn_limit"),
        (10000, 10, False, True, "edit_not_authorized"),
        (10000, 10, True, False, "test_not_authorized"),
    ],
)
async def test_bounded_execution(
    tmp_path: Path, tokens: int, turns: int, edit: bool, test: bool, error: str
) -> None:
    key = await create_run(
        tmp_path,
        EXAMPLES / "repair",
        PLAN,
        tokens=tokens,
        turns=turns,
        allow_edit=edit,
        allow_test=test,
    )
    await execute(tmp_path, key)
    async with database(tmp_path) as db:
        row = await Journal(db, key).load()
        assert row["status"] in {"partial", "failed"}
        assert Frame.model_validate_json(row["frame"]).error == error
        pool = await usage(db, key)
        assert pool["used"] <= tokens and pool["turns"] <= turns
        assert pool["held"] == 0


async def test_no_retest_no_success(tmp_path: Path) -> None:
    partial = PLAN.model_copy(update={"steps": PLAN.steps[:3]})
    key = await create_run(tmp_path, EXAMPLES / "repair", partial, allow_edit=True, allow_test=True)
    await execute(tmp_path, key)
    async with database(tmp_path) as db:
        row = await Journal(db, key).load()
        assert row["status"] == "partial"
        assert Frame.model_validate_json(row["frame"]).error == "unverified_patch"
