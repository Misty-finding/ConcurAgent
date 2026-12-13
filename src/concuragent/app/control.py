"""CLI 和本地守护进程共享的授权、任务控制与查询。"""

import asyncio
import json
from pathlib import Path
from typing import Any

from concuragent.contracts.plan import Receipt
from concuragent.contracts.run import RunError
from concuragent.memory.facts import project_id
from concuragent.policy.approvals import decide
from concuragent.runtime.session import execute, run_folder
from concuragent.storage.artifacts import get
from concuragent.storage.db import database


async def cancel(home: Path, key: str) -> None:
    async with database(home) as db:
        result = await db.execute(
            """UPDATE agent_runs SET cancel=1 WHERE run_id=?
            AND run_id IN (SELECT id FROM runs WHERE status IN ('running','paused','waiting'))""",
            (key,),
        )
        if not result.rowcount:
            raise RunError("not_cancellable")
    try:
        await execute(home, key)
    except RunError as exc:
        if str(exc) != "run_busy":
            raise


async def approve(home: Path, key: str, identity: str, decision: str) -> None:
    async with database(home) as db:
        await decide(db, key, identity, decision)


async def sessions(home: Path, root: Path, session: str = "") -> list[dict[str, Any]]:
    async with database(home) as db:
        rows = await db.execute_fetchall(
            """SELECT r.id AS run_id,session_id,r.status,
            r.created_at,r.plan FROM runs r JOIN agent_runs a ON a.run_id=r.id
            JOIN sessions s ON s.id=a.session_id WHERE s.project=? AND (?='' OR session_id=?)
            ORDER BY r.rowid DESC LIMIT 30""",
            (project_id(root), session, session),
        )
        return [
            {k: r[k] for k in ("run_id", "session_id", "status", "created_at")}
            | {"prompt": json.loads(r["plan"])["prompt"][:100]}
            for r in rows
        ]


async def patch(home: Path, key: str) -> str:
    """输出按轮次记录的副本改动，不自动应用到用户目录。"""
    folder = run_folder(home, key)
    async with database(home) as db:
        rows = await db.execute_fetchall(
            "SELECT receipt FROM calls WHERE run_id=? ORDER BY turn", (key,)
        )
    changes = []
    for row in rows:
        item = Receipt.model_validate_json(row["receipt"])
        if item.tool == "edit":
            changes.append(await asyncio.to_thread(get, folder / "objects", item.ref))
    if not changes:
        raise RunError("no_patch")
    return "".join(changes)
