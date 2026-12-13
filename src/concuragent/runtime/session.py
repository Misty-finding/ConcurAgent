"""本地持久化 Run 的创建与继续执行。"""

import asyncio
import re
from pathlib import Path
from uuid import uuid4

from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import Plan
from concuragent.contracts.run import RunError
from concuragent.contracts.tools import ReadError
from concuragent.runtime.tick import tick
from concuragent.storage.db import database
from concuragent.storage.journal import Change, Journal
from concuragent.storage.lock import writer
from concuragent.workspace.copy import materialize

NODES = {f"R{i:02}" for i in range(1, 13)} | {f"T{i:02}" for i in range(1, 7)}
TERMINAL = {"completed", "failed", "partial"}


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


async def _advance(log: Journal, folder: Path, stop_after: str | None) -> None:
    row = await log.load()
    if row["status"] in TERMINAL:
        return
    plan = Plan.model_validate_json(row["plan"])
    frame = Frame.model_validate_json(row["frame"])
    revision = int(row["revision"])
    node = str(row["cursor"])
    while node != "END":
        detail = f"turn={frame.turn}"
        status = "running"
        try:
            target, change = await tick(node, frame, plan, folder)
            if node == "R11":
                status = frame.outcome
            elif node == stop_after:
                frame.resume_at = target
                target = "R12"
                status = "paused"
            await log.save(revision, node, target, status, frame.model_dump_json(), change, detail)
        except (RunError, ReadError, OSError, UnicodeError) as exc:
            if isinstance(exc, RunError) and str(exc) == "stale_checkpoint":
                raise
            frame.error = str(exc) if isinstance(exc, (ReadError, RunError)) else "file_error"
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
                }
                else "failed"
            )
            status = "running"
            frame.resume_at = None
            target = "R11"
            await log.save(
                revision, node, target, "running", frame.model_dump_json(), Change(), frame.error
            )
        if status == "paused":
            return
        revision += 1
        node = target


async def execute(home: Path, run_id: str, stop_after: str | None = None) -> None:
    """恢复上次保存的后继节点；已结束的任务只读返回。"""
    folder = run_folder(home, run_id)
    if stop_after is not None and stop_after not in NODES - {"R11", "R12"}:
        raise RunError("invalid_pause_node")
    async with database(home) as db:
        log = Journal(db, run_id)
        await log.load()
        with writer(folder):
            await _advance(log, folder, stop_after)
