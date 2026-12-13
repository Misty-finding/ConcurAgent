"""将只读请求限定在显式工作目录。"""

from pathlib import Path, PureWindowsPath

from concuragent.contracts.tools import READ, ReadError


def resolve_source(root: Path, name: str) -> Path:
    """拒绝绝对路径、目录穿越、链接、NTFS 数据流和隐藏目录。"""
    relative = Path(name.replace("\\", "/"))
    win_path = PureWindowsPath(name)
    if (
        not relative.parts
        or win_path.anchor
        or win_path.is_reserved()
        or ":" in name
        or any(ord(c) < 32 for c in name)
        or any(part.startswith(".") or part.endswith((" ", ".")) for part in relative.parts)
    ):
        raise ReadError("path_denied")
    if relative.suffix.lower() not in READ.suffixes:
        raise ReadError("unsupported_type")

    base = root.resolve(strict=True)
    candidate = base
    for part in relative.parts:
        candidate /= part
        if candidate.is_symlink() or candidate.is_junction():
            raise ReadError("path_denied")

    source = candidate.resolve(strict=True)
    if not source.is_relative_to(base) or not source.is_file():
        raise ReadError("path_denied")
    return source
