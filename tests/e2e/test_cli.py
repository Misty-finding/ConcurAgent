"""通过实际命令入口验证输出和退出状态。"""

import json
import sys
from pathlib import Path

import pytest

from concuragent.app.main import main


def test_read_json_from_explicit_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "中文.py").write_text("# 第一行\nreturn_value = 5\n", encoding="utf-8")
    args = ["concuragent", "read", "中文.py", "--root", str(tmp_path), "--end", "1", "--json"]
    monkeypatch.setattr(sys, "argv", args)

    assert main() == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    body = json.loads(captured.out)
    assert body["mode"] == "scripted"
    assert body["evidence"]["text"] == "# 第一行"
    assert body["evidence"]["path"] == "中文.py"


def test_failure_goes_to_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["concuragent", "read", "../outside.py"])
    assert main() == 1
    captured = capsys.readouterr()
    assert not captured.out
    assert "path_denied" in captured.err
