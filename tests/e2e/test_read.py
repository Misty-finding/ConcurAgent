"""以真实小文件验证从模型动作到可核实答复的路径。"""

from pathlib import Path

import pytest

from concuragent.contracts.tools import ReadRequest
from concuragent.model.gateway import ModelGateway
from concuragent.model.scripted import ScriptedProvider
from concuragent.runtime.engine import run_read


async def test_answer_requires_real_source(tmp_path: Path) -> None:
    (tmp_path / "calc.py").write_text("if n < 0:\n    return -1\n", encoding="utf-8")
    result = await run_read(tmp_path, ReadRequest(path="calc.py", start=2))

    assert result.status == "completed"
    assert result.evidence is not None
    assert result.evidence.text == "    return -1"
    assert result.trace.count("R06") == 2
    assert result.trace.index("T04") < result.trace.index("R10")
    assert result.trace[-1] == "R11"


async def test_denied_read_stops_before_tool_execution(tmp_path: Path) -> None:
    result = await run_read(tmp_path, ReadRequest(path="../other.py"))

    assert result.error == "path_denied"
    assert "T04" not in result.trace
    assert result.evidence is None


@pytest.mark.parametrize(
    ("script", "error"),
    [
        ((), "script_exhausted"),
        (("quote",), "missing_evidence"),
        (("edit",), "unsupported_action"),
        (("read",), "script_exhausted"),
        (("read", "read"), "repeated_read"),
    ],
)
async def test_never_invent_success(tmp_path: Path, script: tuple[str, ...], error: str) -> None:
    (tmp_path / "a.py").write_text("x = 1", encoding="utf-8")
    result = await run_read(
        tmp_path, ReadRequest(path="a.py"), ModelGateway(ScriptedProvider(script))
    )
    assert result.status == "failed"
    assert result.error == error
    assert result.trace.count("T04") <= 1
