"""Exercise the pure policy with Agent charges and SQLite snapshots, offline."""

from dataclasses import replace
from pathlib import Path

from concuragent.budget.admission import check_model_admission
from concuragent.budget.remote import Request, account
from concuragent.contracts.agent import AgentSpec, Reply
from concuragent.contracts.frame import Frame
from concuragent.contracts.profiles import single_entry_m1a_budget
from concuragent.contracts.workflow import ArtifactRef, BudgetStage
from concuragent.model.responses import Responses
from concuragent.runtime.agent import Agent
from concuragent.storage.artifacts import put
from concuragent.storage.db import database
from concuragent.storage.journal import Journal


async def test_correction_is_a_new_charge_and_unsettled_usage_stays_committed(
    tmp_path: Path,
) -> None:
    profile = single_entry_m1a_budget()
    objects = tmp_path / "objects"
    snapshot = put(objects, "source manifest")
    evidence = {
        "snapshot": ArtifactRef(ref="snapshot", path=str(objects / snapshot), sha256=snapshot)
    }
    candidate = put(objects, "review candidate")
    review = {
        "candidate": ArtifactRef(ref="candidate", path=str(objects / candidate), sha256=candidate)
    }
    frame = Frame(snapshot=snapshot, origin=snapshot, packet_ref=put(objects, "packet"))
    spec = AgentSpec(prompt="inspect", model="offline")
    async with database(tmp_path) as db:
        log = Journal(db, "r")
        # Enough for either correction or a review, but not both while usage is unknown.
        await log.create(tmp_path, spec.model_dump_json(), frame.model_dump_json(), 2500, 12)
        agent = Agent(log, spec, tmp_path, Responses(), lambda _: None, "project", float("inf"))
        await log.save(0, "R01", "R05", "running", frame.model_dump_json())
        target, first = await agent.step("R05", frame)
        assert first.charge is not None
        await log.save(1, "R05", target, "running", frame.model_dump_json(), first)
        ticket = Request(db, "r", 1)
        assert await ticket.claim(first.charge.request) is None
        failure = Reply(failed="invalid_schema", input_tokens=300, output_tokens=100)
        await ticket.finish(failure, 10)
        frame.response = failure.model_dump_json()
        assert agent.decode(frame) == "R03"
        assert frame.turn == 2
        _, retry = await agent.step("R05", frame)
        assert retry.charge is not None

        # The test supplies the stage attribution missing from the current ledger.
        before = await account(db, "r")
        assert before["used"] == 400
        assert (
            check_model_admission(
                profile,
                BudgetStage.STRUCTURE,
                retry.charge,
                evidence=evidence,
                pool=before,
                stage_requests=1,
                stage_tokens=400,
            )
            == "allow"
        )
        await log.save(2, "R06", "R05", "running", frame.model_dump_json())
        await log.save(3, "R05", "R06", "running", frame.model_dump_json(), retry)
        second = Request(db, "r", 2)
        for state in ("held", "unknown"):
            if state == "unknown":
                assert await second.claim(retry.charge.request) is None
                await second.finish(None, 10)
            after = await account(db, "r")
            assert after[state] == retry.charge.bound
            next_call = replace(retry.charge, turn=3)
            assert (
                check_model_admission(
                    profile,
                    BudgetStage.STRUCTURE,
                    next_call,
                    evidence=evidence,
                    pool=after,
                    stage_requests=2,
                    stage_tokens=400 + retry.charge.bound,
                )
                == "partial"
            )
            # Other stages have requests left but cannot spend this outstanding bound.
            assert after["remaining"] < next_call.bound <= before["remaining"]
            assert (
                check_model_admission(
                    profile,
                    BudgetStage.REVIEW,
                    next_call,
                    evidence=review,
                    pool=after,
                    stage_requests=0,
                    stage_tokens=0,
                )
                == "partial"
            )
