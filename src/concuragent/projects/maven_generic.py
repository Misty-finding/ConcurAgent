"""Static inventory of a local Maven reactor and its Java entry candidates."""

import re
from collections import deque
from collections.abc import Iterator
from pathlib import Path
from xml.etree.ElementTree import Element

from concuragent.contracts.run import RunError
from concuragent.contracts.workflow import ModuleInventory as ModuleRow
from concuragent.contracts.workflow import ScenarioContract

from ._inventory import _parse_pom, _read_manifest
from .adapter import InventoryGap, ModuleInventory, ResolvedAnalysisUnit

_POM_NAMESPACE = "{http://maven.apache.org/POM/4.0.0}"
_BOOT_PARENT = ("org.springframework.boot", "spring-boot-starter-parent")
_BOOT_PLUGIN = ("org.springframework.boot", "spring-boot-maven-plugin")
_JAVA_NON_CODE = re.compile(
    r'""".*?"""|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//[^\n]*|/\*.*?\*/', re.S
)
_MAIN = re.compile(r"\b(?:public\s+static|static\s+public)\s+void\s+main\s*\(")
_BOOT = re.compile(
    r"@(?:org\.springframework\.boot\.autoconfigure\.)?SpringBootApplication\b"
    r"|\bSpringApplication\s*\.\s*run\s*\("
)


def _pom(root: Path, path: str) -> Element:
    pom = _parse_pom(_read_manifest(root, path))
    if pom.tag not in ("project", _POM_NAMESPACE + "project"):
        raise RunError("invalid_pom")
    # Strip only Maven's own namespace so extension elements cannot masquerade as POM fields.
    for node in pom.iter():
        node.tag = node.tag.removeprefix(_POM_NAMESPACE)
    return pom


def _value(pom: Element, name: str) -> str:
    return (pom.findtext(name) or "").strip()


def _declares_boot_main_class(pom: Element) -> bool:
    return any(
        (_value(plugin, "groupId"), _value(plugin, "artifactId")) == _BOOT_PLUGIN
        and plugin.find("configuration/mainClass") is not None
        for plugin in pom.findall("build/plugins/plugin")
    )


def _module_path(pom_dir: Path, declaration: str) -> Path | None:
    if not declaration or declaration.startswith("/"):
        return None
    parts = [part for part in declaration.split("/") if part not in ("", ".")]
    if parts[-1:] == ["pom.xml"]:
        parts.pop()
    if any(
        part == ".." or part.rstrip(" .") != part or any(char in part for char in '\\:*?"<>|\x00')
        for part in parts
    ):
        return None
    return pom_dir.joinpath(*parts) if parts else None


def _declared_technologies(pom: Element) -> dict[str, str]:
    values: dict[str, str] = {}
    compiler = next(
        (
            plugin
            for plugin in pom.findall("build/plugins/plugin")
            if _value(plugin, "artifactId") == "maven-compiler-plugin"
        ),
        None,
    )
    for key in ("release", "source", "target"):
        name = f"maven.compiler.{key}"
        value = _value(compiler, f"configuration/{key}") if compiler is not None else ""
        if found := value or _value(pom, f"properties/{name}"):
            values[name] = found
    if java := _value(pom, "properties/java.version"):
        values["java"] = java
    if (_value(pom, "parent/groupId"), _value(pom, "parent/artifactId")) == _BOOT_PARENT:
        if boot := _value(pom, "parent/version"):
            values["spring-boot"] = boot
    # Resolve simple local property aliases only; never query Maven's effective model.
    for name, value in values.items():
        match = re.fullmatch(r"\$\{([\w.-]+)\}", value)
        if match:
            values[name] = _value(pom, f"properties/{match[1]}") or value
    return values


def _java_files(root: Path, module: Path) -> Iterator[str]:
    folder = root / module
    for part in ("src", "main", "java"):
        folder /= part
        if folder.is_symlink() or folder.is_junction():
            raise RunError("linked_inventory_path")
    if not folder.is_dir():
        return

    def raise_error(exc: OSError) -> None:
        raise exc

    for directory, children, files in folder.walk(on_error=raise_error):
        children[:] = sorted(child for child in children if not (directory / child).is_junction())
        for name in sorted(files):
            if name.endswith(".java"):
                yield (directory / name).relative_to(root).as_posix()


def _entries(root: Path, module: Path, gaps: list[tuple[str, str]]) -> Iterator[tuple[int, str]]:
    for path in _java_files(root, module):
        try:
            code = _JAVA_NON_CODE.sub(" ", _read_manifest(root, path).decode("utf-8-sig"))
        except (RunError, OSError, UnicodeError) as exc:
            gaps.append((str(exc) if isinstance(exc, RunError) else "unreadable_java_source", path))
            continue
        if _MAIN.search(code):
            yield 1 if _BOOT.search(code) else 0, path


class GenericMavenAdapter:
    """Discovery-only adapter; execution requires a project-specific harness."""

    def inventory(self, root: Path) -> ModuleInventory:
        root = root.absolute()
        build_file = "pom.xml"
        try:
            if root.is_symlink() or root.is_junction():
                raise RunError("linked_inventory_path")
            pom = _pom(root, build_file)
        except (RunError, OSError) as exc:
            code = str(exc) if isinstance(exc, RunError) else "unreadable_manifest"
            return ModuleInventory(gaps=(InventoryGap(code=code, path=build_file),))

        unit_id = _value(pom, "artifactId") or root.name or str(root)
        gaps = [("dynamic_analysis_unsupported", build_file)]
        poms = {Path("."): pom}
        queue = deque(poms)
        seen = set(queue)
        while queue:
            module = queue.popleft()
            descriptor = (module / build_file).as_posix()
            descriptor_pom = poms[module]
            if descriptor_pom.find("profiles/profile/modules/module") is not None:
                gaps.append(("maven_profile_modules_unsupported", descriptor))
            if _declares_boot_main_class(descriptor_pom):
                gaps.append(("spring_boot_main_class_unverified", descriptor))
            for node in descriptor_pom.findall("modules/module"):
                child = _module_path(module, (node.text or "").strip())
                if child is None or child in seen:
                    gaps.append(("invalid_maven_module", descriptor))
                    continue
                seen.add(child)
                path = (child / build_file).as_posix()
                try:
                    poms[child] = _pom(root, path)
                except (RunError, OSError) as exc:
                    gaps.append(
                        (str(exc) if isinstance(exc, RunError) else "unreadable_manifest", path)
                    )
                    continue
                queue.append(child)

        entries: list[tuple[int, Path, str]] = []
        for module, descriptor_pom in poms.items():
            if _value(descriptor_pom, "build/sourceDirectory") not in ("", "src/main/java"):
                gaps.append(
                    ("custom_java_source_directory_unsupported", (module / build_file).as_posix())
                )
                continue
            try:
                entries.extend((rank, module, path) for rank, path in _entries(root, module, gaps))
            except (RunError, OSError) as exc:
                gaps.append(
                    (
                        str(exc) if isinstance(exc, RunError) else "unreadable_java_source",
                        module.as_posix(),
                    )
                )

        startup, entry = None, None
        if entries:
            rank = max(item[0] for item in entries)
            best = [item for item in entries if item[0] == rank]
            if len(best) == 1:
                _, startup, entry = best[0]
            else:
                gaps.extend(("ambiguous_startup_entry", candidate) for _, _, candidate in best)
        else:
            gaps.append(("missing_startup_entry", build_file))

        technologies: dict[str, str] = {}
        root_module = Path(".")
        declarations = (root_module,) if startup in (None, root_module) else (root_module, startup)
        for module in declarations:
            declared = _declared_technologies(poms[module])
            technologies.update(declared)
            if any("${" in value for value in declared.values()):
                gaps.append(("unresolved_maven_property", (module / build_file).as_posix()))
        rows = tuple(
            ModuleRow(
                module_id=module.as_posix(),
                path=module.as_posix(),
                build_file=(module / build_file).as_posix(),
            )
            for module in poms
            if module != root_module or len(poms) == 1 or startup == module
        )
        unit = ResolvedAnalysisUnit(
            unit_id=unit_id,
            kind="maven_service",
            name=_value(pom, "name") or unit_id,
            root_path=str(root),
            build_file=build_file,
            module_inventory=rows,
            startup_module=startup.as_posix() if startup is not None else None,
            entrypoint=entry,
            technologies=tuple(sorted(technologies.items())),
            note="Static Maven declarations and startup candidates only; no build or trial support.",
        )
        return ModuleInventory(
            units=(unit,),
            gaps=tuple(InventoryGap(code=code, path=path, unit_id=unit_id) for code, path in gaps),
        )

    def resolve_app(self, root: Path, unit_id: str) -> ResolvedAnalysisUnit:
        for unit in self.inventory(root).units:
            if unit.unit_id == unit_id:
                return unit
        raise RunError(f"unit_unavailable: {unit_id}")

    def scenario_catalog(self, unit_id: str) -> tuple[ScenarioContract, ...]:
        """No dynamic scenarios are available for generic Maven units."""
        return ()
