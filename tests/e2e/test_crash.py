"""在真实副本写入后、SQLite 回执前中断独立解释器。"""

import asyncio
import subprocess
import sys
from pathlib import Path

from concuragent.contracts.plan import Plan
from concuragent.reports.session import query
from concuragent.runtime.session import create_run, execute, run_folder

ROOT = Path(__file__).parents[2]

CRASH_ON_EDIT = """
import asyncio,os,sys
from pathlib import Path
import concuragent.tools.invoke as invocation
from concuragent.runtime.session import execute

original=invocation.apply
def stop_after_write(*args):
    original(*args)
    os._exit(73)
invocation.apply=stop_after_write
asyncio.run(execute(Path(sys.argv[1]),sys.argv[2]))
"""


def test_recover_after_actual_process_exit(tmp_path: Path) -> None:
    plan = Plan.model_validate_json((ROOT / "examples/repair.json").read_bytes())
    key = asyncio.run(
        create_run(tmp_path, ROOT / "examples/repair", plan, allow_edit=True, allow_test=True)
    )
    child = subprocess.run(
        [sys.executable, "-c", CRASH_ON_EDIT, str(tmp_path), key],
        cwd=ROOT,
        capture_output=True,
        timeout=30,
    )
    assert child.returncode == 73, child.stderr
    before = asyncio.run(query(tmp_path, key))
    assert before["next"] == "T04" and len(before["receipts"]) == 2
    work = run_folder(tmp_path, key) / "work"
    assert "return 0" in (work / "calc.py").read_text(encoding="utf-8")
    asyncio.run(execute(tmp_path, key))
    result = asyncio.run(query(tmp_path, key))
    assert result["status"] == "completed"
    assert result["budget"]["turns"] == 6
    assert sum(r["tool"] == "edit" for r in result["receipts"]) == 1
