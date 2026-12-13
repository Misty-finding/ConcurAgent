from pathlib import Path

import pytest

from concuragent.contracts.run import RunError
from concuragent.workspace.copy import materialize


def test_skip_non_source_and_generated_files(tmp_path: Path) -> None:
    root = tmp_path / "input"
    root.mkdir()
    (root / ".env").write_text("hidden")
    (root / "bin.dat").write_bytes(b"junk")
    (root / "target").mkdir()
    (root / "target" / "out.py").write_text("ignored")
    with pytest.raises(RunError, match="empty_workspace"):
        materialize(root)
    (root / "real.py").write_text("pass")
    rev = materialize(root, tmp_path / "stage")
    assert rev == materialize(tmp_path / "stage")
    assert list((tmp_path / "stage").iterdir()) == [tmp_path / "stage" / "real.py"]


def test_reject_recursive_and_large_source(tmp_path: Path) -> None:
    with pytest.raises(RunError, match="recursive_workspace"):
        materialize(tmp_path, tmp_path / "state")
    source = tmp_path / "big.py"
    source.write_bytes(b"a" * 300000)
    with pytest.raises(RunError, match="workspace_too_large"):
        materialize(tmp_path)
    with pytest.raises(RunError, match="invalid_root"):
        materialize(source)
