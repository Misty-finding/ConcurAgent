"""通过回环 Core 运行真实 Textual 组件，不启动终端模拟器。"""

import asyncio
from pathlib import Path

from textual.widgets import RichLog

from concuragent.app.daemon import Core
from concuragent.model.demo import offline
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
