from pathlib import Path

import pytest

from concuragent.app.project_inspection import Limits, inspect_selected
from concuragent.contracts.project import ProjectSummary
from concuragent.contracts.run import RunError
from concuragent.ui.project_screen import overview

POM = """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <parent><groupId>org.springframework.boot</groupId><version>2.7.12</version></parent>
  <properties><java.version>{java}</java.version></properties>
  <modules><module>feature</module><module>../outside</module></modules>
</project>"""


def test_inventory_is_metadata_only_and_distinguishes_same_name(tmp_path, monkeypatch):
    for name, java in (("A", "1.8"), ("B", "17")):
        top = tmp_path / name / "同名 项目"
        (top / "server/feature").mkdir(parents=True)
        (top / "tests/evidence").mkdir(parents=True)
        (top / "server/pom.xml").write_text(POM.format(java=java), encoding="utf8")
        (top / "server/feature/pom.xml").write_text("<project/>", encoding="utf8")
        (top / "tests/check.mjs").touch()
        (top / "tests/evidence/old.json").touch()
        (top / "settings.xml").touch()
    original = Path.open
    opened = []

    def guard(self, *args, **kwargs):
        opened.append(self.name)
        assert self.name == "pom.xml"
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard)
    a, b = (inspect_selected(tmp_path / name / "同名 项目") for name in ("A", "B"))
    assert a.project_id != b.project_id and a.metadata_digest != b.metadata_digest
    assert (a.java_level.value, b.java_level.value) == ("8", "17")
    assert a.spring_boot.value == "2.7.12"
    assert [m.value for m in a.modules] == ["server/feature"]
    assert a.partial and a.capabilities == ("local_inventory", "historical_report")
    assert {m.path for m in a.evidence_sources} == {"tests/check.mjs", "tests/evidence/old.json"}
    assert len(opened) == 4


def test_partial_and_missing_inventory(tmp_path):
    assert not inspect_selected(tmp_path).build_files
    with pytest.raises(RunError, match="项目目录不存在"):
        inspect_selected(tmp_path / "missing")
    with pytest.raises(RunError, match="绝对路径"):
        inspect_selected(Path("relative"))
    (tmp_path / "pom.xml").write_text(POM.format(java="1.8"), encoding="utf8")
    small = inspect_selected(tmp_path, Limits(file_bytes=5))
    assert small.partial and not small.build_files
    (tmp_path / "pom.xml").write_text(
        '<!DOCTYPE project SYSTEM "file:///outside"><project/>', encoding="utf8"
    )
    hostile = inspect_selected(tmp_path)
    assert hostile.partial and not hostile.build_files


def test_permission_failure_is_local(tmp_path, monkeypatch):
    original = Path.lstat

    def denied(self):
        if self == tmp_path:
            raise PermissionError("denied")
        return original(self)

    monkeypatch.setattr(Path, "lstat", denied)
    with pytest.raises(RunError, match="读取权限"):
        inspect_selected(tmp_path)


def test_overview_describes_unknown_build(tmp_path):
    summary = ProjectSummary(
        project_id="p",
        resolved_root=str(tmp_path),
        metadata_digest="m",
        build_files=(),
        java_level=None,
        spring_boot=None,
        modules=(),
        evidence_sources=(),
        capabilities=("local_inventory",),
        gaps=("需要登记受信入口",),
        partial=False,
    )
    text = overview(summary)
    assert "未识别构建类型" in text and "Java：未找到明确声明" in text
