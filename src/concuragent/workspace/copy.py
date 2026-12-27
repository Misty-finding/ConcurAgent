"""有限、可重复校验的源码副本。"""

import hashlib
import os
from pathlib import Path

from concuragent.contracts.run import RunError
from concuragent.contracts.tools import READ
from concuragent.policy.paths import resolve_source, source_type

SKIP = {"node_modules", "target", "dist", "build", "__pycache__", "venv"}


def _io_path(path: Path) -> Path:
    """Windows 长路径只用于文件访问，清单和策略仍使用相对路径。"""
    if os.name != "nt":
        return path
    name = os.path.abspath(path)
    if name.startswith(("\\\\?\\", "\\\\.\\")):
        return Path(name)
    if name.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + name[2:])
    return Path("\\\\?\\" + name)


def materialize(
    root: Path,
    destination: Path | None = None,
    *,
    replacement: tuple[Path, bytes] | None = None,
    maven: bool = False,
) -> str:
    """生成清单指纹；可复制或预演一次修改，绝不写回来源。"""
    root = _io_path(root).resolve(strict=True)
    if not root.is_dir():
        raise RunError("invalid_root")
    if destination:
        destination = _io_path(destination)
        if destination.resolve().is_relative_to(root):
            raise RunError("recursive_workspace")
        destination.mkdir(parents=True, exist_ok=False)
    if replacement:
        replacement = (_io_path(replacement[0]), replacement[1])
    files = size = visited = 0
    fingerprint = hashlib.sha256()
    for directory, folders, names in os.walk(root, onerror=_raise):
        here = Path(directory)
        visited += len(folders) + len(names)
        if visited > 10000:
            raise RunError("workspace_too_large")
        folders[:] = sorted(
            name for name in folders if not name.startswith(".") and name not in SKIP
        )
        if maven:
            folders[:] = [
                n for n in folders if _include((here / n).relative_to(root), directory=True)
            ]
        for name in [*folders, *sorted(names)]:
            if name.startswith("."):
                continue
            path = here / name
            if path.is_symlink() or path.is_junction():
                raise RunError("linked_workspace")
            rel = path.relative_to(root)
            if name in folders or not source_type(rel) or (maven and not _include(rel)):
                continue
            source = resolve_source(root, rel.as_posix())
            if replacement and replacement[0] == source:
                data = replacement[1]
            else:
                with source.open("rb") as stream:
                    data = stream.read(READ.max_bytes + 1)
            size += len(data)
            files += 1
            if files > 512 or size > 8 * 1024 * 1024 or len(data) > READ.max_bytes:
                raise RunError("workspace_too_large")
            fingerprint.update(rel.as_posix().encode() + b"\0" + hashlib.sha256(data).digest())
            if destination:
                target = destination / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
    if not files:
        raise RunError("empty_workspace")
    return fingerprint.hexdigest()


def _raise(error: OSError) -> None:
    raise error


def _include(path: Path, *, directory: bool = False) -> bool:
    parts = path.parts
    if parts[0] == "docs":
        target = Path("docs/dev-ops/sql-bak/2-27-group_buy_market.sql")
        return path in target.parents if directory else path == target
    if not directory and path.name == "pom.xml":
        return len(parts) <= 2
    if not parts[0].startswith("group-buy-market-"):
        return False
    if len(parts) <= 3:
        return directory and parts[1:] == ("src", "main")[: len(parts) - 1]
    if parts[3] == "java":
        return directory or path.suffix == ".java"
    return parts[3] == "resources" and (directory or path.suffix == ".xml")
