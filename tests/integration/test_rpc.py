import asyncio
import json
from pathlib import Path

import pytest

from concuragent.app.daemon import Core
from concuragent.contracts.run import RunError
from concuragent.model.demo import offline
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
