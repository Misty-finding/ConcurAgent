"""会话回看和有来源的项目事实；历史不能升级成本轮验证。"""

import json
import time
from pathlib import Path

import aiosqlite

from concuragent.context.compact import redact
from concuragent.contracts.frame import Frame
from concuragent.contracts.run import RunError
from concuragent.contracts.tools import ReadError
from concuragent.policy.paths import resolve_source
from concuragent.storage.artifacts import digest
from concuragent.storage.db import transaction


def project_id(root: Path) -> str:
    return digest(str(root.resolve()).encode())


async def remember(db: aiosqlite.Connection, root: Path, path: str, text: str) -> None:
    """仅由用户显式登记，保存内容摘要和适用项目。"""
    source = resolve_source(root, path)
    if not text.strip() or len(text) > 1000 or source.stat().st_size > 262144:
        raise RunError("invalid_fact")
    async with transaction(db):
        await db.execute(
            "INSERT OR REPLACE INTO fact_versions VALUES(?,?,?,?,?)",
            (project_id(root), path, digest(source.read_bytes()), redact(text), time.time()),
        )
        await db.execute(
            "INSERT OR REPLACE INTO facts VALUES(?,?,?,?,?)",
            (project_id(root), path, digest(source.read_bytes()), redact(text), time.time()),
        )


async def recall(db: aiosqlite.Connection, project: str, work: Path) -> list[str]:
    rows = await db.execute_fetchall(
        """SELECT f.* FROM facts f WHERE project=? AND NOT EXISTS (
            SELECT 1 FROM fact_versions v WHERE v.project=f.project AND v.path=f.path
            AND v.digest=f.digest AND v.body<>f.body AND v.created>?
        ) ORDER BY created DESC LIMIT 10""",
        (project, time.time() - 30 * 86400),
    )
    notes = []
    for r in rows:
        try:
            raw = resolve_source(work, r["path"]).read_bytes()
        except (ReadError, OSError):
            continue
        if digest(raw) == r["digest"] and time.time() - r["created"] < 30 * 86400:
            notes.append(f'{r["path"]}: {r["body"]}')
    return notes


async def previous(db: aiosqlite.Connection, session: str, project: str) -> list[str]:
    rows = await db.execute_fetchall("SELECT project FROM sessions WHERE id=?", (session,))
    if any(r["project"] != project for r in rows):
        raise RunError("session_scope")
    rows = await db.execute_fetchall(
        """SELECT plan,frame FROM runs JOIN agent_runs a ON a.run_id=runs.id
        WHERE session_id=? AND status='completed' ORDER BY runs.rowid DESC LIMIT 3""",
        (session,),
    )
    return list(
        reversed(
            [
                redact(
                    json.loads(r["plan"])["prompt"][:500]
                    + " → "
                    + Frame.model_validate_json(r["frame"]).answer[:1000]
                )
                for r in rows
            ]
        )
    )
