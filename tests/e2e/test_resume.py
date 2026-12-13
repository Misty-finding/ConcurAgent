"""用独立解释器验证 CLI 重启与只读回放。"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def command(home: Path, *args: str, code: int = 0) -> dict:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from concuragent.app.main import main; raise SystemExit(main())",
            *args,
            "--state-dir",
            str(home),
            "--json",
        ],
        cwd=ROOT,
        capture_output=True,
        encoding="utf-8",
        timeout=20,
    )
    assert result.returncode == code, (result.stdout, result.stderr)
    return json.loads(result.stdout)


@pytest.mark.parametrize("pause", ["R07", "T04"])
def test_resume_from_another_process(tmp_path: Path, pause: str) -> None:
    start = command(
        tmp_path,
        "run",
        "examples/repair.json",
        "--root",
        "examples/repair",
        "--allow-edit",
        "--allow-test",
        "--pause-after",
        pause,
    )
    key = start["run_id"]
    assert start["status"] == "paused"
    assert command(tmp_path, "runs")["runs"][0]["id"] == key
    if pause == "T04":
        # 再暂停两次，分别覆盖测试执行之后和补丁落盘之后。
        for _ in range(2):
            assert command(tmp_path, "resume", key, "--pause-after", pause)["status"] == "paused"
    result = command(tmp_path, "resume", key)
    assert result["status"] == "completed"
    assert result["budget"]["turns"] == 6 and result["real_requests"] == 0
    assert command(tmp_path, "status", key) == result
    original = ROOT / "examples/repair/calc.py"
    assert "return -1" in original.read_text(encoding="utf-8")
    assert "return 0" in (Path(result["workspace"]) / "calc.py").read_text(encoding="utf-8")
    events = command(tmp_path, "trace", key)["events"]
    assert sum(e["node"] == "R06" for e in events) == 6
    assert sum(e["node"] == "T04" for e in events) == 6
    assert sum(e["node"] == "R12" for e in events) == (3 if pause == "T04" else 1)
    diff = command(tmp_path, "evidence", key, result["receipts"][2]["ref"])
    assert "+        return 0" in diff["text"]
    assert "test_negative" in command(tmp_path, "evidence", key, "2", "--lines", "1")["text"]
    assert command(tmp_path, "resume", key) == result
    assert command(tmp_path, "trace", key)["events"] == events
