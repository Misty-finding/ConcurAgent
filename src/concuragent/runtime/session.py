"""本地持久化 Run 的创建与继续执行。"""

import asyncio
import json
import re
import time
from pathlib import Path
from uuid import uuid4

from concuragent.app.bindings import business
from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import Plan
from concuragent.contracts.run import RunError
from concuragent.contracts.tools import ReadError
from concuragent.execution.supervisor import supervise
from concuragent.model.responses import Responses
from concuragent.model.stream import Delta
from concuragent.policy.approvals import task_identity
from concuragent.runtime.agent import Agent
from concuragent.runtime.tick import tick
from concuragent.storage.db import database
from concuragent.storage.journal import Change, Journal
from concuragent.storage.lock import writer
from concuragent.workspace.copy import materialize

NODES = {f"R{i:02}" for i in range(1, 13)} | {f"T{i:02}" for i in range(1, 7)}
TERMINAL = {"completed", "failed", "partial", "cancelled"}


def run_folder(home: Path, run_id: str) -> Path:
    if not re.fullmatch("[0-9a-f]{32}", run_id):
        raise RunError("invalid_run_id")
    return home / "runs" / run_id


async def create_run(
    home: Path,
    root: Path,
    plan: Plan,
    *,
    tokens: int = 100000,
    turns: int = 32,
    allow_edit: bool = False,
    allow_test: bool = False,
) -> str:
    """冻结工作副本；先生成 ID，失败或中断后可用 runs 命令找回。"""
    if tokens < 0 or turns < 0:
        raise RunError("invalid_budget")
    run_id = uuid4().hex
    folder = run_folder(home, run_id)
    revision = await asyncio.to_thread(materialize, root, folder / "work")
    frame = Frame(snapshot=revision, origin=revision, allow_edit=allow_edit, allow_test=allow_test)
    async with database(home) as db:
        await Journal(db, run_id).create(
            root, plan.model_dump_json(), frame.model_dump_json(), tokens, turns
        )
    return run_id


async def _advance(
    log: Journal, folder: Path, stop_after: str | None, provider: Responses, emit: Delta
) -> None:
    row = await log.load()
    if row["status"] in TERMINAL:
        return
    async with log.db.execute(
        """SELECT a.*,s.project,p.token_limit,p.turn_limit FROM agent_runs a JOIN sessions s
              ON s.id=a.session_id JOIN pools p ON p.run_id=a.run_id WHERE a.run_id=?""",
        (log.id,),
    ) as cur:
        meta = await cur.fetchone()
    agent = (
        Agent(
            log,
            AgentSpec.model_validate_json(row["plan"]),
            folder,
            provider,
            emit,
            meta["project"],
            meta["deadline"],
        )
        if meta
        else None
    )
    plan = None if agent else Plan.model_validate_json(row["plan"])
    frame = Frame.model_validate_json(row["frame"])
    if meta and agent:
        # 诊断任务从不接受旧权限位。恢复时也不能把任务改派到 repair。
        diagnose = agent.spec.goal == "diagnose"
        expected = task_identity(
            meta["project"],
            row["plan"],
            meta["token_limit"],
            meta["turn_limit"],
            frame.allow_edit and not diagnose,
            frame.allow_test and not diagnose,
        )
        if expected != meta["goal_hash"]:
            raise RunError("task_changed")
    revision = int(row["revision"])
    node = str(row["cursor"])
    while node != "END":
        started = time.monotonic()
        turn = frame.turn
        role = frame.role if agent else "scripted"
        detail = f"turn={frame.turn}"
        status = "running"
        try:
            if agent:
                target, change = await agent.step(node, frame)
            else:
                assert plan is not None
                target, change = await tick(node, frame, plan, folder)
            if frame.waiting:
                status = "waiting"
            if node == "R11":
                status = frame.outcome
            elif node == stop_after and not frame.waiting:
                frame.resume_at = target
                target = "R12"
                status = "paused"
            await log.save(
                revision,
                node,
                target,
                status,
                frame.model_dump_json(),
                change,
                detail,
                int((time.monotonic() - started) * 1000),
                role,
                turn,
                frame.snapshot,
            )
        except (RunError, ReadError, OSError, UnicodeError) as exc:
            if isinstance(exc, RunError) and str(exc) == "stale_checkpoint":
                raise
            frame.error = str(exc) if isinstance(exc, (ReadError, RunError)) else "file_error"
            if frame.error in {"stale_workspace", "review_revise", "test_suite_changed"}:
                frame.verification = "stale" if frame.error == "stale_workspace" else "rejected"
            frame.outcome = (
                "partial"
                if frame.error
                in {
                    "turn_limit",
                    "token_limit",
                    "unverified_patch",
                    "unknown_test_effect",
                    "unknown_edit_effect",
                    "test_timeout",
                    "usage_unknown",
                    "usage_overrun",
                    "no_progress",
                    "context_limit",
                    "missing_failure_or_patch",
                    "review_revise",
                    "deadline",
                    "stream_interrupted",
                    "not_reproduced",
                    "invalid_experiment",
                    "counter_regression_failed",
                    "business_regression_failed",
                    "duplicate_experiment",
                }
                else "failed"
            )
            status = "running"
            if agent and frame.error == "cancelled":
                frame.outcome = "cancelled"
            if agent and node == "R06":
                await log.db.execute(
                    "UPDATE model_calls SET state='released' WHERE run_id=? AND state='reserved'",
                    (log.id,),
                )
            frame.waiting = ""
            frame.resume_at = None
            target = "R11"
            await log.save(
                revision,
                node,
                target,
                "running",
                frame.model_dump_json(),
                Change(),
                frame.error,
                int((time.monotonic() - started) * 1000),
                role,
                turn,
                frame.snapshot,
            )
        if status in {"paused", "waiting"}:
            return
        revision += 1
        node = target


async def execute(
    home: Path,
    run_id: str,
    stop_after: str | None = None,
    *,
    provider: Responses | None = None,
    emit: Delta = lambda _text: None,
) -> None:
    """恢复上次保存的后继节点；已结束的任务只读返回。"""
    folder = run_folder(home, run_id)
    if stop_after is not None and stop_after not in NODES - {"R11", "R12"}:
        raise RunError("invalid_pause_node")
    async with database(home) as db:
        log = Journal(db, run_id)
        current = await log.load()
        config = json.loads(current["plan"])
        if config.get("business"):
            folder = business.native(folder)
        if config.get("counter") and config.get("endpoint") == "https://offline.invalid":
            from concuragent.domains.concurrency.demo import provider as demo

            provider = demo()
        if config.get("business") and config.get("endpoint") == "https://offline.invalid":
            from concuragent.domains.concurrency.business.demo import provider as business_demo

            provider = business_demo(config["business"])
        if config.get("intake_manual") is not None:
            from concuragent.app.intake import manual_provider

            manual = AgentSpec.model_validate_json(current["plan"]).intake_manual
            assert manual is not None
            provider = manual_provider(manual)
        with writer(folder):
            if config.get("intake_previous"):
                from concuragent.reports.intake_batch import verify_run_dependency
                from concuragent.storage.intake import one

                row = await log.load()
                saved = Frame.model_validate_json(row["frame"])
                job = await one(
                    db, "SELECT state FROM jobs WHERE id=? AND run_id=?", (saved.job_id, run_id)
                )
                cancelled = await one(db, "SELECT cancel FROM agent_runs WHERE run_id=?", (run_id,))
                # Final or cancelled runs may still collect work that already finished.
                if (
                    row["status"] not in TERMINAL
                    and (not job or job["state"] not in ("done", "cancelled"))
                    and not (cancelled and cancelled["cancel"] and not job)
                ):
                    await verify_run_dependency(home, run_id)
            while True:
                row = await log.load()
                if row["status"] == "waiting":
                    saved = Frame.model_validate_json(row["frame"])
                    if saved.waiting == "job":
                        await supervise(home, log, saved.job_id)
                await _advance(log, folder, stop_after, provider or Responses(), emit)
                row = await log.load()
                if (
                    row["status"] != "waiting"
                    or Frame.model_validate_json(row["frame"]).waiting != "job"
                ):
                    return
