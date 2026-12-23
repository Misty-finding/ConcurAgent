"""E2E Textual Pilot tests for user-initiated booking report inspection."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from threading import Event

from textual.widgets import Button, Input, Select, Static

from concuragent.app.daemon import Core
from concuragent.domains.booking.evidence import EXPORT_FORMAT, LEGACY_CHECK_NAME, SCENARIO_ID
from concuragent.model.demo import offline
from concuragent.storage.artifacts import digest
from concuragent.storage.db import database
from concuragent.transport.rpc import Server
from concuragent.ui import project_screen
from concuragent.ui.app import ConcurApp

MINI = Path(__file__).resolve().parents[2] / "examples/mini"


def _make_booking_project(root: Path) -> str:
    (root / "server").mkdir(parents=True)
    (root / "tests" / "evidence").mkdir(parents=True)
    (root / "server" / "pom.xml").write_text(
        "<project><parent><groupId>org.springframework.boot</groupId>"
        "<version>2.7.12</version></parent><properties><java.version>8</java.version>"
        "</properties></project>",
        encoding="utf-8",
    )
    (root / "tests" / "evidence" / "legacy.json").write_text(
        json.dumps({"checks": [{"name": LEGACY_CHECK_NAME, "passed": True, "milliseconds": 120}]}),
        encoding="utf-8",
    )
    proj_id = digest(os.path.normcase(str(root.resolve())).encode())
    raw = b'{"ok":1}'
    for name in ("r.json", "s.json", "d.json"):
        (root / "tests" / "evidence" / name).write_bytes(raw)
    export = {
        "schema_version": 1,
        "format": EXPORT_FORMAT,
        "scenario_id": SCENARIO_ID,
        "task_id": "task-ui",
        "source_origin": "approved_isolated_runner",
        "suite_version": "booking-it@v1",
        "module": "server",
        "project_id": proj_id,
        "snapshot_digest": digest(b"snap"),
        "input_fingerprint": digest(b"input"),
        "started_at": "2026-12-23T10:00:00Z",
        "finished_at": "2026-12-23T10:00:05Z",
        "execution_status": "completed",
        "admission": {
            "total": 10,
            "accepted": 1,
            "rejected_participation": 9,
            "rate_limited": 0,
            "other": 0,
        },
        "effect": {
            "terminal_collected": True,
            "team_count": 1,
            "occupied_groups": 1,
            "redis_participant_bound": True,
            "redis_slot_occupancy": 1,
            "duplicate_sql_zero": True,
        },
        "cleanup": "verified",
        "artifacts": [
            {"name": "r.json", "role": "raw_responses", "sha256": digest(raw)},
            {"name": "s.json", "role": "sql_snapshot", "sha256": digest(raw)},
            {"name": "d.json", "role": "redis_snapshot", "sha256": digest(raw)},
        ],
    }
    (root / "tests" / "evidence" / "export.json").write_text(json.dumps(export), encoding="utf-8")
    return proj_id


async def _wait_screen(pilot, app, screen_id: str) -> None:
    for _ in range(40):
        if app.screen.id == screen_id:
            await pilot.pause(0.05)
            return
        await pilot.pause(0.05)
    raise AssertionError(f"Timed out waiting for screen {screen_id}, got {app.screen.id}")


async def _wait_detail(pilot, app, token: str) -> str:
    for _ in range(40):
        text = str(app.screen.query_one("#project-detail", Static).content)
        if token in text:
            return text
        await pilot.pause(0.05)
    return str(app.screen.query_one("#project-detail", Static).content)


async def test_project_report_picker_cancel_legacy_export_and_error(tmp_path, monkeypatch):
    project = tmp_path / "booking"
    _make_booking_project(project)
    state = tmp_path / "state"
    core = Core(state, MINI, "demo", "https://offline.invalid", 40000, 8, offline())
    calls: list[str] = []
    reads: list[str] = []
    real_load = project_screen.load_booking_report

    def spy_load(*args, **kwargs):
        reads.append(args[1])
        return real_load(*args, **kwargs)

    monkeypatch.setattr(project_screen, "load_booking_report", spy_load)

    async def dispatch(method, params):
        calls.append(method)
        return await core.dispatch(method, params)

    async with Server(state, dispatch):
        app = ConcurApp(state)
        async with app.run_test(size=(120, 38)) as pilot:
            await pilot.press("f3")
            await _wait_screen(pilot, app, "project-confirm")
            app.screen.query_one("#local-path", Input).value = str(project)
            await pilot.click("#confirm")
            await _wait_screen(pilot, app, "project-workbench")
            for _ in range(40):
                if not app.screen.query_one("#project-report", Button).disabled:
                    break
                await pilot.pause(0.05)

            # Cancel reads nothing
            await pilot.click("#project-report")
            await _wait_screen(pilot, app, "report-picker")
            await pilot.click("#cancel-report")
            await _wait_screen(pilot, app, "project-workbench")
            assert reads == []

            # Select legacy report -> historical_record
            await pilot.click("#project-report")
            await _wait_screen(pilot, app, "report-picker")
            app.screen.query_one("#report-select", Select).value = "tests/evidence/legacy.json"
            await pilot.click("#open-report")
            await _wait_screen(pilot, app, "project-workbench")
            legacy_text = await _wait_detail(pilot, app, "历史记录 · 当前版本未验证")
            assert "当时记录为通过" in legacy_text
            assert "受理次数：" in legacy_text and "最终业务效果：" in legacy_text

            # Select trusted export without full snapshot binding -> insufficient_evidence (honest!)
            await pilot.click("#project-report")
            await _wait_screen(pilot, app, "report-picker")
            app.screen.query_one("#report-path", Input).value = "tests/evidence/export.json"
            await pilot.click("#open-report")
            await _wait_screen(pilot, app, "project-workbench")
            export_text = await _wait_detail(pilot, app, "已执行但证据不足 / 待对账")
            assert "未提供当前快照摘要" in export_text

            # Invalid traversal path rejected
            await pilot.click("#project-report")
            await _wait_screen(pilot, app, "report-picker")
            app.screen.query_one("#report-path", Input).value = "../secret.json"
            await pilot.click("#open-report")
            await _wait_screen(pilot, app, "project-workbench")
            err_text = await _wait_detail(pilot, app, "无法核验报告")
            assert "相对 JSON 路径" in err_text or "超出允许范围" in err_text

            assert "run.start" not in calls
    async with database(state) as db:
        for table in ("runs", "jobs", "model_calls"):
            assert not await db.execute_fetchall(f"SELECT 1 FROM {table}")


async def test_late_report_read_dropped_after_project_switch(tmp_path, monkeypatch):
    proj_a, proj_b = tmp_path / "A", tmp_path / "B"
    _make_booking_project(proj_a)
    _make_booking_project(proj_b)
    state = tmp_path / "state"
    core = Core(state, MINI, "demo", "https://offline.invalid", 40000, 8, offline())
    entered, release = Event(), Event()
    real_load = project_screen.load_booking_report

    def slow_load(root, rel, **kwargs):
        if Path(root) == proj_a.resolve():
            entered.set()
            assert release.wait(5)
        return real_load(root, rel, **kwargs)

    monkeypatch.setattr(project_screen, "load_booking_report", slow_load)
    async with Server(state, core.dispatch):
        app = ConcurApp(state)
        try:
            async with app.run_test(size=(120, 38)) as pilot:
                await pilot.press("f3")
                await _wait_screen(pilot, app, "project-confirm")
                app.screen.query_one("#local-path", Input).value = str(proj_a)
                await pilot.click("#confirm")
                await _wait_screen(pilot, app, "project-workbench")
                for _ in range(40):
                    if not app.screen.query_one("#project-report", Button).disabled:
                        break
                    await pilot.pause(0.05)

                await pilot.click("#project-report")
                await _wait_screen(pilot, app, "report-picker")
                app.screen.query_one("#report-path", Input).value = "tests/evidence/legacy.json"
                await pilot.click("#open-report")
                assert await asyncio.to_thread(entered.wait, 4)

                # Switch to B before A's report finishes
                await pilot.click("#switch-project")
                await _wait_screen(pilot, app, "project-confirm")
                app.screen.query_one("#local-path", Input).value = str(proj_b)
                await pilot.click("#confirm")
                await _wait_screen(pilot, app, "project-workbench")
                for _ in range(40):
                    if str(proj_b) in str(app.screen.query_one("#project-summary", Static).content):
                        break
                    await pilot.pause(0.05)

                release.set()
                await pilot.pause(0.2)
                detail = str(app.screen.query_one("#project-detail", Static).content)
                assert detail == ""
        finally:
            release.set()
