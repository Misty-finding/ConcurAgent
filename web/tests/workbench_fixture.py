"""Run the browser smoke against an embedded Core and a disposable workflow ledger."""

import asyncio
import json
import shutil
import socket
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from concuragent.api import BffConfig
from concuragent.app.daemon import Core
from concuragent.contracts.workflow import BudgetSummary, Candidate, VerdictKind, WorkflowReport
from concuragent.model.demo import offline
from concuragent.storage.db import database
from concuragent.storage.journal import Journal
from concuragent.storage.workflow import WorkflowStore
from concuragent.workflow.report import ArtifactManifest, persist_report, put_evidence

WEB = Path(__file__).resolve().parents[1]
RUN = "m2-browser-smoke"
TASK = "inspect-jmm-agent"
GAP = "No runtime trace was collected for this fixture."
EVIDENCE = "Fixture metadata only; no Java runtime was exercised."
PRIVATE = "never-publish-the-private-ledger-frame"


async def seed(home: Path, project: Path) -> tuple[dict[str, str], dict[str, str]]:
    artifacts = home / "artifacts"
    evidence = put_evidence(artifacts, "fixture-evidence.txt", EVIDENCE)
    foreign = put_evidence(artifacts, "other-run.txt", "Private artifact from another Run.")
    report = WorkflowReport(
        snapshot_sha256=evidence.sha256,
        verdict=VerdictKind.PARTIAL,
        java8_runtime_evidence=False,
        cleanup_state="cleanup_pending",
        gaps=(GAP,),
        candidates=(
            Candidate(
                candidate_id="fixture-candidate", claim=GAP, evidence_refs=(evidence.as_ref(),)
            ),
        ),
        budget_summary=BudgetSummary(
            profile_id="smoke", requests_used=0, tokens_used=0, max_requests=0, max_tokens=0
        ),
    )
    report_ref, manifest = persist_report(
        artifacts, report, ArtifactManifest(run_id=RUN, entries=(evidence,))
    )
    async with database(home) as db:
        private = json.dumps({"private": PRIVATE})
        await Journal(db, RUN).create(project, private, private, 0, 0)
        await Journal(db, "other-run").create(project, "{}", "{}", 0, 0)
        store = WorkflowStore(db)
        await store.set_schema_version(RUN, 1)
        await store.create_task(RUN, TASK, "analysis", "pom.xml", "report")
        cleanup = await store.record_operation(RUN, TASK, "cleanup", "fixture")
        await store.update_operation(cleanup.op_id, "cleanup_pending")
        await store.append_event(RUN, "inventory", TASK, "inventory_read", "done")
        await store.append_event(RUN, "cleanup", TASK, "cleanup_receipt", "cleanup_pending")
        await store.append_event(
            "other-run", "report", None, "fixture_only", "done", {"ref": foreign.sha256}
        )
    return {
        "run": RUN,
        "task": TASK,
        "project": str(project),
        "gap": GAP,
        "private": PRIVATE,
        "evidence": EVIDENCE,
        "evidenceSha": evidence.sha256,
        "foreignSha": foreign.sha256,
        "cleanupId": cleanup.op_id,
    }, {"report": report_ref.sha256, "manifest": manifest.sha256}


def snapshot(home: Path, project: Path) -> tuple[list[str], dict[Path, bytes]]:
    # Compare logical SQLite contents rather than WAL/SHM files, which readers may touch.
    uri = (home / "state.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        ledger = list(db.iterdump())
    files = {
        path: path.read_bytes()
        for root in (project, home / "artifacts")
        for path in root.rglob("*")
        if path.is_file()
    }
    return ledger, files


async def smoke(temp: Path) -> None:
    dist, home, project = WEB / "dist", temp / "state", temp / "project"
    if not (dist / "index.html").is_file():
        raise SystemExit("Build the production workbench first: npm --prefix web run build")
    project.mkdir()
    shutil.copyfile(WEB.parent / "infra/java/jmm-agent/pom.xml", project / "pom.xml")
    fixture, report_refs = await seed(home, project)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        config = BffConfig(port=sock.getsockname()[1])
    core = Core(home, project, "demo", "https://offline.invalid", 0, 0, offline())
    stop = asyncio.Event()
    server = asyncio.create_task(core.serve(stop, bff=config, bff_dist=dist))
    try:
        await asyncio.wait_for(core.ready.wait(), timeout=10)
        fixture["bootstrap"] = json.loads((home / "bff.json").read_bytes())["bootstrap_url"]
        baseline = snapshot(home, project)
        browser = await asyncio.create_subprocess_exec(
            "node",
            str(WEB / "tests/workbench-smoke.mjs"),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            assert browser.stdin is not None and browser.stdout is not None
            async with asyncio.timeout(75):
                browser.stdin.write(json.dumps(fixture).encode("utf-8"))
                await browser.stdin.drain()
                browser.stdin.close()
                published = False
                while line := await browser.stdout.readline():
                    if line.strip() != b"append-report-event":
                        print(line.decode("utf-8").rstrip(), flush=True)
                        continue
                    assert not published, "The browser requested the fixture event twice"
                    assert (
                        snapshot(home, project) == baseline
                    ), "Read-only pages changed fixture state"
                    async with database(home) as db:
                        event = await WorkflowStore(db).append_event(
                            RUN, "report", TASK, "report_persisted", "done", report_refs
                        )
                    assert event.seq == 3
                    published = True
                    baseline = snapshot(home, project)
                if await browser.wait() != 0:
                    raise SystemExit("Workbench browser checks failed")
                assert published, "The browser never reached the persisted cursor check"
                assert snapshot(home, project) == baseline, "Read-only pages changed fixture state"
        finally:
            if browser.returncode is None:
                browser.kill()
                await browser.wait()
    finally:
        stop.set()
        await asyncio.wait_for(server, timeout=10)
    print("PASS: SQLite rows, project files and artifacts unchanged except for the fixture event.")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="concuragent-workbench-") as temp:
        asyncio.run(smoke(Path(temp).resolve()))
