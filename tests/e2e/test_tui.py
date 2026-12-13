"""通过回环 Core 运行真实 Textual 组件，不启动终端模拟器。"""

import asyncio
import json
from pathlib import Path

import httpx
from textual.widgets import RichLog

from concuragent.app.daemon import Core
from concuragent.model.demo import offline
from concuragent.model.responses import Responses
from concuragent.transport.rpc import Server
from concuragent.ui.app import ConcurApp


async def test_tui_reattach(tmp_path: Path) -> None:
    root = Path(__file__).parents[2] / "examples/mini"
    core = Core(tmp_path, root, "demo", "https://offline.invalid", 32000, 4, offline())
    stop = asyncio.Event()
    serving = asyncio.create_task(core.serve(stop))
    try:
        await asyncio.wait_for(core.ready.wait(), 5)
        app = ConcurApp(tmp_path)
        async with app.run_test(size=(115, 35)) as pilot:
            await pilot.press("h", "i", "enter")
            key = app.key
            assert key
        await asyncio.gather(*core.pending.values())
        viewer = ConcurApp(tmp_path, key)
        async with viewer.run_test(size=(115, 35)) as pilot:
            assert viewer.last == "completed" and viewer.seq > 0
            await pilot.press("f2", "f6")
            await viewer.submit("/evidence 1")
            assert "return 0" in "".join(
                x.text for x in viewer.query_one("#messages", RichLog).lines
            )
            await viewer.submit("/new")
            assert viewer.key == ""
            await viewer.submit("/open " + key)
            assert viewer.last == "completed"
    finally:
        stop.set()
        await serving


async def test_tui_consecutive_approvals(tmp_path: Path) -> None:
    root = Path(__file__).parents[2] / "examples/repair"
    calls = iter(
        [
            ("read", {"path": "calc.py"}),
            ("test", {}),
            ("edit", {"path": "calc.py", "old": "return -1", "new": "return 0"}),
        ]
    )

    def handle(request):
        action = next(calls, None)
        if action is None:
            item = {"type": "message", "content": [{"type": "output_text", "text": "patched"}]}
        else:
            name, args = action
            item = {"type": "function_call", "name": name, "arguments": json.dumps(args)}
        return httpx.Response(
            200, json={"output": [item], "usage": {"input_tokens": 50, "output_tokens": 10}}
        )

    core = Core(
        tmp_path,
        root,
        "demo",
        "https://offline.invalid",
        32000,
        8,
        Responses(httpx.MockTransport(handle)),
    )
    async with Server(tmp_path, core.dispatch):
        app = ConcurApp(tmp_path)
        async with app.run_test(size=(110, 35)):
            await app.submit("/repair fix")
            ids = []
            for _ in range(3):
                await asyncio.gather(*core.pending.values())
                await app.poll_run(app.key)
                assert app.ticket and app.ticket not in ids
                ids.append(app.ticket)
                await app.submit("/approve")
            await asyncio.gather(*core.pending.values())
            await app.poll_run(app.key)
            assert app.last == "completed"
            await app.submit("/resume")
            await asyncio.gather(*core.pending.values())
            await app.action_cancel()
