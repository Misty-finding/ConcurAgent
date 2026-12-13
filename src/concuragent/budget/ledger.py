"""每个离线任务的模拟池；真实供应商用量始终为零。"""

import aiosqlite

from concuragent.contracts.run import RunError


async def usage(db: aiosqlite.Connection, run_id: str) -> dict[str, int]:
    rows = await db.execute_fetchall(
        """SELECT token_limit,turn_limit,count(turn) AS turns,
                  coalesce(sum(charged),0) AS used,
                  coalesce(sum(CASE WHEN charged IS NULL THEN reserved END),0) AS held
           FROM pools LEFT JOIN requests USING(run_id) WHERE run_id=? GROUP BY run_id""",
        (run_id,),
    )
    row = next(iter(rows), None)
    if row is None:
        raise RunError("unknown_run")
    return dict(row)


async def reserve(db: aiosqlite.Connection, run_id: str, turn: int, amount: int) -> None:
    """调用方必须在推进 R05 的同一写事务中执行。"""
    pool = await usage(db, run_id)
    if pool["turns"] >= pool["turn_limit"]:
        raise RunError("turn_limit")
    if pool["used"] + pool["held"] + amount > pool["token_limit"]:
        raise RunError("token_limit")
    await db.execute(
        "INSERT INTO requests(run_id,turn,reserved) VALUES (?,?,?)", (run_id, turn, amount)
    )
