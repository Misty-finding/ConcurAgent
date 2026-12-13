"""拒绝用过期副本或变化的测试集为修复背书。"""

from pathlib import Path

import pytest

from concuragent.contracts.plan import Plan, Read
from concuragent.contracts.run import RunError
from concuragent.execution.local import run_tests
from concuragent.reports.session import query
from concuragent.runtime.session import create_run, execute, run_folder
from concuragent.workspace.copy import materialize


async def test_changed_suite_cannot_verify_patch(tmp_path: Path) -> None:
    root = tmp_path / "src"
    root.mkdir()
    (root / "calc.py").write_text("def clamp(value): return -1")
    (root / "test_suite.py").write_text(
        "import unittest\nfrom calc import clamp\nclass T(unittest.TestCase):\n"
        "    if clamp(0) < 0:\n        def test_original(self): self.fail()\n"
        "    else:\n        def test_replacement(self): pass\n"
    )
    plan = Plan.model_validate_json(
        (Path(__file__).parents[2] / "examples/repair.json").read_bytes()
    )
    key = await create_run(tmp_path, root, plan, allow_edit=True, allow_test=True)
    await execute(tmp_path, key)
    assert (await query(tmp_path, key))["error"] == "test_suite_changed"


@pytest.mark.parametrize("node", ["T02", "T03", "T04", "T06", "R10"])
async def test_no_completion_for_stale_copy(tmp_path: Path, node: str) -> None:
    root = tmp_path / "src"
    root.mkdir()
    (root / "f.py").write_text("x=0")
    plan = Plan(goal="inspect", steps=(Read(path="f.py"),))
    key = await create_run(tmp_path, root, plan)
    await execute(tmp_path, key, node)
    (run_folder(tmp_path, key) / "work" / "f.py").write_text("x=1")
    await execute(tmp_path, key)
    data = await query(tmp_path, key)
    assert data["error"] == "stale_workspace" and data["status"] == "failed"


def test_unittest_timeout_is_not_a_failure_baseline(tmp_path: Path) -> None:
    (tmp_path / "test_wait.py").write_text("import time\ntime.sleep(10)")
    with pytest.raises(RunError, match="test_timeout"):
        run_tests(tmp_path, materialize(tmp_path), timeout=0.25)
