"""Read the three suite manifests without evaluating build configuration."""

import json
import re
from pathlib import Path
from xml.etree import ElementTree
from xml.parsers import expat

from concuragent.contracts.run import RunError
from concuragent.contracts.workflow import ModuleInventory as ModuleRow

from .adapter import InventoryGap, ModuleInventory, ResolvedAnalysisUnit

MARKET = "group-buy-market"
MALL = "s-pay-mall-ddd"
WEB = "group-buy-web"
UNITS = (MARKET, MALL, WEB)
_MAX_MANIFEST_BYTES = 256 * 1024
_MODULE_NAME = re.compile(r"[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*")


def _local_file(root: Path, name: str) -> Path:
    path = root
    for part in name.split("/"):
        path /= part
        if path.is_symlink() or path.is_junction():
            raise RunError("linked_inventory_path")
    if not path.is_file():
        raise RunError("missing_file")
    return path


def _read_manifest(root: Path, name: str) -> bytes:
    with _local_file(root, name).open("rb") as stream:
        data = stream.read(_MAX_MANIFEST_BYTES + 1)
    if len(data) > _MAX_MANIFEST_BYTES:
        raise RunError("manifest_too_large")
    return data


def _reject_dtd(*details: object) -> None:
    raise RunError("pom_dtd_forbidden")


def _parse_pom(data: bytes) -> ElementTree.Element:
    # Reject a DOCTYPE before its internal subset or any entity can be processed.
    tree = ElementTree.TreeBuilder()
    parser = expat.ParserCreate(namespace_separator="}")

    def expanded(tag: str) -> str:
        return "{" + tag if "}" in tag else tag

    def start(tag: str, attrs: dict[str, str]) -> None:
        tree.start(expanded(tag), attrs)

    def end(tag: str) -> None:
        tree.end(expanded(tag))

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = tree.data
    parser.StartDoctypeDeclHandler = _reject_dtd
    try:
        parser.Parse(data, True)
        return tree.close()
    except (expat.ExpatError, LookupError, ValueError) as exc:
        raise RunError("invalid_pom") from exc


def _maven_unit(root: Path, unit_id: str, gaps: list[InventoryGap]) -> ResolvedAnalysisUnit:
    initial_gaps = len(gaps)
    pom = _parse_pom(_read_manifest(root, "pom.xml"))
    namespace = "{http://maven.apache.org/POM/4.0.0}" if pom.tag.startswith("{") else ""
    if pom.tag != namespace + "project":
        raise RunError("invalid_pom")
    rows: dict[str, ModuleRow] = {}
    for node in pom.findall(f"{namespace}modules/{namespace}module"):
        module = (node.text or "").strip()
        if not _MODULE_NAME.fullmatch(module) or module in rows:
            gaps.append(InventoryGap(code="invalid_maven_module", path="pom.xml", unit_id=unit_id))
            continue
        build = f"{module}/pom.xml"
        if _check_file(root, unit_id, build, gaps):
            rows[module] = ModuleRow(module_id=module, path=module, build_file=build)

    app = f"{unit_id}-app"
    entry = f"{app}/src/main/java/cn/bugstack/Application.java"
    if app not in rows:
        gaps.append(InventoryGap(code="missing_startup_module", path=app, unit_id=unit_id))
    java_entry = entry if app in rows and _check_file(root, unit_id, entry, gaps) else None
    return ResolvedAnalysisUnit(
        unit_id=unit_id,
        kind="maven_service",
        name=unit_id,
        root_path=str(root),
        build_file="pom.xml",
        module_inventory=tuple(rows.values()),
        startup_module=app if app in rows else None,
        entrypoint=java_entry,
        dynamic_supported=unit_id == MARKET and len(gaps) == initial_gaps,
        note=(
            "M1a: lock-order entry only." if unit_id == MARKET else "M4: dynamic analysis pending."
        ),
    )


def _check_file(root: Path, unit_id: str, name: str, gaps: list[InventoryGap]) -> bool:
    try:
        _local_file(root, name)
    except (RunError, OSError) as exc:
        code = str(exc) if isinstance(exc, RunError) else "unreadable_inventory_path"
        gaps.append(InventoryGap(code=code, path=name, unit_id=unit_id))
        return False
    return True


def _web_unit(root: Path, gaps: list[InventoryGap]) -> ResolvedAnalysisUnit:
    try:
        package: object = json.loads(_read_manifest(root, "package.json").decode("utf-8-sig"))
    except (ValueError, RecursionError) as exc:
        raise RunError("invalid_package_json") from exc
    if not isinstance(package, dict):
        raise RunError("invalid_package_json")
    tools: dict[str, str] = {}
    for section in ("devDependencies", "dependencies"):
        deps = package.get(section, {})
        if not isinstance(deps, dict):
            raise RunError("invalid_package_json")
        for key in ("vue", "vite"):
            version = deps.get(key)
            if isinstance(version, str) and version:
                tools[key] = version
    for key in ("vue", "vite"):
        if key not in tools:
            gaps.append(InventoryGap(code=f"missing_{key}", path="package.json", unit_id=WEB))
    entry = "index.html" if _check_file(root, WEB, "index.html", gaps) else None
    return ResolvedAnalysisUnit(
        unit_id=WEB,
        kind="frontend_web",
        name=WEB,
        root_path=str(root),
        build_file="package.json",
        entrypoint=entry,
        technologies=tuple(sorted(tools.items())),
        note="Suite Vue/Vite frontend, distinct from ConcurAgent/web (React). M4: inventory first.",
    )


def inventory_suite(root: Path) -> ModuleInventory:
    root = root.absolute()
    try:
        code = None if root.is_dir() else "not_suite_root" if root.exists() else "missing_root"
    except OSError:
        code = "unreadable_root"
    if code is not None:
        return ModuleInventory(gaps=(InventoryGap(code=code, path=str(root)),))
    units: list[ResolvedAnalysisUnit] = []
    gaps: list[InventoryGap] = []
    for unit_id in UNITS:
        folder = root / unit_id
        manifest = "package.json" if unit_id == WEB else "pom.xml"
        try:
            if folder.is_symlink() or folder.is_junction():
                raise RunError("linked_unit")
            if not folder.is_dir():
                gaps.append(InventoryGap(code="missing_unit", path=unit_id, unit_id=unit_id))
                continue
            unit = _web_unit(folder, gaps) if unit_id == WEB else _maven_unit(folder, unit_id, gaps)
        except (RunError, OSError) as exc:
            code = str(exc) if isinstance(exc, RunError) else "unreadable_manifest"
            gaps.append(InventoryGap(code=code, path=manifest, unit_id=unit_id))
            unit = ResolvedAnalysisUnit(
                unit_id=unit_id, kind="other", name=unit_id, root_path=str(folder), note=code
            )
        units.append(unit)
    if all(unit.kind == "other" for unit in units):
        gaps.append(InventoryGap(code="not_suite_root", path=str(root)))
    return ModuleInventory(units=tuple(units), gaps=tuple(gaps))
