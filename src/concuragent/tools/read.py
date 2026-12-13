"""有界的本地文本读取。"""

import asyncio
from hashlib import sha256
from pathlib import Path

from concuragent.contracts.tools import READ, ReadError, ReadRequest, ToolResult
from concuragent.policy.paths import resolve_source


def _read(root: Path, request: ReadRequest) -> ToolResult:
    try:
        source = resolve_source(root, request.path)
        with source.open("rb") as stream:
            data = stream.read(READ.max_bytes + 1)
    except (OSError, RuntimeError) as exc:
        raise ReadError("unreadable_file") from exc

    if len(data) > READ.max_bytes:
        raise ReadError("file_too_large")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ReadError("invalid_text") from exc
    if any(ord(c) < 32 and c not in "\n\r\t" for c in text):
        raise ReadError("invalid_text")

    lines = text.splitlines()
    start = request.start
    end = request.end if request.end is not None else min(len(lines), start + READ.max_lines - 1)
    if not (1 <= start <= end <= len(lines)) or end - start + 1 > READ.max_lines:
        raise ReadError("invalid_range")
    return ToolResult(
        path=source.relative_to(root.resolve()).as_posix(),
        start=start,
        end=end,
        total_lines=len(lines),
        text="\n".join(lines[start - 1 : end]),
        sha256=sha256(data).hexdigest(),
    )


async def read_source(root: Path, request: ReadRequest) -> ToolResult:
    """在线程中读取一份文件快照，按原始字节计算 SHA-256。"""
    return await asyncio.to_thread(_read, root, request)
