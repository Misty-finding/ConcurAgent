"""隔离解释器不继承覆盖工具配置；在临时小套件中核验同一入口的结果协议。"""

import json
import sys
from pathlib import Path

import pytest

from concuragent.execution.unittest_runner import main


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ("self.assertTrue(True)", 0),
        ("self.fail('bad')", 1),
        ("self.skipTest('skip')", 2),
        ("raise ValueError('not an assertion')", 2),
    ],
)
def test_verdict_on_real_unittest_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, code: int
) -> None:
    name = "test_" + tmp_path.name.replace("-", "_")
    (tmp_path / f"{name}.py").write_text(
        f"import unittest\nclass Demo(unittest.TestCase):\n    def test_demo(self): {body}\n"
    )
    summary = tmp_path / "summary.json"
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["runner", str(summary)])
    try:
        assert main() == code
        recorded = json.loads(summary.read_bytes())
        assert recorded["code"] == code and recorded["count"] == 1
        assert len(recorded["suite"]) == 64
    finally:
        sys.modules.pop(name, None)
