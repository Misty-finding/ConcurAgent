"""Read-only BFF routes backed by persisted workflow state."""

import json
import re
from asyncio import to_thread
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

import aiosqlite
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from concuragent.app.project_inspection import inspect_selected
from concuragent.contracts.project import ProjectSummary
from concuragent.contracts.run import RunError
from concuragent.contracts.workflow import WorkflowReport
from concuragent.projects.adapter import ModuleInventory
from concuragent.projects.group_buy import GroupBuySuiteAdapter
from concuragent.storage.artifacts import get
from concuragent.storage.workflow import OperationReceipt, Task, TaskAttempt, WorkflowStore
from concuragent.storage.workflow_view import (
    RunKind,
    RunStatus,
    StageAdmission,
    list_attempts,
    list_runs,
    list_stage_admissions,
    read_run,
)
from concuragent.workflow.report import ArtifactManifest

from .auth import BffConfig, require_session
from .sse import stream_events

router = APIRouter(prefix="/api", dependencies=[Depends(require_session)])
_SHA = re.compile(r"[0-9a-f]{64}")
_MAX_SEQ = 2**63 - 1


class InspectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=32767)
    suite: bool = False


class SessionInfo(BaseModel):
    authenticated: Literal[True] = True
    csrf_token: str
    mode: Literal["read_only", "control"] = "read_only"
    dev_origin: str | None


class RunSummary(BaseModel):
    run_id: str
    root: str
    status: str
    revision: int
    cursor: str
    created_at: str
    schema_version: int
    kind: RunKind
    workflow_status: str | None


class RunPage(BaseModel):
    runs: list[RunSummary]
    next_before: int | None = None


class RunMetadata(RunSummary):
    tasks: list[Task]
    attempts: list[TaskAttempt]
    operations: list[OperationReceipt]
    event_cursor: int
    current_stage: str | None
    stage_admissions: list[StageAdmission]


class RunModules(BaseModel):
    run_id: str
    run_tasks: list[Task]


class EnvironmentInfo(BaseModel):
    run_id: str
    environment_bootstrap: list[OperationReceipt]
    cleanup: list[OperationReceipt]


@asynccontextmanager
async def _read_store(request: Request) -> AsyncIterator[WorkflowStore]:
    home: Path = request.app.state.home
    path = home / "state.sqlite3"
    if not await to_thread(path.is_file):
        raise HTTPException(404, "run_not_found")
    # Core owns initialization and migrations. Browser reads only see committed rows.
    async with aiosqlite.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN")
        yield WorkflowStore(db)


async def _run_row(store: WorkflowStore, run_id: str, request: Request) -> aiosqlite.Row:
    root: Path | None = request.app.state.run_root
    row = await read_run(store, run_id, str(root) if root is not None else None)
    if row is None:
        raise HTTPException(404, "run_not_found")
    return row


@router.get("/session")
async def session_info(
    request: Request, response: Response, csrf: Annotated[str, Depends(require_session)]
) -> SessionInfo:
    config: BffConfig = request.app.state.config
    response.headers["Cache-Control"] = "no-store"
    return SessionInfo(
        csrf_token=csrf,
        dev_origin=config.dev_origin,
        mode="control" if request.app.state.enable_control else "read_only",
    )


@router.post("/projects/inspect")
def inspect_project(body: InspectRequest) -> ProjectSummary | ModuleInventory:
    try:
        project = inspect_selected(Path(body.path))
        if body.suite:
            return GroupBuySuiteAdapter().inventory(Path(project.resolved_root))
        return project
    except (RunError, OSError, ValueError):
        raise HTTPException(400, "project_inspection_failed") from None


@router.get("/runs/{run_id}")
async def run_detail(run_id: str, request: Request) -> RunMetadata:
    async with _read_store(request) as store:
        row = await _run_row(store, run_id, request)
        attempts = await list_attempts(store, run_id)
        operations = await store.list_operations(run_id)
        stages = await list_stage_admissions(store, run_id)
        latest = await store._one(
            "SELECT seq FROM workflow_events WHERE run_id=? ORDER BY seq DESC LIMIT 1", (run_id,)
        )
        return RunMetadata(
            **dict(row),
            tasks=await store.list_tasks(run_id),
            attempts=attempts,
            operations=operations,
            event_cursor=latest["seq"] if latest is not None else 0,
            current_stage=(
                stages[-1].stage if stages and row["workflow_status"] == "running" else None
            ),
            stage_admissions=stages,
        )


@router.get("/runs")
async def run_list(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    before: Annotated[int | None, Query(ge=1, le=_MAX_SEQ)] = None,
    status: RunStatus | None = None,
    kind: RunKind | None = None,
) -> RunPage:
    root: Path | None = request.app.state.run_root
    if root is None:
        raise HTTPException(404, "run_scope_not_configured")
    if not await to_thread((request.app.state.home / "state.sqlite3").is_file):
        return RunPage(runs=[])
    async with _read_store(request) as store:
        rows = await list_runs(
            store, str(root), before=before, limit=limit + 1, status=status, kind=kind
        )
    page = rows[:limit]
    return RunPage(
        runs=[RunSummary(**dict(row)) for row in page],
        next_before=page[-1]["position"] if len(rows) > limit else None,
    )


@router.get("/runs/{run_id}/modules")
async def run_modules(run_id: str, request: Request) -> RunModules:
    async with _read_store(request) as store:
        await _run_row(store, run_id, request)
        return RunModules(run_id=run_id, run_tasks=await store.list_tasks(run_id))


@router.get(
    "/runs/{run_id}/events",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
)
async def run_events(
    run_id: str,
    request: Request,
    after_seq: Annotated[int, Query(ge=0, le=_MAX_SEQ)] = 0,
    last_event_id: Annotated[int | None, Header(ge=0, le=_MAX_SEQ)] = None,
    named: bool = True,
    limit: Annotated[int, Query(ge=1, le=500)] = 256,
) -> StreamingResponse:
    async with _read_store(request) as store:
        await _run_row(store, run_id, request)
        cursor = max(after_seq, last_event_id or 0)
        # Prepare the persisted batch before sending headers so failures cannot emit a partial batch.
        try:
            events = [
                event
                async for event in stream_events(
                    store, run_id, after_seq=cursor, limit=limit, named=named
                )
            ]
        except RunError as exc:
            raise HTTPException(409, str(exc)) from None
    return StreamingResponse(
        iter(events), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
    )


async def _report_refs(store: WorkflowStore, run_id: str) -> dict[str, str]:
    async with store.db.execute(
        """SELECT refs FROM workflow_events WHERE run_id=? AND type='report_persisted'
        AND status='done' ORDER BY seq DESC LIMIT 1""",
        (run_id,),
    ) as cursor:
        row = await cursor.fetchone()
    if row is None:
        return {}
    refs: object = json.loads(row["refs"])
    return (
        {key: ref for key, ref in refs.items() if isinstance(ref, str) and _SHA.fullmatch(ref)}
        if isinstance(refs, dict)
        else {}
    )


async def _read_artifact(folder: Path, ref: str, *, failure: str) -> str:
    try:
        return await to_thread(get, folder, ref)
    except (RunError, OSError, UnicodeError):
        raise HTTPException(404, failure) from None


async def _artifact_linked(store: WorkflowStore, folder: Path, run_id: str, ref: str) -> bool:
    # Control events can contain browser-supplied hashes and do not prove artifact ownership.
    direct = await store.db.execute_fetchall(
        """SELECT 1 FROM artifacts WHERE run_id=:id AND digest=:ref
        UNION ALL SELECT 1 FROM run_tasks WHERE run_id=:id AND checkpoint_ref=:ref
        UNION ALL SELECT 1 FROM task_attempts WHERE run_id=:id AND artifact_ref=:ref
        UNION ALL SELECT 1 FROM operation_receipts WHERE run_id=:id AND result_ref=:ref
        UNION ALL SELECT 1 FROM workflow_events, json_tree(workflow_events.refs)
        WHERE run_id=:id AND stage<>'control' AND json_tree.atom=:ref LIMIT 1""",
        {"id": run_id, "ref": ref},
    )
    if direct:
        return True
    manifest_ref = (await _report_refs(store, run_id)).get("manifest")
    if manifest_ref is None:
        return False
    raw = await _read_artifact(folder, manifest_ref, failure="artifact_not_found")
    manifest = ArtifactManifest.model_validate_json(raw)
    return manifest.run_id == run_id and any(entry.sha256 == ref for entry in manifest.entries)


@router.get("/runs/{run_id}/artifacts/{ref}", response_class=PlainTextResponse)
async def artifact(run_id: str, ref: str, request: Request) -> PlainTextResponse:
    if not _SHA.fullmatch(ref):
        raise HTTPException(400, "bad_reference")
    folder: Path = request.app.state.artifacts_dir
    async with _read_store(request) as store:
        await _run_row(store, run_id, request)
        if not await _artifact_linked(store, folder, run_id, ref):
            raise HTTPException(404, "artifact_not_found")
    content = await _read_artifact(folder, ref, failure="artifact_not_found")
    return PlainTextResponse(content, headers={"X-Content-Type-Options": "nosniff"})


@router.get("/runs/{run_id}/report")
async def run_report(run_id: str, request: Request) -> WorkflowReport:
    async with _read_store(request) as store:
        await _run_row(store, run_id, request)
        report_ref = (await _report_refs(store, run_id)).get("report")
    if report_ref is None:
        raise HTTPException(404, "report_not_found")
    folder: Path = request.app.state.artifacts_dir
    content = await _read_artifact(folder, report_ref, failure="report_not_found")
    return WorkflowReport.model_validate_json(content)


@router.get("/environments/{run_id}")
async def environment(run_id: str, request: Request) -> EnvironmentInfo:
    async with _read_store(request) as store:
        await _run_row(store, run_id, request)
        receipts = await store.list_operations(run_id)
    return EnvironmentInfo(
        run_id=run_id,
        environment_bootstrap=[item for item in receipts if item.kind == "environment_bootstrap"],
        cleanup=[item for item in receipts if item.kind == "cleanup"],
    )
