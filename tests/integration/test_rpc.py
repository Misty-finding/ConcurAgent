import asyncio
import json
from pathlib import Path

import httpx
import pytest

from concuragent.app.daemon import Core
from concuragent.contracts.run import RunError
from concuragent.model.demo import offline
from concuragent.model.responses import Responses
from concuragent.transport.rpc import LIMIT, Client, Server, encode

ROOT = Path(__file__).parents[2] / "examples/mini"


async def test_reconnect_and_cursor(tmp_path):
    core = Core(tmp_path, ROOT, "demo", "https://offline.invalid", 12000, 4, offline())
    async with Server(tmp_path, core.dispatch):
        first = Client(tmp_path)
        assert (await first.call("core.info"))["tokens"] == 12000
        session = (await first.call("session.open"))["session"]
        start = dict(prompt="sample", client_key="abc", session=session)
        data = await first.call("run.start", **start)
        key = data["run_id"]
        await asyncio.gather(*core.pending.values())
    async with Server(tmp_path, core.dispatch):
        cli = Client(tmp_path)
        assert data == await cli.call("run.start", **start)
        assert (await cli.call("session.resume", session=session))["runs"][0]["run_id"] == key
        r = await cli.call("run.status", run_id=key)
        assert r["status"] == "completed" and r["real_requests"] == 0
        assert "return 0" in (await cli.call("artifact.read", run_id=key, ref=1))["text"]
        replay = await cli.call("trace.replay", run_id=key)
        more = await cli.call("events.subscribe", run_id=key, after_seq=3)
        assert more["events"] == replay["events"][3:]
        with pytest.raises(RunError, match="unknown_run"):
            await cli.call("run.status", run_id="0" * 32)
        with pytest.raises(RunError, match="method_not_found"):
            await cli.call("unknown", run_id=key)
        new = json.loads(cli.path.read_bytes())
        cli.path.write_text(json.dumps({**new, "token": "wrong"}))
        with pytest.raises(RunError, match="unauthorized"):
            await cli.call("core.info")


def test_frame_limit():
    with pytest.raises(RunError, match="frame_limit"):
        encode({"x": "a" * LIMIT})


async def test_cancel_in_flight(tmp_path):
    started = asyncio.Event()

    async def slow(req):
        started.set()
        await asyncio.Event().wait()

    core = Core(
        tmp_path,
        ROOT,
        "demo",
        "https://example.org/v1",
        12000,
        4,
        Responses(httpx.MockTransport(slow)),
    )
    async with Server(tmp_path, core.dispatch):
        client = Client(tmp_path)
        task = await client.call("run.start", prompt="sample", client_key="cancel")
        key = task["run_id"]
        await asyncio.wait_for(started.wait(), 5)
        await client.call("run.cancel", run_id=key)
        await asyncio.wait_for(asyncio.gather(*core.pending.values()), 5)
        state = await client.call("budget.get", run_id=key)
        assert state["status"] == "cancelled"
        assert state["budget"]["unknown"] > 0 and state["budget"]["dispatched"] == 1


async def test_demo_counter_requires_explicit_experiment_approval(tmp_path):
    core = Core(
        tmp_path, ROOT.parent / "counter", "demo", "https://offline.invalid", 40000, 8, offline()
    )
    async with Server(tmp_path, core.dispatch):
        client = Client(tmp_path)
        task = await client.call(
            "run.start", prompt="check", client_key="demo-counter", counter="docker"
        )
        await asyncio.gather(*core.pending.values())
        key = task["run_id"]
        state = await client.call("run.status", run_id=key)
        assert state["approval"]["action"]["tool"] == "experiment"
        await client.call(
            "approval.resolve",
            run_id=key,
            action_hash=state["approval"]["action_hash"],
            decision="deny",
        )
        await asyncio.gather(*core.pending.values())
        result = await client.call("run.status", run_id=key)
        assert result["error"] == "approval_denied" and "jobs" not in result


async def test_domain_rpc_explicit_inspect_and_repair_rejection(tmp_path):
    core = Core(tmp_path, ROOT.parent / "counter", "demo", "https://offline.invalid", 40000, 8)
    async with Server(tmp_path, core.dispatch):
        client = Client(tmp_path)
        for domain in ({"counter": "docker"}, {"business": "original"}):
            with pytest.raises(RunError, match="concurrency_repair_disabled"):
                await client.call(
                    "run.start", prompt="fix", client_key="denied", goal="repair", **domain
                )
        assert not core.pending
        task = await client.call(
            "run.start", prompt="inspect", client_key="static", counter="docker", goal="inspect"
        )
        await asyncio.gather(*core.pending.values())
        result = await client.call("run.status", run_id=task["run_id"])
        assert result["status"] == "completed" and result["verification"] == "cited"
        assert [r["tool"] for r in result["receipts"]] == ["read"]
        assert "approval" not in result and "jobs" not in result
