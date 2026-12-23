"""Read bounded build metadata; never import code, execute tools, or use the model."""

import os
import stat
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree as ET

from concuragent.contracts.project import Fact, Material, ProjectSummary
from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest

SKIP = {"target", "build", "dist", "node_modules", "vendor", "logs", "venv", "__pycache__"}
TEST_SUFFIXES = {".mjs", ".js", ".ts", ".java", ".py", ".jmx"}


@dataclass(frozen=True, slots=True)
class Limits:
    entries: int = 512
    modules: int = 64
    file_bytes: int = 256 * 1024
    total_bytes: int = 4 * 1024 * 1024
    materials: int = 64


def _plain(path: Path) -> os.stat_result:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise RunError("已跳过链接或目录联接")
    return info


def _root(path: Path) -> Path:
    if not path.is_absolute():
        raise RunError("请输入本机项目的完整绝对路径")
    if os.name == "nt" and path.drive.startswith("\\"):
        raise RunError("此入口只接受本地磁盘目录")
    root = Path(os.path.abspath(path))
    try:
        for parent in reversed((root, *root.parents)):
            _plain(parent)
        if not root.is_dir():
            raise RunError("所选路径不是目录")
        return root.resolve(strict=True)
    except OSError as exc:
        raise RunError("项目目录不存在或没有读取权限") from exc


@dataclass
class Scan:
    root: Path
    limits: Limits
    seen: int = 0
    used: int = 0
    partial: bool = False
    sources: dict[str, str] = field(default_factory=dict)
    gaps: list[str] = field(default_factory=list)

    def within(self, p: Path) -> os.stat_result:
        relative = p.relative_to(self.root)
        if not relative.parts or any(
            x in {"..", "."} or x.startswith(".") or x.lower() in SKIP for x in relative.parts
        ):
            raise RunError("超出只读检查范围")
        for parent in reversed(relative.parents):
            if parent.parts:
                _plain(self.root / parent)
        return _plain(p)

    def children(self, p: Path) -> Iterator[Path]:
        try:
            if p != self.root and not stat.S_ISDIR(self.within(p).st_mode):
                return
            with os.scandir(p) as entries:
                for entry in entries:
                    self.seen += 1
                    if self.seen > self.limits.entries:
                        self.partial = True
                        return
                    candidate = p / entry.name
                    try:
                        self.within(candidate)
                    except (OSError, RunError):
                        continue
                    yield candidate
        except FileNotFoundError:
            return
        except (OSError, RunError):
            self.partial = True

    def read(self, p: Path) -> bytes:
        info = self.within(p)
        cap = min(self.limits.file_bytes, self.limits.total_bytes - self.used)
        if not stat.S_ISREG(info.st_mode) or info.st_size > cap:
            raise RunError("文件超出读取限制")
        with p.open("rb") as stream:
            raw = stream.read(cap + 1)
        if len(raw) > cap:
            raise RunError("文件超出读取限制")
        self.used += len(raw)
        self.sources[p.relative_to(self.root).as_posix()] = digest(raw)
        return raw

    def pom(self, p: Path) -> ET.Element | None:
        try:
            data = self.read(p).decode("utf-8-sig")
            if "\x00" in data or "<!DOCTYPE" in data.upper() or "<!ENTITY" in data.upper():
                raise RunError("不读取带 DTD 或实体声明的 POM")
            root = ET.fromstring(data)
            for elem in root.iter():
                elem.tag = elem.tag.rsplit("}", 1)[-1]
            if root.tag != "project":
                raise RunError("不是 Maven 项目描述")
            return root
        except FileNotFoundError:
            return None
        except (OSError, RunError, ValueError, ET.ParseError):
            self.partial = True
            self.gaps.append(f"无法读取或解析：{p.relative_to(self.root).as_posix()}")
            return None


def _text(pom: ET.Element, key: str) -> str:
    return (pom.findtext(key) or "").strip()


def _value(pom: ET.Element, key: str) -> str:
    val = _text(pom, key)
    if val.startswith("${") and val.endswith("}"):
        val = _text(pom, f"properties/{val[2:-1]}")
    return val if "${" not in val and len(val) <= 100 else ""


def _versions(pom: ET.Element, name: str) -> tuple[Fact | None, Fact | None]:
    java = None
    for key in (
        "properties/maven.compiler.release",
        "properties/java.version",
        "properties/maven.compiler.source",
        "properties/maven.compiler.target",
    ):
        val = _value(pom, key)
        if val and val.removeprefix("1.").isdigit():
            java = Fact(value=val.removeprefix("1."), path=name, basis=key)
            break
    boot = None
    if _text(pom, "parent/groupId") == "org.springframework.boot":
        val = _value(pom, "parent/version")
        if val:
            boot = Fact(value=val, path=name, basis="Spring Boot parent/version")
    return java, boot


def _maven(scan: Scan) -> tuple[tuple[str, ...], Fact | None, Fact | None, tuple[Fact, ...]]:
    root_pom = scan.root / "pom.xml"
    roots = [root_pom]
    roots.extend(p / "pom.xml" for p in scan.children(scan.root) if p.is_dir())
    pending = roots[: scan.limits.modules + 1]
    scan.partial |= len(pending) < len(roots)
    builds: list[str] = []
    modules: dict[str, Fact] = {}
    inspected: set[Path] = set()
    java = boot = None
    while pending:
        p = pending.pop(0)
        if p in inspected:
            continue
        inspected.add(p)
        pom = scan.pom(p)
        if pom is None:
            continue
        name = p.relative_to(scan.root).as_posix()
        builds.append(name)
        maybe_java, maybe_boot = _versions(pom, name)
        java, boot = java or maybe_java, boot or maybe_boot
        for node in pom.findall("modules/module"):
            raw = (node.text or "").strip()
            relative = Path(raw.replace("\\", "/"))
            if (
                not raw
                or relative.anchor
                or any(
                    part in {"..", "."} or part.startswith(".") or part.lower() in SKIP
                    for part in relative.parts
                )
            ):
                scan.partial = True
                continue
            path = p.parent / relative
            label = path.relative_to(scan.root).as_posix()
            if label in modules:
                continue
            if len(modules) >= scan.limits.modules:
                scan.partial = True
                break
            modules[label] = Fact(value=label, path=name, basis="modules/module")
            pending.append(path / "pom.xml")
    return tuple(builds), java, boot, tuple(modules.values())


def _materials(scan: Scan) -> tuple[Material, ...]:
    result: list[Material] = []
    for loc in ("tests", "test", "src/test", "tests/evidence", "tests/reports"):
        for p in scan.children(scan.root / loc):
            if not p.is_file():
                continue
            kind: Literal["test", "historical_report"]
            if loc.endswith(("/evidence", "/reports")) and p.suffix == ".json":
                kind = "historical_report"
            elif p.suffix in TEST_SUFFIXES:
                kind = "test"
            else:
                continue
            if len(result) >= scan.limits.materials:
                scan.partial = True
                return tuple(result)
            result.append(Material(path=p.relative_to(scan.root).as_posix(), kind=kind))
    return tuple(sorted(result, key=lambda x: (x.kind, x.path)))


def inspect_selected(path: Path, limits: Limits = Limits()) -> ProjectSummary:
    root = _root(path)
    scan = Scan(root, limits)
    builds, java, boot, modules = _maven(scan)
    materials = _materials(scan)
    caps: tuple[Literal["local_inventory", "historical_report"], ...] = ("local_inventory",)
    if any(m.kind == "historical_report" for m in materials):
        caps += ("historical_report",)
    reason = (
        "当前 Java 17 单类检测器不支持 Maven 多模块或 Spring Boot 服务。"
        if modules or boot
        else "该项目尚无可执行的登记模块和受信入口。"
    )
    return ProjectSummary(
        project_id=digest(os.path.normcase(str(root)).encode()),
        resolved_root=str(root),
        metadata_digest=digest(repr(sorted(scan.sources.items())).encode()),
        build_files=builds,
        java_level=java,
        spring_boot=boot,
        modules=modules,
        evidence_sources=materials,
        capabilities=caps,
        gaps=(reason, "请与测试维护者确认目标、受信测试入口和运行环境，再登记送测。", *scan.gaps),
        partial=scan.partial,
    )
