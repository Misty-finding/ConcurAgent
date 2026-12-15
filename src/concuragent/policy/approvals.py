"""动作审批只对当前版本和轮次有效。"""

import time

import aiosqlite

from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest
from concuragent.storage.db import transaction


def task_identity(
    project: str, plan: str, tokens: int, turns: int, allow_edit: bool, allow_test: bool
) -> str:
    return digest(repr((project, plan, tokens, turns, allow_edit, allow_test)).encode())


def identity(spec: AgentSpec, key: str, turn: int, snapshot: str, action: str) -> str:
    basis = f"{key}:{turn}:{snapshot}:{action}"
    if spec.goal == "diagnose":
        basis = f"diagnose/v1:{digest(spec.model_dump_json().encode())}:{basis}"
    return digest(basis.encode())


async def require(db: aiosqlite.Connection, key: str, turn: int, identity: str) -> bool:
    async with transaction(db):
        await db.execute(
            """INSERT OR IGNORE INTO approvals(run_id,turn,action_hash,expires)
        VALUES(?,?,?,?)""",
            (key, turn, identity, time.time() + 600),
        )
        async with db.execute(
            "SELECT * FROM approvals WHERE run_id=? AND turn=?", (key, turn)
        ) as cur:
            row = await cur.fetchone()
        if not row or row["action_hash"] != identity or row["expires"] < time.time():
            raise RunError("approval_stale")
        if row["decision"] == "deny":
            raise RunError("approval_denied")
        return bool(row["decision"] == "allow")


async def decide(db: aiosqlite.Connection, key: str, identity: str, decision: str) -> None:
    if decision not in {"allow", "deny"}:
        raise RunError("invalid_decision")
    async with transaction(db):
        cur = await db.execute(
            """UPDATE approvals SET decision=? WHERE run_id=? AND action_hash=?
        AND expires>? AND decision='pending' AND run_id IN
        (SELECT id FROM runs WHERE status='waiting')""",
            (decision, key, identity, time.time()),
        )
        if cur.rowcount != 1:
            raise RunError("approval_stale")
