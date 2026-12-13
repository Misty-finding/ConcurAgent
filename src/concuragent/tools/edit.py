"""精确替换，按内容指纹对账。"""

from difflib import unified_diff
from pathlib import Path

from concuragent.contracts.plan import Edit
from concuragent.contracts.run import RunError
from concuragent.policy.paths import resolve_source
from concuragent.storage.artifacts import publish
from concuragent.workspace.copy import materialize


def prepare(work: Path, action: Edit) -> tuple[Path, bytes, str]:
    """仅允许事先读过的源码做唯一锚点替换，保留原有 BOM 和换行。"""
    path = resolve_source(work, action.path)
    if path.name.lower().startswith("test") or any(
        name.lower() == "tests" for name in path.relative_to(work).parts
    ):
        raise RunError("protected_test")
    raw = path.read_bytes()
    before = raw.decode("utf-8-sig")
    newline = "\r\n" if "\r\n" in before else "\n"
    old, new = (s.replace("\r\n", "\n").replace("\n", newline) for s in (action.old, action.new))
    if before.count(old) != 1 or old == new:
        raise RunError("ambiguous_edit")
    after = before.replace(old, new, 1)
    patch = "".join(
        unified_diff(
            before.splitlines(True),
            after.splitlines(True),
            fromfile="a/" + action.path,
            tofile="b/" + action.path,
        )
    )
    return path, after.encode("utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"), patch


def apply(work: Path, action: Edit, expected: str) -> None:
    path, data, _ = prepare(work, action)
    if materialize(work, replacement=(path, data)) != expected:
        raise RunError("unexpected_revision")
    publish(path, data)
