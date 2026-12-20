import json

import httpx
import pytest

from concuragent.contracts.agent import AgentSpec
from concuragent.domains.concurrency.intake import registry
from concuragent.model.responses import Responses
from concuragent.reports.session import query
from concuragent.runtime.session import execute
from concuragent.runtime.start import start_agent
from concuragent.storage.db import database


async def test_missing_entry_material_stops_before_model(tmp_path, repo, monkeypatch):
    from concuragent.domains.concurrency.intake import views

    spec = AgentSpec(
        prompt="Choose a registered entry",
        model="fixed",
        endpoint="http://localhost:12345/v1",
        intake=registry.REGISTRY["jvm-demo"][2],
        intake_plan_only=True,
    )
    monkeypatch.setattr(views, "entry_view", lambda *args: ({"missing": "unmapped_entry_branch"},))

    def sent(*args):
        pytest.fail("Missing entry material should be surfaced before model dispatch")

    key = await start_agent(tmp_path, repo, spec, tokens=40000, turns=5)
    await execute(tmp_path, key, provider=Responses(httpx.MockTransport(sent)))
    result = await query(tmp_path, key)
    assert result["error"] == "entry_material_missing" and not result["calls"]


PROPOSAL = dict(
    schema_version=1,
    entry_id="t01",
    field="value:I",
    citations=[{"start": 8, "end": 11}, {"start": 47, "end": 50}],
    reason="shared read/write",
)


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        ("valid", None),
        ("unread", "citation_not_read"),
        ("outside", "citation_out_of_range"),
        ("reused", "duplicate_native_call"),
        ("unregistered", "entry_not_registered"),
        ("field", "field_mismatch"),
        ("no_branch", "entry_citation_missing"),
        ("no_field", "field_citation_missing"),
        ("old", "intake_proposal_disabled"),
    ],
)
async def test_fixed_native_calls_reach_only_legitimate_approval(
    tmp_path,
    repo,
    monkeypatch,
    mutation,
    error,
):
    requests = []
    is_old = mutation == "old"
    spec = AgentSpec(
        prompt="Choose a registered entry",
        model="fixed",
        endpoint="http://localhost:12345/v1",
        counter="local" if is_old else None,
        intake=None if is_old else registry.REGISTRY["jvm-demo"][2],
        intake_plan_only=not is_old,
    )

    def handle(request):
        packet = json.loads(request.content)
        requests.append(packet)
        name, call_id, args = (
            "read",
            "first",
            {
                "path": "CounterService.java" if is_old else "ThreadCase.java",
            },
        )
        if len(requests) == 1 and mutation == "unread":
            args.update(start=47, end=50)
        if len(requests) > 1:
            name = "experiment"
            call_id = "first" if mutation == "reused" else f"try-{len(requests)}"
            proposal = dict(PROPOSAL)
            if mutation == "outside":
                proposal["citations"] = [{"start": 750, "end": 760}]
            if mutation == "unregistered":
                proposal["entry_id"] = "t99"
            if mutation == "field":
                proposal["field"] = "previous:I"
            if mutation == "no_branch":
                proposal["citations"] = [{"start": 8, "end": 11}]
            if mutation == "no_field":
                proposal["citations"] = [{"start": 47, "end": 50}]
            args = {"hypothesis": "bounded test", "proposal": proposal}
            if len(requests) == 2:
                assert packet["input"][-2]["call_id"] == packet["input"][-1]["call_id"] == "first"
        return httpx.Response(
            200,
            json={
                "output": [
                    {
                        "type": "function_call",
                        "name": name,
                        "call_id": call_id,
                        "arguments": json.dumps(args),
                    }
                ],
                "usage": {"input_tokens": 80, "output_tokens": 20},
            },
        )

    async def worker_sentinel(*args):
        pytest.fail("waiting for approval must not launch a worker")

    monkeypatch.setattr("concuragent.runtime.session.supervise", worker_sentinel)
    key = await start_agent(
        tmp_path, repo / "examples/counter" if is_old else repo, spec, tokens=40000, turns=5
    )
    await execute(tmp_path, key, provider=Responses(httpx.MockTransport(handle)))
    result = await query(tmp_path, key)
    if error:
        assert result["error"] == error and "approval" not in result
    else:
        assert result["status"] == "waiting"
        assert result["approval"]["intake"]["proposal"] == PROPOSAL
        assert len(requests) == 2
        assert requests[-1]["store"] is False and requests[-1]["parallel_tool_calls"] is False
    async with database(tmp_path) as db:
        assert not await db.execute_fetchall("SELECT id FROM jobs")
