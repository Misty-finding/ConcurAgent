"""仅评测层注入中断，不在产品加入隐藏的失败开关。"""

from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import patch

from concuragent.storage.journal import Change, Journal


class Interrupted(Exception):
    """模拟外部动作完成、游标提交之前失去进程。"""


@contextmanager
def before_commit(target: str) -> Iterator[None]:
    original = Journal.save

    async def inject(
        self: Journal,
        revision: int,
        node: str,
        following: str,
        status: str,
        frame: str,
        change: Change,
        detail: str,
        elapsed: int,
        role: str,
        turn: int,
        snapshot: str,
    ) -> None:
        if node == target:
            raise Interrupted
        await original(
            self,
            revision,
            node,
            following,
            status,
            frame,
            change,
            detail,
            elapsed,
            role,
            turn,
            snapshot,
        )

    with patch.object(Journal, "save", inject):
        yield
