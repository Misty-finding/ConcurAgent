"""Core-owned approval and admission for embedded browser requests."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from functools import partial
from typing import Annotated, Literal
from uuid import uuid4

import aiosqlite
from pydantic import BaseModel, ConfigDict, Field

from concuragent.app.workflow_plan import (
    START_ACTION,
    PlanPreview,
    WorkflowPlan,
    canonical,
    checked_deps,
    freeze_source,
    plan_digest,
    preview,
)
from concuragent.app.workflow_service import WORKFLOW_KIND, ManagedWorkflow, wait_quiescent
from concuragent.contracts.frame import Frame
from concuragent.contracts.run import RunError
from concuragent.contracts.workflow import Sha256
from concuragent.projects._inventory import MARKET
from concuragent.storage.artifacts import digest
from concuragent.storage.db import database, transaction
from concuragent.storage.recovery import utc_now
from concuragent.storage.workflow import WorkflowStore
from concuragent.workflow import M1aDeps
from concuragent.workflow.startup import ADMITTED_CURSOR

RequestId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
_TTL = timedelta(minutes=10)
_DRAFT = "M1A_APPROVED"
_SELECT = """SELECT r.id, r.status AS run_status, r.cursor, r.plan, t.*
    FROM runs r JOIN approval_tickets t ON t.run_id=r.id
    WHERE r.root=? AND CASE WHEN json_valid(r.plan) THEN
      json_extract(r.plan,'$.workflow')='single-entry-m1a' AND
      json_extract(r.plan,'$.browser_approval_id')=t.approval_hash END"""


class RequestBody(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class ApprovalRequest(RequestBody):
    request_id: RequestId
    plan_digest: Sha256


class StartRequest(ApprovalRequest):
    approval_id: RequestId


class Approval(BaseModel):
    run_id: str
    approval_id: str
    plan_digest: Sha256
    action: Literal["execute_m1a"] = START_ACTION
    status: Literal["approved", "stale", "consumed"]
    expires_at: str
    plan: WorkflowPlan


class Started(BaseModel):
    run_id: str
    replayed: bool


def _now() -> str:
    return utc_now().isoformat(timespec="microseconds")


def _approval(row: aiosqlite.Row) -> Approval:
    status = row["status"]
    if status == "approved" and row["expires_at"] <= _now():
        status = "stale"
    return Approval(
        run_id=row["id"],
        approval_id=row["approval_hash"],
        plan_digest=row["plan_ref"],
        status=status,
        expires_at=row["expires_at"],
        plan=_approved_plan(row),
    )


def _approved_plan(row: aiosqlite.Row) -> WorkflowPlan:
    plan = WorkflowPlan.model_validate_json(canonical(json.loads(row["plan"])["browser_plan"]))
    if plan_digest(plan) != row["plan_ref"]:
        raise RunError("stale_plan")
    return plan


def _action_hash(run: str, plan: str) -> str:
    return digest(canonical((START_ACTION, run, plan)).encode())


class BrowserWorkflow:
    def __init__(
        self,
        workflow: ManagedWorkflow,
        gate: asyncio.Lock,
        ready: asyncio.Event,
        legacy_busy: Callable[[], bool],
    ) -> None:
        self.workflow, self.gate, self.ready, self.legacy_busy = workflow, gate, ready, legacy_busy

    def require_ready(self) -> None:
        if not self.ready.is_set():
            raise RunError("core_not_ready")

    async def preview(self) -> PlanPreview:
        self.require_ready()
        return await asyncio.to_thread(
            preview,
            self.workflow.root,
            self.workflow.config,
            home=self.workflow.home,
            artifacts=self.workflow.artifacts,
        )

    @asynccontextmanager
    async def _reader(self) -> AsyncIterator[WorkflowStore | None]:
        path = self.workflow.home.resolve() / "state.sqlite3"
        if not await asyncio.to_thread(path.is_file):
            yield None
            return
        async with aiosqlite.connect(path.as_uri() + "?mode=ro", uri=True) as db:
            db.row_factory = aiosqlite.Row
            yield WorkflowStore(db)

    async def _row(
        self, store: WorkflowStore, key: str, *, by: Literal["id", "approval", "start"] = "id"
    ) -> aiosqlite.Row | None:
        predicate = {
            "id": "r.id=?",
            "approval": "json_extract(r.plan,'$.browser_approval_request')=?",
            "start": "json_extract(r.plan,'$.browser_start_request')=?",
        }[by]
        # Use CASE to avoid evaluating JSON functions against a legacy malformed plan.
        return await store._one(
            _SELECT + f" AND CASE WHEN json_valid(r.plan) THEN {predicate} END",
            (str(self.workflow.root), key),
        )

    async def approval(self, run_id: str) -> Approval:
        self.require_ready()
        async with self._reader() as store:
            row = None if store is None else await self._row(store, run_id)
        if row is None:
            raise RunError("unknown_approval")
        return _approval(row)

    async def approvals(self, limit: int) -> list[Approval]:
        self.require_ready()
        async with self._reader() as store:
            if store is None:
                return []
            rows = await store.db.execute_fetchall(
                _SELECT
                + " AND t.status='approved' AND t.expires_at>? ORDER BY r.rowid DESC LIMIT ?",
                (str(self.workflow.root), _now(), limit),
            )
        return [_approval(row) for row in rows]

    async def approve(self, req: ApprovalRequest) -> Approval:
        async with self.gate:
            self.require_ready()
            return await wait_quiescent(asyncio.create_task(self._approve(req)))

    async def _approve(self, req: ApprovalRequest) -> Approval:
        async with self._reader() as store:
            old = None if store is None else await self._row(store, req.request_id, by="approval")
        if old is not None:
            if old["plan_ref"] != req.plan_digest:
                raise RunError("request_id_conflict")
            return _approval(old)
        current = await self.preview()
        if current.plan_digest != req.plan_digest:
            raise RunError("stale_plan")
        if current.plan.blockers:
            raise RunError("workflow_plan_blocked")
        run, approval = uuid4().hex, uuid4().hex
        record = canonical(
            {
                "workflow": WORKFLOW_KIND,
                "browser_plan": current.plan.model_dump(mode="json"),
                "browser_approval_id": approval,
                "browser_approval_request": req.request_id,
            }
        )
        async with database(self.workflow.home) as db, transaction(db):
            now = utc_now()
            stamp, expiry = (v.isoformat(timespec="microseconds") for v in (now, now + _TTL))
            # The existing approval ledger FK requires a run identity. This draft
            # has no worker, hold, attempt or side effects. It is never a legacy Run.
            frame = Frame(snapshot="", origin="").model_dump_json()
            await db.execute(
                "INSERT INTO runs(id,root,plan,status,cursor,frame) VALUES(?,?,?,'waiting',?,?)",
                (run, str(self.workflow.root), record, _DRAFT, frame),
            )
            await db.execute("INSERT INTO pools VALUES (?,0,0)", (run,))
            await db.execute("INSERT INTO workflow_schema_meta VALUES (?,1)", (run,))
            await db.execute(
                """INSERT INTO approval_tickets(approval_hash,run_id,plan_ref,action_hash,
                   status,expires_at,created_at,decided_at) VALUES(?,?,?,?,'approved',?,?,?)""",
                (
                    approval,
                    run,
                    req.plan_digest,
                    _action_hash(run, req.plan_digest),
                    expiry,
                    stamp,
                    stamp,
                ),
            )
            await WorkflowStore(db)._append_event(
                run,
                "approval",
                None,
                "managed_plan_approved",
                "approved",
                {"plan_digest": req.plan_digest, "action": START_ACTION, "expires_at": expiry},
            )
        return Approval(
            run_id=run,
            approval_id=approval,
            plan_digest=req.plan_digest,
            status="approved",
            expires_at=expiry,
            plan=current.plan,
        )

    async def start(self, run_id: str, req: StartRequest) -> Started:
        async with self.gate:
            self.require_ready()
            return await wait_quiescent(asyncio.create_task(self._start(run_id, req)))

    async def _start(self, run_id: str, req: StartRequest) -> Started:
        async with self._reader() as store:
            row = None if store is None else await self._row(store, run_id)
            replay = None if store is None else await self._row(store, req.request_id, by="start")
        if replay is not None:
            if (replay["id"], replay["approval_hash"], replay["plan_ref"]) != (
                run_id,
                req.approval_id,
                req.plan_digest,
            ):
                raise RunError("request_id_conflict")
            return Started(run_id=run_id, replayed=True)
        if row is None or row["approval_hash"] != req.approval_id:
            raise RunError("unknown_approval")
        if row["status"] == "consumed":
            raise RunError("approval_consumed")
        if row["plan_ref"] != req.plan_digest or row["status"] != "approved":
            raise RunError("stale_approval")
        if row["expires_at"] <= _now():
            await self._invalidate(run_id, req, "expired")
            raise RunError("stale_approval")
        if self.workflow.active or self.legacy_busy():
            raise RunError("run_busy")

        config = self.workflow.config
        try:
            approved = _approved_plan(row)
            current = await asyncio.to_thread(
                preview,
                self.workflow.root,
                config,
                home=self.workflow.home,
                artifacts=self.workflow.artifacts,
            )
            if current.plan_digest != req.plan_digest or current.plan.blockers:
                raise RunError("stale_plan")
        except RunError:
            await self._invalidate(run_id, req, "plan_changed")
            raise RunError("stale_plan") from None

        async def admit(db: aiosqlite.Connection) -> None:
            await self._admit(db, run_id, req)

        destination = self.workflow.home.resolve() / "runs" / run_id / "source" / MARKET
        await self.workflow.launch(
            run_id,
            admit=admit,
            prepare_source=partial(freeze_source, approved, destination),
            config=config,
            deps=checked_deps(approved, config, self.workflow.deps or M1aDeps()),
        )
        return Started(run_id=run_id, replayed=False)

    async def _invalidate(self, run: str, req: StartRequest, reason: str) -> None:
        async with database(self.workflow.home) as db, transaction(db):
            result = await db.execute(
                """UPDATE approval_tickets SET status='stale', decided_at=?
                   WHERE approval_hash=? AND run_id=? AND plan_ref=? AND status='approved'""",
                (_now(), req.approval_id, run, req.plan_digest),
            )
            if result.rowcount:
                await WorkflowStore(db)._append_event(
                    run, "approval", None, "managed_plan_stale", "stale", {"reason": reason}
                )

    async def _admit(self, db: aiosqlite.Connection, run: str, req: StartRequest) -> None:
        # Use the approval ledger in the same transaction as the run and audit event.
        # Its standalone consume helper owns a separate transaction.
        async with transaction(db):
            store = WorkflowStore(db)
            again = await self._row(store, req.request_id, by="start")
            if again is not None:
                raise RunError("request_id_conflict")
            await store._check_owner(run)
            stamp = _now()
            ticket = await db.execute(
                """UPDATE approval_tickets SET status='consumed', decided_at=?
                   WHERE approval_hash=? AND run_id=? AND plan_ref=? AND action_hash=?
                     AND status='approved' AND expires_at>?""",
                (
                    stamp,
                    req.approval_id,
                    run,
                    req.plan_digest,
                    _action_hash(run, req.plan_digest),
                    stamp,
                ),
            )
            if ticket.rowcount != 1:
                raise RunError("stale_approval")
            admitted = await db.execute(
                """UPDATE runs SET status='running', cursor=?,
                      plan=json_set(plan,'$.browser_start_request',?)
                   WHERE id=? AND root=? AND status='waiting' AND cursor=?""",
                (ADMITTED_CURSOR, req.request_id, run, str(self.workflow.root), _DRAFT),
            )
            if admitted.rowcount != 1:
                raise RunError("stale_approval")
            await store._append_event(
                run,
                "approval",
                None,
                "managed_workflow_admitted",
                "consumed",
                {"plan_digest": req.plan_digest, "action": START_ACTION},
            )
