"""在内存中执行一次有界的读取和引用任务。"""

import asyncio
from pathlib import Path

from concuragent.contracts.run import RunError, RunResult, RunState
from concuragent.contracts.tools import ReadError, ReadRequest
from concuragent.model.gateway import ModelGateway
from concuragent.model.scripted import Quote, ScriptedProvider
from concuragent.policy.paths import resolve_source
from concuragent.runtime.transitions import advance
from concuragent.tools.read import read_source


async def run_read(
    root: Path, request: ReadRequest, gateway: ModelGateway | None = None
) -> RunResult:
    """执行一次只读委托；未经工具确认的文本不得进入成功结果。"""
    state = RunState(request)
    model = gateway or ModelGateway(ScriptedProvider())
    advance(state, "R01")
    try:
        while True:
            advance(state, "R06")
            action = await model.request(state)
            advance(state, "R08")
            if isinstance(action, Quote):
                advance(state, "R10")
                if state.evidence is None or action.source != state.evidence:
                    raise RunError("unverified_quote")
                advance(state, "R11")
                return RunResult("completed", state.evidence, tuple(state.trace))

            if action != request:
                raise RunError("unexpected_read")
            if state.evidence is not None:
                raise RunError("repeated_read")
            advance(state, "T02")
            try:
                await asyncio.to_thread(resolve_source, root, action.path)
            except (OSError, RuntimeError) as exc:
                raise ReadError("unreadable_file") from exc
            advance(state, "T04")
            observation = await read_source(root, action)
            advance(state, "R09")
            state.evidence = observation
    except (ReadError, RunError) as exc:
        advance(state, "R11", failed=True)
        return RunResult("failed", state.evidence, tuple(state.trace), error=str(exc))
