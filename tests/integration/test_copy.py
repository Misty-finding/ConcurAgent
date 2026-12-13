from pathlib import Path

import pytest

from concuragent.contracts.plan import Edit
from concuragent.contracts.run import RunError
from concuragent.execution.local import run_tests
from concuragent.tools.edit import apply, prepare
from concuragent.workspace.copy import materialize

SAMPLE = Path(__file__).resolve().parents[2] / "examples" / "repair"


def test_real_failure_then_fix_in_fresh_copy(tmp_path: Path) -> None:
    work = tmp_path / "work"
    rev = materialize(SAMPLE, work)
    status, count, log, _ = run_tests(work, rev)
    assert (status, count) == (1, 2)
    assert "test_negative" in log
    action = Edit(path="calc.py", old="return -1", new="return 0")
    file, data, patch = prepare(work, action)
    after = materialize(work, replacement=(file, data))
    assert "-        return -1" in patch
    apply(work, action, after)
    assert materialize(work) == after != rev
    assert run_tests(work, after)[:2] == (0, 2)
    assert materialize(SAMPLE) == rev


def test_empty_suite_is_not_success(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("print('OK')")
    assert run_tests(tmp_path, materialize(tmp_path))[:2] == (2, 0)


def test_edit_requires_unique_anchor(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_bytes(b"\xef\xbb\xbfpass\r\npass\r\n")
    with pytest.raises(RunError, match="ambiguous_edit"):
        prepare(tmp_path, Edit(path="a.py", old="pass", new="ok"))
    _, data, _ = prepare(tmp_path, Edit(path="a.py", old="pass\npass", new="a\nb"))
    assert data == b"\xef\xbb\xbfa\r\nb\r\n"


def test_oracle_is_protected(tmp_path: Path) -> None:
    materialize(SAMPLE, tmp_path / "work")
    with pytest.raises(RunError, match="protected_test"):
        prepare(tmp_path / "work", Edit(path="test_calc.py", old="0", new="1"))
