"""Browser transport for the explicitly enabled Core M1a workflow.

Discover the configured project, preview its fixed unit, approve the returned
digest, and start with the returned run and approval IDs. Each mutation key is
reused on retry. After admission the existing run, report and event reads apply.
"""

from collections.abc import Awaitable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel

from concuragent.app.workflow_browser import (
    Approval,
    ApprovalRequest,
    BrowserWorkflow,
    RequestBody,
    RequestId,
    Started,
    StartRequest,
)
from concuragent.app.workflow_plan import PlanPreview
from concuragent.contracts.run import RunError

from .auth import require_session

router = APIRouter(prefix="/api/workflow", dependencies=[Depends(require_session)])


class Project(BaseModel):
    root: str
    unit_id: Literal["group-buy-market"] = "group-buy-market"


class PlanRequest(RequestBody):
    unit_id: Literal["group-buy-market"]


def _core(request: Request, response: Response) -> BrowserWorkflow:
    response.headers["Cache-Control"] = "no-store"
    workflow: BrowserWorkflow = request.app.state.browser_workflow
    return workflow


async def _result[T](call: Awaitable[T]) -> T:
    try:
        return await call
    except RunError as exc:
        reason = str(exc)
        status = {
            "core_not_ready": 503,
            "unknown_approval": 404,
            "workflow_start_failed": 503,
            "workflow_source_unavailable": 422,
            "workflow_plan_unavailable": 422,
        }.get(reason, 409)
        raise HTTPException(status, reason) from None


@router.get("/project")
async def project(request: Request, response: Response) -> Project:
    return Project(root=str(_core(request, response).workflow.root))


@router.post("/plan")
async def plan(body: PlanRequest, request: Request, response: Response) -> PlanPreview:
    return await _result(_core(request, response).preview())


@router.post("/approvals")
async def approve(body: ApprovalRequest, request: Request, response: Response) -> Approval:
    return await _result(_core(request, response).approve(body))


@router.get("/approvals/{run_id}")
async def approval(run_id: RequestId, request: Request, response: Response) -> Approval:
    return await _result(_core(request, response).approval(run_id))


@router.get("/approvals")
async def approvals(
    request: Request,
    response: Response,
    limit: Annotated[int, Query(ge=1, le=50)] = 25,
) -> list[Approval]:
    return await _result(_core(request, response).approvals(limit))


@router.post("/runs/{run_id}/start")
async def start(
    run_id: RequestId, body: StartRequest, request: Request, response: Response
) -> Started:
    return await _result(_core(request, response).start(run_id, body))
