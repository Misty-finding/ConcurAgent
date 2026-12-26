import hashlib
from pathlib import Path

import pytest

from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.frame import Frame
from concuragent.reports.experiment import markdown, report
from concuragent.reports.session import query
from concuragent.storage import db as db_module
from concuragent.storage.db import database
from concuragent.storage.journal import Journal
from concuragent.storage.workflow import WorkflowStore


async def test_empty_database_migrates_through_012(tmp_path: Path) -> None:
    async with database(tmp_path) as db:
        records = await db.execute_fetchall("SELECT name FROM migrations ORDER BY name")
        assert len(records) == 13 and records[-1]["name"] == "013_recovery.sql"
        tables = await db.execute_fetchall("SELECT name FROM sqlite_schema WHERE type='table'")
        assert {
            "workflow_schema_meta",
            "run_tasks",
            "task_attempts",
            "operation_receipts",
            "workflow_events",
        } <= {row["name"] for row in tables}
        assert not list(await db.execute_fetchall("PRAGMA foreign_key_check"))


async def test_upgrade_011_preserves_rows_trace_and_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = "a" * 32
    home = tmp_path / "state"
    legacy_package = tmp_path / "legacy_package"
    legacy_migrations = legacy_package / "migrations"
    legacy_migrations.mkdir(parents=True)
    packaged = Path(db_module.__file__).with_name("migrations")
    files = sorted(path for path in packaged.glob("*.sql") if path.name[:3] <= "011")
    assert len(files) == 11
    expected_sha = {}
    for path in files:
        (legacy_migrations / path.name).write_bytes(path.read_bytes())
        expected_sha[path.name] = hashlib.sha256(
            path.read_text(encoding="utf-8").encode()
        ).hexdigest()

    with monkeypatch.context() as patch:
        # Run the production loader against exactly the SQL files shipped in 011.
        patch.setattr(db_module, "__file__", str(legacy_package / "db.py"))
        async with database(home) as db:
            plan = AgentSpec(
                prompt="Inspect example.py", model="demo", endpoint="https://offline.invalid"
            )
            frame = Frame(snapshot="snapshot", origin="origin", answer="Legacy evidence")
            await db.execute(
                "INSERT INTO runs VALUES(?,?,?,?,?,?,?,?)",
                (
                    run_id,
                    str(tmp_path),
                    plan.model_dump_json(),
                    3,
                    "completed",
                    "R10",
                    frame.model_dump_json(),
                    "2026-01-02 03:04:05",
                ),
            )
            await db.execute("INSERT INTO pools VALUES(?,?,?)", (run_id, 100, 3))
            await db.execute(
                "INSERT INTO sessions(id,project) VALUES(?,?)", ("session", str(tmp_path))
            )
            await db.execute(
                """INSERT INTO agent_runs(run_id,session_id,client_key,goal_hash,deadline)
                VALUES(?,?,?,?,?)""",
                (run_id, "session", "legacy-request", "legacy-goal", 0),
            )
            await db.executemany(
                "INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?)",
                [
                    (
                        run_id,
                        1,
                        "R01",
                        "root read",
                        "2026-01-02 03:04:05",
                        5,
                        1,
                        "scripted",
                        "ref-a",
                    ),
                    (
                        run_id,
                        2,
                        "T02",
                        "tool read",
                        "2026-01-02 03:04:06",
                        12,
                        2,
                        "scripted",
                        "ref-b",
                    ),
                    (run_id, 3, "V01", "checked", "2026-01-02 03:04:07", 9, 3, "scripted", "ref-c"),
                ],
            )
            journal = Journal(db, run_id)
            old_run = dict(await journal.load())
            old_events = await journal.events()
        old_trace = await query(home, run_id, "trace")
        old_report = await report(home, run_id)
        old_markdown = markdown(old_report)
        assert old_report["real_requests"] == 0
        assert [row["node"] for row in old_trace["timeline"]] == ["R01", "T02", "V01"]
        assert old_report["status"] == "completed" and "Legacy evidence" in old_markdown

    async with database(home) as db:
        applied = await db.execute_fetchall("SELECT name,sha256 FROM migrations ORDER BY name")
        applied_sha = {row["name"]: row["sha256"] for row in applied}
        assert applied_sha.pop("012_workflow.sql")
        assert applied_sha.pop("013_recovery.sql")
        assert applied_sha == expected_sha
        journal = Journal(db, run_id)
        assert dict(await journal.load()) == old_run
        assert await journal.events() == old_events
        store = WorkflowStore(db)
        assert await store.get_schema_version(run_id) == 1
        assert await store.list_tasks(run_id) == []
        assert await store.list_events(run_id) == []
        assert not list(await db.execute_fetchall("PRAGMA foreign_key_check"))

    assert await query(home, run_id, "trace") == old_trace
    upgraded_report = await report(home, run_id)
    assert upgraded_report == old_report
    assert markdown(upgraded_report) == old_markdown
