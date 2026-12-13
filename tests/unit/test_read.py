"""验证实际文件内容、引用范围与只读边界。"""

from hashlib import sha256
from pathlib import Path

import pytest

from concuragent.contracts.tools import READ, ReadError, ReadRequest
from concuragent.tools.read import read_source


async def test_quote_tracks_exact_bytes_and_line_numbers(tmp_path: Path) -> None:
    data = "第一行\r\n第二行\r\n第三行\r\n".encode("utf-8-sig")
    (tmp_path / "note.md").write_bytes(data)

    result = await read_source(tmp_path, ReadRequest(path="note.md", start=2, end=3))

    assert result.text == "第二行\n第三行"
    assert result.sha256 == sha256(data).hexdigest()
    assert (result.start, result.end) == (2, 3)


@pytest.mark.parametrize("path", ["../outside.py", r"..\outside.py", "D:secret.py", ".git/x.py"])
async def test_reject_untrusted_paths(tmp_path: Path, path: str) -> None:
    with pytest.raises(ReadError, match="path_denied"):
        await read_source(tmp_path, ReadRequest(path=path))


async def test_size_limit_is_on_bytes(tmp_path: Path) -> None:
    (tmp_path / "large.py").write_bytes(b"x" * (READ.max_bytes + 1))
    with pytest.raises(ReadError, match="file_too_large"):
        await read_source(tmp_path, ReadRequest(path="large.py"))


async def test_no_fabricated_line_range(tmp_path: Path) -> None:
    (tmp_path / "short.py").write_text("one\ntwo\n", encoding="utf-8")
    with pytest.raises(ReadError, match="invalid_range"):
        await read_source(tmp_path, ReadRequest(path="short.py", end=3))


@pytest.mark.parametrize(
    ("name", "content", "error"),
    [
        ("config.env", b"example", "unsupported_type"),
        ("binary.txt", b"\x00", "invalid_text"),
        ("escaped.txt", b"\x1b[2J", "invalid_text"),
        ("broken.py", b"\xff", "invalid_text"),
    ],
)
async def test_only_render_safe_text(tmp_path: Path, name: str, content: bytes, error: str) -> None:
    (tmp_path / name).write_bytes(content)
    with pytest.raises(ReadError, match=error):
        await read_source(tmp_path, ReadRequest(path=name))
