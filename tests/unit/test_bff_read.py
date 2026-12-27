"""Exercise the local browser boundary against real SQLite and content-addressed files."""

import asyncio
import json
import subprocess
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from httpx import ASGITransport, AsyncClient, Response
from pydantic import ValidationError

from concuragent.api import BffConfig, create_bff_app, write_bff_info
from concuragent.api import routes_read as routes
from concuragent.api.app import uvicorn_config
from concuragent.api.auth import SESSION_COOKIE, redact_bootstrap
from concuragent.api.sse import format_sse, stream_events
from concuragent.app.daemon import Core
from concuragent.contracts.run import RunError
from concuragent.contracts.workflow import BudgetSummary, VerdictKind, WorkflowReport
from concuragent.model.responses import Responses
from concuragent.storage.artifacts import put
from concuragent.storage.db import database
from concuragent.storage.journal import Journal
from concuragent.storage.workflow import WorkflowEvent, WorkflowStore
from concuragent.workflow.report import ArtifactManifest, persist_report, put_evidence

CONFIG = BffConfig(port=8123)
DEV = "http://127.0.0.1:5173"


def bootstrap_url(home: Path) -> str:
    return str(json.loads((home / "bff.json").read_bytes())["bootstrap_url"])


@pytest.fixture
async def client(tmp_path: Path) -> AsyncIterator[AsyncClient]:
    app = create_bff_app(tmp_path, CONFIG)
    async with AsyncClient(transport=ASGITransport(app=app), base_url=CONFIG.origin) as browser:
        yield browser


async def login(client: AsyncClient, home: Path) -> str:
    response = await client.get(bootstrap_url(home))
    assert response.status_code == 303
    session = await client.get("/api/session")
    assert session.status_code == 200
    return str(session.json()["csrf_token"])


async def test_bootstrap_cookie_and_single_use(client: AsyncClient, tmp_path: Path) -> None:
    url = bootstrap_url(tmp_path)
    code = parse_qs(urlsplit(url).query)["code"][0]
    assert len(code) == 43
    assert (await client.get("/api/session")).status_code == 401
    for params in ({}, {"code": "假造"}, {"code": [code, code]}):
        rejected = await client.get("/__bootstrap", params=params)
        assert rejected.status_code == 401 and code not in rejected.text
        assert "set-cookie" not in rejected.headers

    results = await asyncio.gather(client.get(url), client.get(url))
    assert sorted(reply.status_code for reply in results) == [303, 401]
    redirect = next(reply for reply in results if reply.status_code == 303)
    assert redirect.headers["location"] == "/" and code not in redirect.text
    assert redirect.headers["referrer-policy"] == "no-referrer"
    assert redirect.headers["cache-control"] == "no-store"
    cookie = redirect.headers["set-cookie"].lower()
    assert all(attribute in cookie for attribute in ["httponly", "samesite=strict", "path=/api"])
    assert (await client.get(url)).status_code == 401
    assert (await client.get("/__bootstrap", params={"code": ""})).status_code == 401

    response = await client.get("/api/session", headers={"Origin": CONFIG.origin})
    info = response.json()
    assert info == {
        "authenticated": True,
        "csrf_token": info["csrf_token"],
        "mode": "read_only",
        "dev_origin": None,
    }
    assert response.headers["cache-control"] == "no-store"
    assert info["csrf_token"] != client.cookies[SESSION_COOKIE]
    assert client.cookies[SESSION_COOKIE] not in response.text
    assert (await client.get("/bff.json")).status_code == 404


@pytest.mark.parametrize("age", [59.999, 60.0, 60.001])
async def test_bootstrap_ttl(tmp_path: Path, age: float) -> None:
    created = datetime(2026, 12, 26, tzinfo=UTC)
    now = created
    app = create_bff_app(tmp_path, CONFIG, clock=lambda: now)
    now = created + timedelta(seconds=age)
    async with AsyncClient(transport=ASGITransport(app=app), base_url=CONFIG.origin) as client:
        response = await client.get(bootstrap_url(tmp_path))
        assert response.status_code == (303 if age < 60 else 401)


@pytest.mark.parametrize(
    "values",
    [{"host": "0.0.0.0"}, {"dev_origin": "http://evil.example"}, {"dev_origin": DEV + "/api"}],
)
def test_config_rejects_nonlocal_endpoints(values: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        BffConfig(port=8123, **values)  # type: ignore[arg-type]


async def test_exact_host_origin_and_csrf(client: AsyncClient, tmp_path: Path) -> None:
    url = bootstrap_url(tmp_path)
    assert (await client.get(url, headers={"Host": "evil.example"})).status_code == 403
    for origin in ("http://evil.example", "null", CONFIG.origin + "/", DEV):
        assert (await client.get(url, headers={"Origin": origin})).status_code == 403
    csrf = await login(client, tmp_path)
    for headers in (
        [("Host", "127.0.0.1:8124")],
        [("Host", "evil.example"), ("X-Forwarded-Host", "127.0.0.1:8123")],
        [("Host", "127.0.0.1:8123"), ("Host", "evil.example")],
        [("Origin", CONFIG.origin), ("Origin", "http://evil.example")],
    ):
        assert (await client.get("/api/session", headers=headers)).status_code == 403
    for headers in (
        {},
        {"X-CSRF-Token": "wrong"},
        {"X-CSRF-Token": csrf, "Origin": "http://evil.example"},
    ):
        response = await client.post(
            "/api/projects/inspect", json={"path": str(tmp_path)}, headers=headers
        )
        assert response.status_code == 403
    for method in ("PUT", "PATCH", "DELETE"):
        assert (await client.request(method, "/api/session")).status_code == 403
        assert (await client.request(method, "/not-an-api")).status_code == 401
    client.cookies.clear()
    assert (
        await client.get("/api/session?session_id=fake", headers={"X-CSRF-Token": csrf})
    ).status_code == 401
    client.cookies.set(SESSION_COOKIE, "forged", path="/api")
    assert (await client.get("/api/runs/run", headers={"X-CSRF-Token": csrf})).status_code == 401


async def test_dev_proxy_origin_and_redirect(tmp_path: Path) -> None:
    config = BffConfig(port=80, dev_origin=DEV + "/")
    app = create_bff_app(tmp_path, config)
    async with AsyncClient(transport=ASGITransport(app=app), base_url=config.origin) as client:
        response = await client.get(bootstrap_url(tmp_path), headers={"Origin": DEV})
        assert response.status_code == 303
        assert response.headers["location"] == DEV + "/"
        session = await client.get("/api/session", headers={"Origin": DEV})
        assert session.json()["dev_origin"] == DEV
        inspect = await client.post(
            "/api/projects/inspect",
            headers={"Origin": DEV, "X-CSRF-Token": session.json()["csrf_token"]},
            json={"path": str(tmp_path)},
        )
        assert inspect.status_code == 200
    server = uvicorn_config(app, config)
    assert (server.host, server.port, server.access_log, server.proxy_headers) == (
        "127.0.0.1",
        80,
        False,
        False,
    )


async def test_project_inspection_has_no_side_effects(
    client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def forbidden(*args: object, **kwargs: object) -> None:
        calls.append("side effect")
        raise AssertionError("inspect invoked an execution boundary")

    monkeypatch.setattr(Core, "dispatch", forbidden)
    monkeypatch.setattr(Responses, "send", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    csrf = await login(client, tmp_path)
    assert not (tmp_path / "state.sqlite3").exists()
    project = tmp_path / "group-buy-market"
    project.mkdir()
    (project / "pom.xml").write_text("<project/>", encoding="utf-8")
    headers = {"X-CSRF-Token": csrf}
    async with database(tmp_path) as db:
        generic = await client.post(
            "/api/projects/inspect", json={"path": str(project)}, headers=headers
        )
        assert generic.json()["build_files"] == ["pom.xml"]
        suite = await client.post(
            "/api/projects/inspect", json={"path": str(tmp_path), "suite": True}, headers=headers
        )
        assert suite.json()["units"][0]["unit_id"] == "group-buy-market"
        for table in ("runs", "jobs", "model_calls"):
            assert (await db.execute_fetchall(f"SELECT count(*) FROM {table}"))[0][0] == 0
    assert calls == []
    bad = await client.post("/api/projects/inspect", json={"path": "relative"}, headers=headers)
    assert bad.status_code == 400 and "relative" not in bad.text


async def test_openapi_and_errors_are_safe(
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    schema = await client.get("/openapi.json")
    assert schema.status_code == 200
    paths = schema.json()["paths"]
    assert "/__bootstrap" not in paths
    assert paths["/api/session"]["get"]["security"]
    assert (
        "text/event-stream"
        in paths["/api/runs/{run_id}/events"]["get"]["responses"]["200"]["content"]
    )

    csrf = await login(client, tmp_path)
    value = client.cookies[SESSION_COOKIE]
    assert value is not None
    secret_text = f"session_id={value}; code=never-log-this"
    headers = {"X-CSRF-Token": csrf}
    validation = await client.post(
        "/api/projects/inspect", json={"path": [secret_text]}, headers=headers
    )
    assert validation.status_code == 422 and value not in validation.text

    def broken(_: Path) -> None:
        raise RuntimeError(secret_text)

    monkeypatch.setattr(routes, "inspect_selected", broken)
    response = await client.post("/api/projects/inspect", json={"path": "."}, headers=headers)
    assert response.status_code == 500 and response.json() == {"detail": "internal_error"}
    assert value not in caplog.text and "never-log-this" not in caplog.text
    assert (await client.get("/api/runs/run")).status_code == 404
    assert not (tmp_path / "state.sqlite3").exists()


async def test_reads_from_persisted_run(client: AsyncClient, tmp_path: Path) -> None:
    artifacts = tmp_path / "artifacts"
    async with database(tmp_path) as db:
        for name in ("run", "other"):
            await Journal(db, name).create(tmp_path, '{"private":"not-browser-data"}', "{}", 0, 0)
        store = WorkflowStore(db)
        await store.set_schema_version("run", 2)
        await store.create_task("run", "market", "analysis", "group-buy-market", "report")
        for kind in ("environment_bootstrap", "cleanup", "build"):
            entry = await store.record_operation("run", "market", kind, "hash")
            await store.update_operation(entry.op_id, "done")
        raw = put_evidence(artifacts, "evidence.txt", "只读工件")
        broken = put(artifacts, "before")
        (artifacts / broken).write_text("after", encoding="utf-8")
        direct = put(artifacts, "direct")
        report = WorkflowReport(
            snapshot_sha256="a" * 64,
            verdict=VerdictKind.PARTIAL,
            java8_runtime_evidence=False,
            cleanup_state="done",
            budget_summary=BudgetSummary(
                profile_id="test", requests_used=0, tokens_used=0, max_requests=0, max_tokens=0
            ),
        )
        report_ref, manifest_ref = persist_report(
            artifacts, report, ArtifactManifest(run_id="run", entries=(raw,))
        )
        await store.append_event(
            "run",
            "report",
            "market",
            "report_persisted",
            "done",
            {
                "report": report_ref.sha256,
                "manifest": manifest_ref.sha256,
                "extras": [broken, direct],
            },
        )

    await login(client, tmp_path)
    response = await client.get("/api/runs/run")
    detail = response.json()
    assert detail["run_id"] == "run" and detail["schema_version"] == 2
    assert len(detail["operations"]) == 3 and "not-browser-data" not in response.text
    assert (await client.get("/api/runs/other")).json()["schema_version"] == 1
    assert (await client.get("/api/runs/unknown")).status_code == 404
    assert (await client.get("/api/runs/run/modules")).json()["run_tasks"] == detail["tasks"]
    route = "/api/runs/run/artifacts/"
    assert (await client.get(route + raw.sha256)).text == "只读工件"
    assert (await client.get(route + direct)).text == "direct"
    for ref in ("x", "%2e%2e%5csecret", "a" * 64, broken):
        assert (await client.get(route + ref)).status_code in (400, 404)
    assert (await client.get(f"/api/runs/other/artifacts/{raw.sha256}")).status_code == 404
    assert (await client.get("/api/runs/run/report")).json() == report.model_dump(mode="json")
    assert (await client.get("/api/runs/other/report")).status_code == 404
    env = (await client.get("/api/environments/run")).json()
    assert [env[key][0]["state"] for key in ("environment_bootstrap", "cleanup")] == [
        "done",
        "done",
    ]


def frames(response: Response) -> list[tuple[str, str, dict[str, object]]]:
    result = []
    for frame in response.text.strip().split("\n\n"):
        if frame:
            identity, event_type, data = frame.splitlines()
            result.append((identity, event_type, json.loads(data.removeprefix("data: "))))
    return result


async def test_sse_resume(client: AsyncClient, tmp_path: Path) -> None:
    await login(client, tmp_path)
    url = "/api/runs/run/events"
    async with database(tmp_path) as db:
        await Journal(db, "run").create(tmp_path, "{}", "{}", 0, 0)
        store = WorkflowStore(db)
        for _ in range(2):
            await store.append_event("run", "build", "market", "stage", "running")
        first = await client.get(url)
        assert first.status_code == 200
        assert first.headers["content-type"].startswith("text/event-stream")
        assert first.headers["cache-control"] == "no-cache"
        for _ in range(2):
            await store.append_event("run", "build", "market", "stage", "running")

    resumed = await client.get(url, params={"after_seq": 2})
    events = frames(first) + frames(resumed)
    assert [row[0] for row in events] == ["id: 1", "id: 2", "id: 3", "id: 4"]
    assert [row[2]["seq"] for row in events] == [1, 2, 3, 4]
    assert all(row[1] == "event: stage" for row in events)
    replay = await client.get(url, params={"after_seq": 1}, headers={"Last-Event-ID": "2"})
    assert frames(replay) == frames(resumed)
    browser = await client.get(url, params={"after_seq": 2, "named": "false"})
    assert browser.text == resumed.text.replace("event: stage\n", "")
    assert (await client.get(url, params={"after_seq": 4})).text == ""
    assert (await client.get(url, params={"after_seq": -1})).status_code == 422


async def test_sse_helper_respects_limit_and_rejects_gaps(tmp_path: Path) -> None:
    async with database(tmp_path) as db:
        await Journal(db, "run").create(tmp_path, "{}", "{}", 0, 0)
        store = WorkflowStore(db)
        row = await store.append_event("run", "build", None, "stage", "running")
        assert [event async for event in stream_events(store, "run", limit=1)] == [format_sse(row)]
        assert [event async for event in stream_events(store, "run", limit=0)] == []
        with pytest.raises(RunError, match="invalid_event_cursor"):
            await anext(stream_events(store, "run", limit=-1))
        await db.execute("UPDATE workflow_events SET seq=2 WHERE run_id='run'")
        with pytest.raises(RunError, match="event_sequence_gap"):
            await anext(stream_events(store, "run"))
    invalid: WorkflowEvent = replace(row, type="bad\ninjected")
    with pytest.raises(RunError, match="invalid_event_type"):
        format_sse(invalid)


def test_write_bff_info_and_redact(tmp_path: Path) -> None:
    url = CONFIG.origin + "/__bootstrap?code=private-code&other=value"
    file = write_bff_info(tmp_path, CONFIG, url)
    assert file == tmp_path / "bff.json"
    assert json.loads(file.read_bytes()) == {
        "host": "127.0.0.1",
        "port": 8123,
        "dev_origin": None,
        "bootstrap_url": url,
    }
    assert redact_bootstrap(url) == url.replace("private-code", "[REDACTED]")
    assert redact_bootstrap("code=standalone") == "code=[REDACTED]"
    assert list(tmp_path.iterdir()) == [file]
