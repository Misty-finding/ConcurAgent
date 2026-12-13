"""本机单写保护；进程结束由操作系统释放锁。"""

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from concuragent.contracts.run import RunError

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


@contextmanager
def writer(folder: Path) -> Iterator[None]:
    """同一 Run 不能并行进入 T04；数据库乐观锁仅保护提交。"""
    with (folder / "writer.lock").open("a+b") as f:
        try:
            if sys.platform == "win32":
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RunError("run_busy") from exc
        yield
