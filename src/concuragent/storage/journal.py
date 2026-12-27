"""将节点推进、动作回执和事件作为同一个一致性单元提交。"""

from dataclasses import dataclass
from pathlib import Path

import aiosqlite

from concuragent.budget.ledger import reserve
from concuragent.budget.remote import Charge, reserve_call
from concuragent.contracts.run import RunError
from concuragent.storage.db import transaction
from concuragent.storage.jobs import JobStore


@dataclass(frozen=True, slots=True)
class Change:
    """每步只提交当前节点对应的附加记录。"""

    turn: int = 0
    amount: int = 0
    response: str | None = None
    receipt: str | None = None
    action_hash: str = ""
    artifact: tuple[str, int] | None = None
    charge: Charge | None = None
    wake_job: str = ""


@dataclass(frozen=True, slots=True)
class Journal:
    db: aiosqlite.Connection
    id: str

    async def create(
        self,
        root: Path,
        plan: str,
        frame: str,
        tokens: int,
        turns: int,
        *,
        workflow_version: int | None = None,
        initial_cursor: str = "R01",
    ) -> None:
        async with transaction(self.db):
            await self.db.execute(
                "INSERT INTO runs(id,root,plan,status,cursor,frame) VALUES(?,?,?,'running',?,?)",
                (self.id, str(root), plan, initial_cursor, frame),
            )
            await self.db.execute("INSERT INTO pools VALUES (?,?,?)", (self.id, tokens, turns))
            if workflow_version is not None:
                await self.db.execute(
                    "INSERT INTO workflow_schema_meta(run_id,schema_version) VALUES(?,?)",
                    (self.id, workflow_version),
                )

    async def load(self) -> aiosqlite.Row:
        async with self.db.execute("SELECT * FROM runs WHERE id=?", (self.id,)) as cursor:
            row = await cursor.fetchone()
        if row is None:
            raise RunError("unknown_run")
        return row

    async def events(self) -> list[dict[str, object]]:
        rows = await self.db.execute_fetchall(
            "SELECT seq,node,detail,created_at,elapsed_ms,turn,role,snapshot FROM events WHERE run_id=? ORDER BY seq",
            (self.id,),
        )
        return [dict(row) for row in rows]

    async def save(
        self,
        revision: int,
        node: str,
        target: str,
        status: str,
        frame: str,
        change: Change = Change(),
        detail: str = "",
        elapsed_ms: int = 0,
        role: str = "scripted",
        turn: int = 0,
        snapshot: str = "",
    ) -> None:
        """校验旧版本，防止两个恢复者同时推进同一步。"""
        async with transaction(self.db):
            cursor = await self.db.execute(
                """UPDATE runs SET frame=?,revision=revision+1,status=?,cursor=?
                   WHERE id=? AND revision=? AND cursor=? AND status NOT IN ('completed','failed','partial','cancelled')""",
                (frame, status, target, self.id, revision, node),
            )
            if cursor.rowcount != 1:
                raise RunError("stale_checkpoint")
            await self.db.execute(
                """INSERT INTO events(run_id,seq,node,detail,elapsed_ms,turn,role,snapshot)
                    VALUES(?,?,?,?,?,?,?,?)""",
                (self.id, revision + 1, node, detail, elapsed_ms, turn, role, snapshot),
            )
            await self._effects(node, change)

    async def _effects(self, node: str, item: Change) -> None:
        if item.wake_job and not await JobStore(self.db).consume(self.id, item.wake_job):
            raise RunError("missing_wakeup")
        if item.charge:
            await reserve_call(self.db, self.id, item.charge)
        if node == "R05" and item.amount:
            await reserve(self.db, self.id, item.turn, item.amount)
        if item.response is not None:
            cursor = await self.db.execute(
                "UPDATE requests SET response=? WHERE run_id=? AND turn=? AND response IS NULL",
                (item.response, self.id, item.turn),
            )
            if cursor.rowcount != 1:
                raise RunError("invalid_response")
        if node == "R07" and item.amount:
            cursor = await self.db.execute(
                """UPDATE requests SET charged=? WHERE run_id=? AND turn=?
                   AND response IS NOT NULL AND charged IS NULL""",
                (item.amount, self.id, item.turn),
            )
            if cursor.rowcount != 1:
                raise RunError("invalid_settlement")
        if item.artifact is not None:
            await self.db.execute(
                "INSERT OR IGNORE INTO artifacts VALUES(?,?,?)", (self.id, *item.artifact)
            )
        if item.receipt is not None:
            await self.db.execute(
                "INSERT INTO calls VALUES(?,?,?,?)",
                (self.id, item.turn, item.action_hash, item.receipt),
            )
