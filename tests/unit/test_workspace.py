import os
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


@pytest.mark.skipif(os.name != "nt", reason="Windows MAX_PATH")
def test_long_maven_workspace_round_trip(tmp_path: Path) -> None:
    rel = Path(
        "group-buy-market-domain/src/main/java/cn/bugstack/domain/activity/service/trial/"
        "thread/QueryGroupBuyActivityDiscountVOThreadTask.java"
    )
    root = tmp_path / "input"
    source = root / rel
    source.parent.mkdir(parents=True)
    source.write_bytes(b"class Trial {}")
    runs = tmp_path / ".concuragent" / "a1.eu5jBn" / "runs"
    work = runs / ("a" * 32) / "work" / ("b" * 32) / "workspace"
    assert len(str(work / rel)) >= 260

    expected = materialize(root, maven=True)
    assert materialize(root, work, maven=True) == expected
    assert materialize(work) == expected
    stage = tmp_path / "stage"
    assert materialize(work, stage, maven=True) == expected
    assert (stage / rel).read_bytes() == source.read_bytes()
    edited = b"class Edited {}"
    preview = materialize(root, replacement=(source, edited))
    assert preview != expected
    assert materialize(work, replacement=(work / rel, edited)) == preview


@pytest.mark.skipif(os.name != "nt", reason="Windows MAX_PATH")
def test_long_workspace_root_and_recursive_destination(tmp_path: Path) -> None:
    root = tmp_path / "input"
    root.mkdir()
    (root / "real.py").write_bytes(b"pass")
    work = tmp_path / ("a" * 125) / ("b" * 125) / "workspace"
    rev = materialize(root, work)
    assert materialize(work) == rev
    with pytest.raises(RunError, match="recursive_workspace"):
        materialize(work, work / "nested")


def test_reject_linked_source_directory(tmp_path: Path) -> None:
    root = tmp_path / "input"
    root.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    (other / "outside.py").write_bytes(b"pass")
    link = root / "linked"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(other), str(link))
    else:
        link.symlink_to(other, target_is_directory=True)
    with pytest.raises(RunError, match="linked_workspace"):
        materialize(root)
