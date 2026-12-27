"""Browser acceptance against real managed BFF routes with a stubbed worker probe."""

import asyncio
import json
import socket
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from concuragent.api import BffConfig
from concuragent.app import workflow_plan, workflow_service
from concuragent.app.daemon import Core
from concuragent.app.workflow_service import WorkflowConfig
from concuragent.domains.concurrency.business import fixtures, maven
from concuragent.infra import lab
from concuragent.storage.artifacts import digest
from concuragent.storage.db import database
from concuragent.workflow import LabProbeResult, M1aDeps

WEB = Path(__file__).resolve().parents[1]
UNIT = "group-buy-market"


def write(path: Path, value: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8", newline="\n")
    return path


async def smoke(temp: Path) -> None:
    dist, root, home = WEB / "dist", temp / "source", temp / "state"
    if not (dist / "index.html").is_file():
        raise SystemExit("Build the workbench first: npm --prefix web run build")
    unit, app = root / UNIT, f"{UNIT}-app"
    pom = write(
        unit / "pom.xml",
        f"<project><artifactId>{UNIT}</artifactId>"
        f"<modules><module>{app}</module></modules></project>",
    )
    write(unit / app / "pom.xml", "<project/>")
    write(unit / maven.BOOT / "Application.java", "class Application {}")
    write(unit / maven.BOOT / "config/RedisClientConfig.java", "class RedisClientConfig {}")
    write(
        unit / maven.DCC,
        "\n".join(f'@DCCValue("k{i}:default") private String f{i};' for i in range(5)),
    )
    for _, path, target in maven.TARGETS:
        write(
            unit / path,
            f"class Entry {{\n  public void lockMarketPayOrder() {{\n    {target}\n  }}\n}}\n",
        )
    ddl = "\n".join(f"CREATE TABLE t{i} (\n  id INT\n) ENGINE=InnoDB;" for i in range(10))
    schema = write(unit / fixtures.SCHEMA, ddl)
    # Keep all lab paths disposable. Any attempted effect beyond the probe fails the fixture.
    local_lab = write(temp / "lab" / "compose.yaml", "name: browser-fixture").parent
    env = write(local_lab / "lab.env", "LAB_PASSWORD=fixture-private-credential")
    forbidden = Mock(side_effect=AssertionError("Maven, Docker and model calls are forbidden"))
    probe = Mock(return_value=LabProbeResult(status="blocked", reasons=("browser_fixture",)))
    deps = M1aDeps(
        probe=probe,
        bootstrap=forbidden,
        prepare_workspace=forbidden,
        instrument=forbidden,
        build=forbidden,
        run_trial=forbidden,
        cleanup=forbidden,
    )
    core = Core(
        home,
        root,
        "demo",
        "https://offline.invalid",
        0,
        0,
        forbidden,
        workflow=WorkflowConfig("sha256:" + "c" * 64, 52, ("-Dfixture=private-jvm-flag",)),
        workflow_deps=deps,
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        config = BffConfig(port=listener.getsockname()[1])
    stop = asyncio.Event()
    with (
        patch.object(workflow_service, "LAB_LOCK", temp / "lock"),
        patch.object(lab, "LAB", local_lab),
        patch.object(lab, "ENV", env),
        patch.object(workflow_plan, "_BOOTSTRAP_ENV", env),
        patch.object(fixtures, "DDL_HASH", digest(schema.read_bytes())),
    ):
        server = asyncio.create_task(
            core.serve(stop, bff=config, bff_dist=dist, bff_managed_m1a=True)
        )
        try:
            await asyncio.wait_for(core.ready.wait(), 10)
            bootstrap = json.loads((home / "bff.json").read_bytes())["bootstrap_url"]
            browser = await asyncio.create_subprocess_exec(
                "node",
                str(WEB / "tests/managed-workflow-smoke.mjs"),
                stdin=asyncio.subprocess.PIPE,
            )
            try:
                payload = {
                    "bootstrap": bootstrap,
                    "root": str(root),
                    "pom": str(pom),
                    "schema": str(schema),
                }
                await asyncio.wait_for(browser.communicate(json.dumps(payload).encode()), 45)
                assert browser.returncode == 0, "Managed M1a browser checks failed"
            finally:
                if browser.returncode is None:
                    browser.kill()
                    await browser.wait()
        finally:
            stop.set()
            await asyncio.wait_for(server, 10)
    probe.assert_called_once()
    forbidden.assert_not_called()
    async with database(home) as db:
        rows = await db.execute_fetchall("SELECT status FROM approval_tickets ORDER BY status")
        assert [row[0] for row in rows] == ["consumed", "stale"]
        assert not await db.execute_fetchall("SELECT * FROM model_calls")
    print("PASS: one admitted worker probe, one stale approval, zero Docker, Maven or model calls.")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="concuragent-managed-browser-") as directory:
        asyncio.run(smoke(Path(directory).resolve()))
