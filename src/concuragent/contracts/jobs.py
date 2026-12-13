"""P3 领域无关的后台任务交接；此处没有启动进程的能力。"""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class Lease:
    job_id: str
    owner: str
    epoch: int
    recovery: bool


class JobPort(Protocol):
    async def submit(self, run_id: str, call_id: str, plan_hash: str, snapshot: str) -> str: ...
    async def claim(self, job_id: str, owner: str, now: int, ttl: int) -> Lease: ...
    async def complete(self, lease: Lease, now: int, result_ref: str) -> None: ...
    async def cancel(self, job_id: str) -> None: ...
