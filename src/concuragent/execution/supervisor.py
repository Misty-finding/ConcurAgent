"""前台监督后台实验，等待期间不触发模型。"""

import asyncio
import os
import sys
import time
from pathlib import Path

from concuragent.contracts.run import RunError
from concuragent.storage.journal import Journal

PASS_ENV = {
    "PATH",
    "SYSTEMROOT",
    # Windows Docker CLI 通过此路径发现 Compose v2 插件。
    "PROGRAMFILES",
    "WINDIR",
    "APPDATA",
    "LOCALAPPDATA",
    "TEMP",
    "TMP",
    "HOME",
    "USERPROFILE",
    "JAVA_HOME",
    "CONCURAGENT_JAVA_HOME",
    "DOCKER_CONFIG",
    "LANG",
}


async def supervise(home: Path, log: Journal, job_id: str) -> None:
    """恢复时优先等待仍存活的原 worker；意外退出时把重试选择权交给用户。"""
    while True:
        async with log.db.execute(
            "SELECT state,lease_until FROM jobs WHERE run_id=? AND id=?", (log.id, job_id)
        ) as cursor:
            row = await cursor.fetchone()
        if not row:
            raise RunError("unknown_job")
        if row["state"] in {"done", "cancelled"}:
            return
        if row["state"] == "queued" or row["lease_until"] <= int(time.time()):
            break
        await asyncio.sleep(0.25)
    env = {k: v for k, v in os.environ.items() if k in PASS_ENV}
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-m",
        "concuragent.execution.worker",
        str(home),
        job_id,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    if await proc.wait():
        raise RunError("worker_interrupted")
