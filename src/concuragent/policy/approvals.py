"""动作审批只对当前版本和轮次有效。"""

import time

import aiosqlite

from concuragent.contracts.run import RunError
from concuragent.storage.db import transaction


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
