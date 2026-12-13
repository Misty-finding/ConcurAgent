"""同一生产运行入口，使用 HTTPX 注入的可控响应，不注入工具结果。"""

import json
from pathlib import Path

import httpx
import pytest

from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.run import RunError
from concuragent.model.responses import Responses
from concuragent.policy.approvals import decide
from concuragent.reports.session import query
from concuragent.runtime.session import execute
from concuragent.runtime.start import start_agent
from concuragent.storage.db import database
from evals.agent import evaluate
from evals.faults import Interrupted, before_commit

ROOT = Path(__file__).parents[2] / "examples" / "repair"
READ = {"name": "read", "path": "calc.py"}
TEST = {"name": "test"}
EDIT = {"name": "edit", "path": "calc.py", "old": "return -1", "new": "return 0"}


class Fixture:
    def __init__(self, *actions):
        self.actions = iter(actions)
        self.sent = []
        self.provider = Responses(httpx.MockTransport(self.reply))

    def reply(self, request):
        self.sent.append(json.loads(request.content))
        item = next(self.actions)
        if isinstance(item, int):
            return httpx.Response(item)
        if isinstance(item, str):
            action = {"type": "message", "content": [{"type": "output_text", "text": item}]}
        else:
            name, *_ = item
            assert name == "name"
            action = {
                "type": "function_call",
                "name": item[name],
                "arguments": json.dumps({k: v for k, v in item.items() if k != "name"}),
            }
        return httpx.Response(
            200, json={"output": [action], "usage": {"input_tokens": 100, "output_tokens": 10}}
        )


async def start(home, **kwargs):
    return await start_agent(
        home,
        ROOT,
        AgentSpec(model="example", prompt="inspect calc", **kwargs),
        tokens=48000,
        turns=10,
    )


async def test_agent_cross_turn_review(tmp_path):
    key = await start(tmp_path, review=True)
    fx = Fixture(READ, "calc.py: 4", READ, "PASS verified")
    await execute(tmp_path, key, "R07", provider=fx.provider)
    await execute(tmp_path, key, provider=fx.provider)
    result = await query(tmp_path, key)
    assert result["status"] == "completed", result
    assert result["verification"] == "cited"
    assert result["budget"]["used"] == 440
    assert result["review"] == "PASS verified"
    assert len(fx.sent) == 4 and "calc.py: 4" not in str(fx.sent[-1])


async def test_verified_repair_with_approval(tmp_path):
    key = await start(tmp_path, goal="repair")
    fx = Fixture(READ, TEST, EDIT, "patched")
    for name in ("test", "edit", "test"):
        await execute(tmp_path, key, provider=fx.provider)
        result = await query(tmp_path, key)
        assert result["status"] == "waiting", result
        ticket = result["approval"]
        assert ticket["action"]["tool"] == name
        async with database(tmp_path) as db:
            with pytest.raises(RunError, match="approval_stale"):
                await decide(db, key, "bad", "allow")
            await decide(db, key, ticket["action_hash"], "allow")
    await execute(tmp_path, key, provider=fx.provider)
    result = await query(tmp_path, key)
    assert result["status"] == "completed" and result["verification"] == "verified", result
    assert len(fx.sent) == 4
    assert [r["exit_code"] for r in result["receipts"]] == [None, 1, None, 0]


@pytest.mark.parametrize(
    ("steps", "error"),
    [
        ([READ, READ, READ], "no_progress"),
        ([EDIT], "inspect_read_only"),
        (["pretend", "pretend"], "missing_citation"),
        ([502], "http_502"),
        ([{"name": "unknown"}, {"name": "unknown"}], "invalid_tool_arguments"),
    ],
)
async def test_refuse_invalid_or_stalled(tmp_path, steps, error):
    key = await start(tmp_path)
    fx = Fixture(*steps)
    await execute(tmp_path, key, provider=fx.provider)
    data = await query(tmp_path, key)
    assert data["error"] == error
    if error == "http_502":
        assert data["budget"]["unknown"] > 0


async def test_paid_response_recovered_before_cursor_commit(tmp_path):
    key = await start(tmp_path)
    fx = Fixture(READ, "calc.py")
    with before_commit("R06"), pytest.raises(Interrupted):
        await execute(tmp_path, key, provider=fx.provider)
    assert (await query(tmp_path, key))["budget"]["used"] == 110
    await execute(tmp_path, key, provider=fx.provider)
    data = await query(tmp_path, key, "trace")
    assert data["status"] == "completed" and len(fx.sent) == 2
    assert data["metrics"]["charged"] == 220
    assert data["metrics"]["peak_reservation"] == max(
        data["calls"][0]["reserved"], 110 + data["calls"][1]["reserved"]
    )
    assert data["metrics"]["tool_executions"] == 1


async def test_eval_uses_real_admission(tmp_path):
    fx = Fixture(READ, "calc.py")
    spec = AgentSpec(model="demo", prompt="read")
    for tokens, turns, error in [(1, 2, "token_limit"), (9000, 1, "turn_limit")]:
        result = await evaluate(
            ROOT, tmp_path, spec, "secret_answer", tokens=tokens, turns=turns, provider=fx.provider
        )
        assert not result["passed"] and result["error"] == error
    assert len(fx.sent) == 1 and "secret_answer" not in str(fx.sent)
