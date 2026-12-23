"""Textual Pilot exercises real local Core and the existing batch engine."""

import asyncio
from pathlib import Path

from textual.widgets import Button, Input, Select, Static

from concuragent.app.daemon import Core
from concuragent.execution import worker
from concuragent.model.demo import offline
from concuragent.runtime import session
from concuragent.transport.rpc import Server
from concuragent.ui.app import ConcurApp

MINI = Path(__file__).resolve().parents[2] / "examples/mini"


async def click_fresh(pilot, screen, button):
    for _ in range(30):
        await pilot.pause(0.10)
        await screen._poll()
        if not screen.query_one(button, Button).disabled:
            await pilot.click(button)
            return
    raise AssertionError(f"not available: {button}: {screen.view}")


async def test_intake_preview_approve_follow_up_and_reopen(
    tmp_path, repo, local_tools, monkeypatch
):
    core = Core(
        tmp_path,
        repo / "examples/mini",
        "demo",
        "https://offline.invalid",
        50000,
        8,
        offline(),
        intake_root=repo,
        intake_execute=True,
    )

    async def local(home, log, job):
        await worker.process(home, job)

    monkeypatch.setattr(session, "supervise", local)
    async with Server(tmp_path, core.dispatch):
        app = ConcurApp(tmp_path)
        async with app.run_test(size=(130, 40)) as pilot:
            await pilot.click("#nav-intake")
            await pilot.pause()
            screen = app.screen
            screen.query_one("#intake-module", Select).value = "scorebook"
            await pilot.click("#intake-preview")
            await click_fresh(pilot, screen, "#intake-deny")
            assert screen.view["preview"] and screen.query_one("#intake-allow", Button).disabled
            assert not local_tools.calls
            await pilot.click("#intake-submit")
            await click_fresh(pilot, screen, "#intake-allow")
            assert not local_tools.calls
            key = screen.batch_key
            await click_fresh(pilot, screen, "#intake-advance")
            await click_fresh(pilot, screen, "#intake-allow")
            assert local_tools.calls.count("capture") == 1
            await click_fresh(pilot, screen, "#intake-advance")
            await asyncio.gather(*list(core.intake.pending.values()))
            for _ in range(10):
                await screen._poll()
                if screen.view and screen.view["effective"] == 1:
                    break
                await pilot.pause(0.05)
            assert screen.view and screen.view["effective"] == 1
            assert "1/1" in str(screen.query_one("#intake-detail", Static).content)
            await pilot.press("escape")
            assert app.screen is not screen
        reopened = ConcurApp(tmp_path)
        async with reopened.run_test(size=(130, 40)) as pilot:
            await pilot.click("#nav-intake")
            await pilot.pause()
            await reopened.screen._list()
            reopened.screen.query_one("#intake-key", Input).value = key
            await pilot.click("#intake-open")
            reopened.screen._switch(key)
            await reopened.screen._refresh()
            await click_fresh(pilot, reopened.screen, "#intake-evidence")
            await pilot.pause()
            assert "原件" in str(reopened.screen.query_one("#intake-raw", Static).content)
            assert local_tools.calls.count("capture") == 2


async def test_intake_unavailable_and_invalid_reconnect(tmp_path):
    state = tmp_path / "state"
    core = Core(
        state,
        MINI,
        "demo",
        "https://offline.invalid",
        40000,
        8,
        offline(),
    )
    async with Server(state, core.dispatch):
        app = ConcurApp(state)
        async with app.run_test(size=(130, 40)) as pilot:
            await pilot.click("#nav-intake")
            await pilot.pause()
            screen = app.screen
            assert "不可用" in str(screen.query_one("#intake-status", Static).content)
            await pilot.click("#intake-list")
            await pilot.pause()
            screen.query_one("#intake-key", Input).value = "missing-batch"
            await pilot.click("#intake-open")
            await pilot.pause()
            assert "暂无法读取" in str(screen.query_one("#intake-status", Static).content)
            assert "无法读取批次：missing-batch" in str(
                screen.query_one("#intake-detail", Static).content
            )
            await pilot.click("#intake-back")
            assert app.screen.id != "intake-workbench"


async def test_intake_preview_guards_and_list_status(tmp_path, repo):
    state = tmp_path / "state"
    core = Core(
        state,
        repo / "examples/mini",
        "demo",
        "https://offline.invalid",
        40000,
        8,
        offline(),
        intake_root=repo,
        intake_execute=False,
    )
    async with Server(state, core.dispatch):
        app = ConcurApp(state)
        async with app.run_test(size=(130, 40)) as pilot:
            await pilot.click("#nav-intake")
            await pilot.pause()
            screen = app.screen
            await pilot.click("#intake-list")
            await pilot.pause()
            assert "最近批次" in str(screen.query_one("#intake-status", Static).content)
            screen.query_one("#intake-target", Input).value = ""
            await pilot.click("#intake-preview")
            await pilot.pause()
            assert "未收到操作结果" in str(screen.query_one("#intake-status", Static).content)
            await screen._evidence()
