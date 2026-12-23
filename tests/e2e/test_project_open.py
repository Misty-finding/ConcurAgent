"""Opening a project from demo must not start chat or touch the chat root."""

import asyncio
from pathlib import Path
from threading import Event

import pytest
from textual.widgets import Input, RichLog, Static

from concuragent.app.daemon import Core
from concuragent.model.demo import offline
from concuragent.storage.db import database
from concuragent.transport.rpc import Server
from concuragent.ui import project_screen
from concuragent.ui.app import ConcurApp

MINI = Path(__file__).resolve().parents[2] / "examples/mini"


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
    entered, release = Event(), Event()
    real = project_screen.inspect_selected

    def controlled(path):
        if path == a:
            entered.set()
            assert release.wait(5)
        return real(path)

    monkeypatch.setattr(project_screen, "inspect_selected", controlled)
    async with Server(tmp_path, core.dispatch):
        app = ConcurApp(tmp_path)
        try:
            async with app.run_test(size=(115, 35)) as pilot:
                await pilot.press("f3")
                app.screen.query_one("#local-path", Input).value = str(a)
                await pilot.click("#confirm")
                assert await asyncio.to_thread(entered.wait, 4)
                for _ in range(20):
                    if app.screen.id == "project-workbench":
                        break
                    await pilot.pause(0.05)
                await pilot.click("#switch-project")
                for _ in range(40):
                    if app.screen.id == "project-confirm":
                        await pilot.pause(0.05)
                        break
                    await pilot.pause(0.05)
                assert app.screen.id == "project-confirm"
                app.screen.query_one("#local-path", Input).value = str(b)
                await pilot.click("#confirm")
                for _ in range(40):
                    if app.screen.id == "project-workbench":
                        await pilot.pause(0.05)
                        break
                    await pilot.pause(0.05)
                assert app.screen.id == "project-workbench"
                await app.workers.wait_for_complete()
                release.set()
                await pilot.pause()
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
