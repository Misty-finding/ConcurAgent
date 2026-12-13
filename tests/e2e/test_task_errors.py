import json
import sys
from pathlib import Path

import pytest

from concuragent.app.main import main


def test_text_query_and_failed_recall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    def cli(*args: str, code: int = 0) -> str:
        monkeypatch.setattr(sys, "argv", ["concuragent", *args])
        assert main() == code
        result = capsys.readouterr()
        return result.out or result.err

    output = cli("run", "examples/repair.json", "--root", "examples/repair", "--allow-test", code=1)
    key = output.split()[1]
    assert "edit_not_authorized" in output and "exit=1" in output
    assert key in cli("runs") and "T02" in cli("trace", key)
    assert "return -1" in cli("evidence", key, "1")
    assert "unknown_receipt" in cli("evidence", key, "777", code=1)
    assert "invalid_range" in cli("evidence", key, "1", "--start", "777", code=1)
    assert "invalid_run_id" in cli("resume", "../other", code=1)
    assert "unknown_run" in cli("status", "a" * 32, code=1)
    assert "invalid_budget" in cli(
        "run", "examples/repair.json", "--root", "examples/repair", "--tokens", "-1", code=1
    )


def test_invalid_plan_never_prints_raw_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = tmp_path / "bad.json"
    for payload in ('{"secret":"do_not_echo"}', "x" * 300000):
        plan.write_text(payload)
        monkeypatch.setattr(
            sys, "argv", ["concuragent", "run", str(plan), "--root", str(tmp_path), "--json"]
        )
        assert main() == 1
        out = capsys.readouterr().out
        assert "do_not_echo" not in out and json.loads(out)["status"] == "failed"
