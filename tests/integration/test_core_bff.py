import asyncio
import json
import logging
import socket
import sys
from contextlib import suppress
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from concuragent.api import BffConfig
from concuragent.api.auth import SESSION_COOKIE
from concuragent.app.daemon import Core
from concuragent.app.main import main
from concuragent.contracts.run import RunError
from concuragent.transport.rpc import Client

DEV = "http://127.0.0.1:5173"


def core_for(home: Path) -> Core:
    return Core(home, home.parent, "demo", "https://offline.invalid", 100, 2)


def available_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.parametrize("dev", [True, False])
async def test_core_serves_tcp_and_read_only_bff(
    tmp_path: Path, dev: bool, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="uvicorn")
    caplog.set_level(logging.WARNING, logger="httpx")
    caplog.set_level(logging.WARNING, logger="httpcore")
    home = tmp_path / "state"
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<h1>Workbench</h1>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("const workbench = true;", encoding="utf-8")
    (dist / "bff.json").write_text("not a public file", encoding="utf-8")
    config = BffConfig(port=available_port(), dev_origin=DEV if dev else None)
    core = core_for(home)
    stop = asyncio.Event()
    service = asyncio.create_task(core.serve(stop, bff=config, bff_dist=None if dev else dist))
    try:
        await asyncio.wait_for(core.ready.wait(), timeout=5)
        assert (await Client(home).call("core.info"))["mode"] == "demo"
        with pytest.raises(RunError, match="workflow_start_disabled"):
            await Client(home).call("workflow.start", request_id="1" * 32)
        metadata = json.loads((home / "bff.json").read_bytes())
        tcp_port = json.loads((home / "core.json").read_bytes())["port"]
        assert metadata["port"] == config.port and metadata["dev_origin"] == config.dev_origin
        url = metadata["bootstrap_url"]
        code = parse_qs(urlsplit(url).query)["code"][0]
        async with httpx.AsyncClient(base_url=config.origin, trust_env=False) as browser:
            assert (await browser.get("/api/session")).status_code == 401
            assert (await browser.get(url, headers={"Host": "localhost"})).status_code == 403
            assert (
                await browser.get(url, headers={"Origin": "http://127.0.0.1:5174"})
            ).status_code == 403
            headers = {"Origin": DEV if dev else config.origin}
            bootstrap = await browser.get(url, headers=headers)
            assert bootstrap.status_code == 303
            assert bootstrap.headers["location"] == (DEV + "/" if dev else "/")
            assert (await browser.get(url)).status_code == 401
            info = (await browser.get("/api/session", headers=headers)).json()
            assert info["mode"] == "read_only"
            assert (await browser.get("/api/runs")).json() == {"runs": [], "next_before": None}
            assert (await browser.post("/api/runs/sample/cancel")).status_code == 403
            headers["X-CSRF-Token"] = info["csrf_token"]
            assert (
                await browser.post("/api/runs/sample/cancel", headers=headers)
            ).status_code == 404
            assert (
                await browser.post(
                    "/api/projects/inspect", headers=headers, json={"path": str(tmp_path)}
                )
            ).status_code == 200
            assert (await browser.get("/bff.json")).status_code == 404
            assert (await browser.get("/assets/%2e%2e/bff.json")).status_code == 404
            if dev:
                assert (await browser.get("/")).status_code == 404
            else:
                assert (await browser.get("/")).text == "<h1>Workbench</h1>"
                assert (await browser.get("/assets/app.js")).text == "const workbench = true;"
                assert (await browser.get("/api/missing")).status_code == 404
            secrets = (url, code, browser.cookies[SESSION_COOKIE], info["csrf_token"])
            server_logs = [r.getMessage() for r in caplog.records]
            assert all(secret not in message for message in server_logs for secret in secrets)
    finally:
        if dev:
            # Ctrl+C cancels the Core task when asyncio.run owns the signal handler.
            service.cancel()
            with suppress(asyncio.CancelledError):
                await asyncio.wait_for(service, timeout=5)
        else:
            stop.set()
            await asyncio.wait_for(service, timeout=5)
    assert not core.ready.is_set()
    assert not (home / "core.json").exists() and not (home / "bff.json").exists()
    for port in (config.port, tcp_port):
        with pytest.raises(OSError):
            await asyncio.open_connection("127.0.0.1", port)


async def test_occupied_bff_port_fails_without_advertising_core(tmp_path: Path) -> None:
    home = tmp_path / "state"
    home.mkdir()
    (home / "bff.json").write_text("stale", encoding="utf-8")
    core = core_for(home)
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        config = BffConfig(port=occupied.getsockname()[1])
        with pytest.raises((RunError, OSError)):
            await core.serve(asyncio.Event(), bff=config)
    assert not core.ready.is_set()
    assert not (home / "core.json").exists() and not (home / "bff.json").exists()


async def test_production_cannot_publish_a_dist_containing_state(tmp_path: Path) -> None:
    home = tmp_path / "private-state"
    dist = tmp_path
    (dist / "index.html").write_text("<h1>Workbench</h1>", encoding="utf-8")
    core = core_for(home)
    with pytest.raises(RunError, match="invalid_bff_dist"):
        await core.serve(asyncio.Event(), bff=BffConfig(port=available_port()), bff_dist=dist)
    assert not core.ready.is_set()
    assert not (home / "core.json").exists() and not (home / "bff.json").exists()


async def test_tcp_metadata_failure_closes_bff_without_publishing_bootstrap(tmp_path: Path) -> None:
    home = tmp_path / "state"
    (home / "core.json").mkdir(parents=True)
    core = core_for(home)
    port = available_port()
    with pytest.raises(OSError):
        await core.serve(asyncio.Event(), bff=BffConfig(port=port))
    assert not core.ready.is_set() and not (home / "bff.json").exists()
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", port)


def test_serve_cli_requires_explicit_bff_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["concuragent", "serve", "--root", str(tmp_path), "--demo", "--bff-dev"]
    monkeypatch.setattr(sys, "argv", args)
    assert main() == 1
    assert "--bff" in capsys.readouterr().err
