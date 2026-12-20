"""真实与模拟 HTTP 两种任务共用的请求账本；与 P1 字节模拟池分离。"""

from dataclasses import dataclass

import aiosqlite

from concuragent.contracts.agent import Reply
from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest
from concuragent.storage.db import transaction


@dataclass(frozen=True)
class Charge:
    turn: int
    role: str
    request: bytes
    output: int

    @property
    def bound(self) -> int:
        # 请求体字节数 + 协议余量，属于保守预估，不声称是计费分词器。
        return len(self.request) + 512 + self.output


async def account(db: aiosqlite.Connection, run: str) -> dict[str, int]:
    async with db.execute(
        """
        SELECT token_limit, turn_limit, count(turn) AS turns,
            coalesce(sum(actual),0) AS used,
            coalesce(sum(CASE WHEN state='reserved' THEN reserved END),0) AS held,
            coalesce(sum(CASE WHEN state IN ('unknown','sent') THEN reserved END),0) AS unknown,
            count(CASE WHEN state NOT IN ('reserved','released') THEN 1 END) AS dispatched
        FROM pools LEFT JOIN model_calls USING(run_id) WHERE run_id=? GROUP BY run_id
    """,
        (run,),
    ) as cursor:
        row = await cursor.fetchone()
    if not row:
        raise RunError("unknown_run")
    result: dict[str, int] = dict(row)
    result["remaining"] = (
        result["token_limit"] - result["used"] - result["held"] - result["unknown"]
    )
    return result


async def balance_after(db: aiosqlite.Connection, run: str) -> tuple[int, int, bool]:
    """After a terminal run, retain every still held or unaccounted request."""
    pool = await account(db, run)
    return (
        max(0, pool["remaining"]),
        max(0, pool["turn_limit"] - pool["turns"]),
        bool(pool["held"] or pool["unknown"]),
    )


async def reserve_call(db: aiosqlite.Connection, run: str, charge: Charge) -> None:
    """在 R05 推进事务内原子准入。"""
    pool = await account(db, run)
    if pool["turns"] >= pool["turn_limit"]:
        raise RunError("turn_limit")
    if pool["remaining"] < charge.bound:
        raise RunError("token_limit")
    await db.execute(
        """INSERT INTO model_calls
        (run_id,turn,request_id,role,request_hash,reserved,state)
        VALUES(?,?,?,?,?,?,'reserved')""",
        (
            run,
            charge.turn,
            f"{run}-{charge.turn}",
            charge.role,
            digest(charge.request),
            charge.bound,
        ),
    )


@dataclass(frozen=True)
class Request:
    db: aiosqlite.Connection
    run: str
    turn: int

    async def claim(self, payload: bytes) -> Reply | None:
        """只有从 reserved 原子切换到 sent 的调用方可以发送。"""
        async with transaction(self.db):
            async with self.db.execute(
                "SELECT * FROM model_calls WHERE run_id=? AND turn=?", (self.run, self.turn)
            ) as cur:
                row = await cur.fetchone()
            if not row or digest(payload) != row["request_hash"]:
                raise RunError("request_changed")
            if row["reply"]:
                return Reply.model_validate_json(row["reply"])
            if row["state"] != "reserved":
                raise RunError("usage_unknown")
            if await self.db.execute_fetchall(
                "SELECT 1 FROM agent_runs WHERE run_id=? AND cancel=1", (self.run,)
            ):
                raise RunError("cancelled")
            await self.db.execute(
                "UPDATE model_calls SET state='sent' WHERE run_id=? AND turn=?",
                (self.run, self.turn),
            )
        return None

    async def finish(self, reply: Reply | None, ms: int) -> None:
        """完整响应先落账。即使程序随后在 R07 前退出，也不会重复付费。"""
        usage = reply.usage if reply else None
        async with transaction(self.db):
            cur = await self.db.execute(
                """UPDATE model_calls SET
                state=?,actual=?,reply=?,elapsed_ms=? WHERE run_id=? AND turn=? AND state='sent'""",
                (
                    "settled" if usage is not None else "unknown",
                    usage,
                    reply.model_dump_json() if reply else None,
                    ms,
                    self.run,
                    self.turn,
                ),
            )
            if cur.rowcount != 1:
                raise RunError("duplicate_settlement")


async def reconcile(db: aiosqlite.Connection, request_id: str, actual: int) -> None:
    """按供应商请求凭证对账；只允许更正一次未知用量。"""
    if actual < 0:
        raise RunError("invalid_usage")
    async with transaction(db):
        cur = await db.execute(
            """UPDATE model_calls SET state='settled',actual=?
            WHERE request_id=? AND state IN ('unknown','sent') AND run_id IN
            (SELECT id FROM runs WHERE status IN ('failed','partial','cancelled','completed'))""",
            (actual, request_id),
        )
        if cur.rowcount != 1:
            raise RunError("not_reconcilable")
