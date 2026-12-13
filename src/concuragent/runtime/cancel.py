"""模型请求在途时监听跨进程取消信号；不自动重发。"""

import asyncio
from collections.abc import Coroutine
from typing import Any

from concuragent.contracts.agent import Reply
from concuragent.contracts.run import RunError
from concuragent.storage.journal import Journal


async def check_cancel(log: Journal) -> None:
    async with log.db.execute("SELECT cancel FROM agent_runs WHERE run_id=?", (log.id,)) as cur:
        row = await cur.fetchone()
    if row and row[0]:
        raise RunError("cancelled")


async def interruptible(log: Journal, request: Coroutine[Any, Any, Reply]) -> Reply:
    """仅取消网络等待，已返回的 usage 优先入账。"""
    task = asyncio.create_task(request)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=0.25)
            if done:
                return task.result()
            await check_cancel(log)
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
