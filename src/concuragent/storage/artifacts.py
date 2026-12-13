"""内容寻址、完整性校验和同盘原子发布。"""

import hashlib
import os
import re
import tempfile
from pathlib import Path

from concuragent.contracts.run import RunError


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def publish(path: Path, data: bytes) -> None:
    """仅向受信目录原子发布文件，异常时回收临时文件。"""
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temporary = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def put(folder: Path, content: str) -> str:
    """存储工具的完整文本，而非屏幕截断版本。"""
    raw = content.encode()
    key = digest(raw)
    publish(folder / key, raw)
    return key


def get(folder: Path, key: str) -> str:
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise RunError("bad_reference")
    path = folder / key
    if path.is_symlink() or not path.is_file():
        raise RunError("missing_artifact")
    raw = path.read_bytes()
    if digest(raw) != key:
        raise RunError("corrupt_artifact")
    return raw.decode()
