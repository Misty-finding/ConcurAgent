"""End-to-end RPC exercises the same persistent batch service as CLI."""

import asyncio
from uuid import uuid4

import pytest

from concuragent.app.daemon import Core
from concuragent.contracts.run import RunError
from concuragent.execution import worker
from concuragent.memory.facts import project_id
from concuragent.model.demo import offline
from concuragent.reports.intake_batch import render_batch
from concuragent.runtime import session
from concuragent.storage.db import database
from concuragent.transport.rpc import Client, Server


def workbench(home, repo, *, execution=True):
    return Core(
        home,
        repo / "examples/mini",
        "demo",
        "https://offline.invalid",
        50000,
        8,
        offline(),
        intake_root=repo,
        intake_execute=execution,
    )


def vote(view, answer="allow"):
    item = view["item"]
    plan = item["rounds"][-1]
    return dict(
        batch_id=view["batch_id"],
        item_id=item["item_id"],
        round=plan["round"],
        run_id=plan["run_id"],
        plan_ref=plan["plan_ref"],
        action_hash=plan["approval"]["action_hash"],
        decision=answer,
    )


async def complete(core, key):
    task = core.intake.pending.get(key)
    if task:
        await asyncio.wait_for(asyncio.shield(task), 15)


async def test_preview_unique_and_read_only(tmp_path, repo, local_tools):
    core = workbench(tmp_path, repo, execution=False)
    async with Server(tmp_path, core.dispatch):
        client = Client(tmp_path)
        assert (await client.call("core.info"))["chat_root"].endswith("mini")
        info = await client.call("intake.list")
        assert info["registered_preview"] and not info["registered_execution"]
        request = dict(request_id=uuid4().hex, module="scorebook", target="test shared writes")
        a, b = await asyncio.gather(*(client.call("intake.preview", **request) for _ in range(2)))
        key = a["batch_id"]
        assert b["batch_id"] == key
        await complete(core, key)
        state = await client.call("intake.get", batch_id=key)
        assert state["preview"] and state["item"]["state"] == "waiting"
        with pytest.raises(RunError, match="preview_cannot_execute"):
            await client.call("intake.decide", **vote(state))
        await client.call("intake.decide", **vote(state, "deny"))
        await client.call("intake.advance", batch_id=key)
        await complete(core, key)
        assert (await client.call("intake.get", batch_id=key))["item"]["state"] == "denied"
        with pytest.raises(RunError, match="registered_execution_disabled"):
            await client.call("intake.submit", **request)
        with pytest.raises(RunError, match="invalid_intake_request"):
            await client.call("intake.preview", **request, root=str(tmp_path))
        with pytest.raises(RunError, match="intake_batch_conflict"):
            await client.call("intake.preview", **(request | {"target": "different"}))
    async with database(tmp_path) as db:
        assert len(await db.execute_fetchall("SELECT id FROM runs")) == 1
        assert not await db.execute_fetchall("SELECT id FROM jobs")
    assert local_tools.calls == []


@pytest.mark.parametrize("cleanup", [False, True])
async def test_run_followup_cancel_and_reconnect(tmp_path, repo, local_tools, monkeypatch, cleanup):
    core = workbench(tmp_path, repo)
    calls = []

    async def supervise(home, log, job):
        calls.append(job)
        if cleanup and len(calls) == 2:
            local_tools.mode = "engine_cleanup"
        await worker.process(home, job)

    monkeypatch.setattr(session, "supervise", supervise)
    async with Server(tmp_path, core.dispatch):
        client = Client(tmp_path)
        wanted = dict(module="scorebook", target="test shared writes", request_id=uuid4().hex)
        reply = await client.call("intake.submit", **wanted)
        key = reply["batch_id"]
        await complete(core, key)
        first = await client.call("intake.get", batch_id=key)
        old = vote(first)
        with pytest.raises(RunError, match="unknown_run"):
            await client.call(
                "approval.resolve", **{k: old[k] for k in ("run_id", "action_hash", "decision")}
            )
        with pytest.raises(RunError, match="approval_stale"):
            await client.call("intake.decide", **(old | {"plan_ref": "0" * 64}))
        await client.call("intake.decide", **old)
        assert calls == []
        await client.call("intake.advance", batch_id=key)
        await complete(core, key)
        next_view = await client.call("intake.get", batch_id=key)
        second = vote(next_view)
        assert second["round"] == 2 and second["run_id"] != old["run_id"]
        assert next_view["item"]["rounds"][1]["prior_ref"]
        assert local_tools.calls.count("capture") == 1
    restarted = workbench(tmp_path, repo)
    async with Server(tmp_path, restarted.dispatch):
        client = Client(tmp_path)
        assert not (await client.call("intake.submit", **wanted))["active"]
        refreshed = await client.call("intake.get", batch_id=key)
        assert vote(refreshed) == second
        with pytest.raises(RunError, match="approval_stale"):
            await client.call("intake.decide", **(second | {"action_hash": old["action_hash"]}))
        await client.call("intake.decide", **second)
        await client.call("intake.advance", batch_id=key)
        await complete(restarted, key)
        end = await client.call("intake.get", batch_id=key)
        raw = await render_batch(tmp_path, project_id(repo), key)
        assert end["counts"] == raw["counts"] == ({"reconcile": 1} if cleanup else {"effective": 1})
        job = end["item"]["rounds"][1]["evidence"]
        assert job["cleanup"] is not cleanup
        params = dict(batch_id=key, item_id=second["item_id"], round=2, ref=job["result_ref"])
        page = await client.call("intake.evidence", **params)
        assert page["total_lines"] > 20
        assert page["text"] != (await client.call("intake.evidence", **params, start=21))["text"]
        with pytest.raises(RunError, match="unknown_receipt"):
            await client.call("intake.evidence", **(params | {"ref": "0" * 64}))
        await client.call("intake.cancel", batch_id=key)
        assert (await client.call("intake.get", batch_id=key))["cancelled"]
        assert local_tools.calls.count("capture") == len(calls) == 2


async def test_scope_and_cancel_pending_ticket(tmp_path, repo, local_tools):
    core = workbench(tmp_path, repo)
    async with Server(tmp_path, core.dispatch):
        client = Client(tmp_path)
        result = await client.call(
            "intake.submit", request_id=uuid4().hex, module="jvm-demo", target="shared value"
        )
        key = result["batch_id"]
        await complete(core, key)
        state = await client.call("intake.get", batch_id=key)
        with pytest.raises(RunError, match="unknown_intake_item"):
            await client.call("intake.get", batch_id=key, item_id="elsewhere")
        await client.call("intake.cancel", batch_id=key)
        with pytest.raises(RunError, match="approval_stale"):
            await client.call("intake.decide", **vote(state))
    assert not local_tools.calls
