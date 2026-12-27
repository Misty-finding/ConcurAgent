"""Opening a project from demo must not start chat or touch the chat root."""

import asyncio
from contextlib import suppress
from pathlib import Path
from threading import Event

import pytest
from textual.pilot import Pilot
from textual.widgets import Button, Input, RichLog, Static
from textual.worker import WorkerCancelled

from concuragent.app.daemon import Core
from concuragent.model.demo import offline
from concuragent.storage.db import database
from concuragent.transport.rpc import Server
from concuragent.ui import project_screen
from concuragent.ui.app import ConcurApp

MINI = Path(__file__).resolve().parents[2] / "examples/mini"


async def _wait_for_button(pilot: Pilot[None], screen_id: str, selector: str) -> Button:
    # The screen can be current and mounted before Pilot has coordinates for its buttons.
    try:
        async with asyncio.timeout(4):
            while True:
                screen = pilot.app.screen
                if screen.id == screen_id:
                    for button in screen.query(selector).results(Button):
                        if button.region and not button.disabled:
                            return button
                await pilot.pause()
    except TimeoutError:
        pytest.fail(
            f"{selector} did not become ready on {screen_id}; current: {pilot.app.screen.id}",
            pytrace=False,
        )


@pytest.mark.parametrize("path", [r"D:\develop\xjtu-lab-booking"])
async def test_demo_path_routes_to_project_confirmation(tmp_path, path, monkeypatch):
    def sentinel(*args):
        pytest.fail("Cancel must not read project files")

    monkeypatch.setattr(project_screen, "inspect_selected", sentinel)
    core = Core(tmp_path, MINI, "demo", "https://offline.invalid", 40000, 8, offline())
    calls = []

    async def dispatch(method, params):
        calls.append(method)
        return await core.dispatch(method, params)

    async with Server(tmp_path, dispatch):
        app = ConcurApp(tmp_path)
        async with app.run_test(size=(115, 35)) as pilot:
            app.query_one("#command", Input).value = path
            await pilot.press("enter")
            await asyncio.gather(*core.pending.values())
            if app.key:
                await app.poll_run(app.key)
                assert "calc.py" in "".join(
                    x.text for x in app.query_one("#messages", RichLog).lines
                )
            assert "run.start" not in calls, (app.last, calls)
            assert app.screen.id == "project-confirm"
            await pilot.press("escape")
        async with database(tmp_path) as db:
            for table in ("runs", "jobs", "model_calls"):
                assert not await db.execute_fetchall(f"SELECT 1 FROM {table}")


async def test_project_switch_ignores_late_read_and_uses_actual_pom(tmp_path, monkeypatch):
    core = Core(tmp_path, MINI, "demo", "https://offline.invalid", 40000, 8, offline())
    a, b = tmp_path / "A/工程 样例", tmp_path / "B/工程 样例"
    for path, version in ((a, "8"), (b, "17")):
        path.mkdir(parents=True)
        (path / "pom.xml").write_text(
            f"<project><properties><java.version>{version}</java.version>"
            "</properties></project>",
            encoding="utf8",
        )
    entered, release, finished = Event(), Event(), Event()
    real = project_screen.inspect_selected

    def controlled(path):
        if path != a:
            return real(path)
        entered.set()
        assert release.wait(5)
        result = real(path)
        finished.set()
        return result

    monkeypatch.setattr(project_screen, "inspect_selected", controlled)
    async with Server(tmp_path, core.dispatch):
        app = ConcurApp(tmp_path)
        async with app.run_test(size=(115, 35)) as pilot:
            try:
                await pilot.press("f3")
                confirm = await _wait_for_button(pilot, "project-confirm", "#confirm")
                app.screen.query_one("#local-path", Input).value = str(a)
                assert await pilot.click(confirm)
                assert await asyncio.to_thread(entered.wait, 4)
                (late_worker,) = (worker for worker in app.workers if worker.group == "inspection")
                switch = await _wait_for_button(pilot, "project-workbench", "#switch-project")
                assert await pilot.click(switch)
                confirm = await _wait_for_button(pilot, "project-confirm", "#confirm")
                assert app.screen.id == "project-confirm"
                app.screen.query_one("#local-path", Input).value = str(b)
                assert await pilot.click(confirm)
                await _wait_for_button(pilot, "project-workbench", "#project-materials")
                assert app.screen.id == "project-workbench"
                summary = app.screen.query_one("#project-summary", Static)
                assert str(b) in str(summary.content)
                assert not finished.is_set()

                # Cancelling the Textual worker does not stop its underlying file read.
                release.set()
                assert await asyncio.to_thread(finished.wait, 4)
                with suppress(WorkerCancelled):
                    await late_worker.wait()
                actual = str(app.screen.query_one("#project-summary", Static).content)
                assert str(b) in actual and "Java：17" in actual and str(a) not in actual
                assert "本次未执行动态测试" in actual and not app.ticket and not app.key
            finally:
                release.set()
    async with database(tmp_path) as db:
        for table in ("runs", "jobs", "model_calls"):
            assert not await db.execute_fetchall(f"SELECT 1 FROM {table}")


async def test_project_workbench_shows_materials_and_manifest(tmp_path):
    project = tmp_path / "预约 工程"
    project.mkdir()
    (project / "pom.xml").write_text(
        "<project><parent><groupId>org.springframework.boot</groupId>"
        "<version>2.7.12</version></parent><properties><java.version>8</java.version>"
        "</properties></project>",
        encoding="utf8",
    )
    (project / "tests").mkdir()
    (project / "tests" / "case.mjs").write_text("export {}", encoding="utf8")
    (project / "tests" / "evidence").mkdir()
    (project / "tests" / "evidence" / "old.json").write_text("{}", encoding="utf8")
    core = Core(tmp_path / "state", MINI, "demo", "https://offline.invalid", 40000, 8, offline())
    async with Server(tmp_path / "state", core.dispatch):
        app = ConcurApp(tmp_path / "state")
        async with app.run_test(size=(115, 35)) as pilot:
            await pilot.press("f3")
            app.screen.query_one("#local-path", Input).value = str(project)
            await pilot.click("#confirm")
            for _ in range(40):
                await pilot.pause(0.05)
                if not app.screen.query_one("#project-materials").disabled:
                    break
            assert not app.screen.query_one("#project-materials").disabled
            await pilot.click("#project-materials")
            detail = str(app.screen.query_one("#project-detail", Static).content)
            assert "测试入口候选" in detail and "历史资料" in detail
            await pilot.click("#project-manifest")
            assert "接入草稿" in str(app.screen.query_one("#project-detail", Static).content)
            await pilot.click("#project-back")
            assert app.screen.id != "project-workbench"
            await pilot.press("f3")
            app.screen.query_one("#local-path", Input).value = str(project / "missing")
            await pilot.click("#confirm")
            await pilot.pause()
            assert "无法打开项目" in str(app.screen.query_one("#project-summary", Static).content)
