from pathlib import Path

import pytest

from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import Edit
from concuragent.contracts.plan import Test as Check
from concuragent.contracts.run import RunError
from concuragent.storage.lock import writer
from concuragent.tools.invoke import invoke, stage
from concuragent.workspace.copy import materialize


def workspace(tmp_path: Path) -> Frame:
    work = tmp_path / "work"
    work.mkdir()
    (work / "calc.py").write_text("a = 1")
    revision = materialize(work)
    return Frame(snapshot=revision, origin=revision, allow_edit=True, allow_test=True)


async def test_recovery_after_edit_does_not_repeat_it(tmp_path: Path) -> None:
    frame = workspace(tmp_path)
    edit = Edit(path="calc.py", old="1", new="11")
    stage(tmp_path, edit, frame)
    first = await invoke(tmp_path, edit, frame)
    recovered = await invoke(tmp_path, edit, frame)
    assert recovered == first
    assert (tmp_path / "work" / "calc.py").read_text() == "a = 11"
    (tmp_path / "work" / "calc.py").write_text("a = 111")
    with pytest.raises(RunError, match="unknown_edit_effect"):
        await invoke(tmp_path, edit, frame)


async def test_no_repeat_of_unknown_test(tmp_path: Path) -> None:
    frame = workspace(tmp_path)
    stage(tmp_path, Check(), frame)
    (tmp_path / "test-1.started").touch()
    with pytest.raises(RunError, match="unknown_test_effect"):
        await invoke(tmp_path, Check(), frame)


def test_concurrent_writer_rejected(tmp_path: Path) -> None:
    with writer(tmp_path), pytest.raises(RunError, match="run_busy"), writer(tmp_path):
        pytest.fail("second writer entered")
