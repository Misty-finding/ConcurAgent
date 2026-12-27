import hashlib
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from concuragent.contracts.profiles import (
    compatibility_matrix,
    jdk8_runtime_profile,
    jdk17_bytecode8_profile,
    load_jdk_profiles,
    preflight_jdk,
)
from concuragent.contracts.run import RunError
from concuragent.projects import GenericMavenAdapter, WebInventoryReport, inspect_web_unit

_SUITE = Path("D:/develop/group-buy-suite")
_BOOT_PARENT = """
<parent><groupId>org.springframework.boot</groupId>
<artifactId>spring-boot-starter-parent</artifactId><version>3.4.3</version></parent>
"""
_BOOT_ENTRY = """
@SpringBootApplication
public class Example {
    public static void main(String... args) { SpringApplication.run(Example.class, args); }
}
"""


def _write(root: Path, path: str, text: str) -> Path:
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8", newline="\n")
    return file


def _package(root: Path) -> None:
    _write(
        root,
        "package.json",
        json.dumps(
            {
                "name": "group-buy-web",
                "version": "0.1.0",
                "dependencies": {"vue": "^3.5.13"},
                "devDependencies": {"vite": "^6.2.2"},
            }
        ),
    )


def test_generic_adapter_inventories_single_module_spring_boot(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "pom.xml",
        '<project xmlns="http://maven.apache.org/POM/4.0.0">'
        f"{_BOOT_PARENT}<artifactId>example</artifactId><name>Example</name>"
        "<properties><java.version>21</java.version></properties>"
        "<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId>"
        "<configuration><release>${java.version}</release></configuration></plugin>"
        "</plugins></build></project>",
    )
    path = "src/main/java/example/Example.java"
    _write(tmp_path, path, _BOOT_ENTRY)
    _write(tmp_path, "src/main/java/example/Noise.java", "/* " + _BOOT_ENTRY + " */")
    _write(tmp_path, "src/test/java/example/TestApplication.java", _BOOT_ENTRY)

    adapter = GenericMavenAdapter()
    result = adapter.inventory(tmp_path)
    (unit,) = result.units
    (module,) = unit.module_inventory
    assert (unit.unit_id, unit.name, unit.kind) == ("example", "Example", "maven_service")
    assert (module.module_id, module.path, module.build_file) == (".", ".", "pom.xml")
    assert (unit.startup_module, unit.entrypoint) == (".", path)
    assert dict(unit.technologies) == {
        "java": "21",
        "maven.compiler.release": "21",
        "spring-boot": "3.4.3",
    }
    assert unit.dynamic_supported is False
    assert {gap.code for gap in result.gaps} == {"dynamic_analysis_unsupported"}
    assert adapter.resolve_app(tmp_path, "example") == unit
    assert adapter.scenario_catalog(unit.unit_id) == ()
    with pytest.raises(RunError, match="unit_unavailable"):
        adapter.resolve_app(tmp_path, "other")


def test_generic_reactor_keeps_partial_results_and_prefers_spring_entry(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "pom.xml",
        "<project><artifactId>reactor</artifactId><modules><module>./services/</module>"
        "<module>../outside</module><module>missing</module><module>services</module>"
        "</modules></project>",
    )
    _write(
        tmp_path,
        "services/pom.xml",
        "<project><modules><module>app/pom.xml</module></modules></project>",
    )
    _write(tmp_path, "services/app/pom.xml", f"<project>{_BOOT_PARENT}</project>")
    _write(
        tmp_path, "src/main/java/Tool.java", "class Tool { public static void main(String[] a) {} }"
    )
    entry = "services/app/src/main/java/Example.java"
    _write(tmp_path, entry, _BOOT_ENTRY)

    result = GenericMavenAdapter().inventory(tmp_path)
    (unit,) = result.units
    assert [module.path for module in unit.module_inventory] == ["services", "services/app"]
    assert (unit.startup_module, unit.entrypoint) == ("services/app", entry)
    assert dict(unit.technologies) == {"spring-boot": "3.4.3"}
    assert [(gap.code, gap.path) for gap in result.gaps[1:]] == [
        ("invalid_maven_module", "pom.xml"),
        ("missing_file", "missing/pom.xml"),
        ("invalid_maven_module", "pom.xml"),
    ]


def test_generic_inventory_does_not_guess_between_startup_candidates(tmp_path: Path) -> None:
    _write(tmp_path, "pom.xml", "<project><artifactId>example</artifactId></project>")
    for name in ("First.java", "Second.java"):
        _write(tmp_path, f"src/main/java/{name}", _BOOT_ENTRY)
    result = GenericMavenAdapter().inventory(tmp_path)
    (unit,) = result.units
    assert unit.startup_module is unit.entrypoint is None
    assert [gap.path for gap in result.gaps if gap.code == "ambiguous_startup_entry"] == [
        "src/main/java/First.java",
        "src/main/java/Second.java",
    ]


def test_generic_inventory_explains_maven_configuration_it_cannot_resolve(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "pom.xml",
        "<project><artifactId>example</artifactId>"
        "<properties><java.version>${external.version}</java.version></properties>"
        "<build><sourceDirectory>custom/java</sourceDirectory></build>"
        "<profiles><profile><id>extra</id><modules><module>optional</module></modules>"
        "</profile></profiles></project>",
    )
    result = GenericMavenAdapter().inventory(tmp_path)
    (unit,) = result.units
    assert unit.startup_module is None
    assert dict(unit.technologies)["java"] == "${external.version}"
    assert {gap.code for gap in result.gaps} == {
        "dynamic_analysis_unsupported",
        "maven_profile_modules_unsupported",
        "custom_java_source_directory_unsupported",
        "unresolved_maven_property",
        "missing_startup_entry",
    }


@pytest.mark.parametrize("main_class", ["example.OtherApplication", "${external.mainClass}"])
def test_generic_inventory_marks_configured_boot_entry_unverified(
    tmp_path: Path, main_class: str
) -> None:
    plugin = (
        "<artifactId>spring-boot-maven-plugin</artifactId>"
        f"<configuration><mainClass>{main_class}</mainClass></configuration>"
    )
    boot = f"<plugin><groupId>org.springframework.boot</groupId>{plugin}</plugin>"
    _write(
        tmp_path,
        "pom.xml",
        "<project><artifactId>reactor</artifactId><modules><module>app</module></modules>"
        f"<build><pluginManagement><plugins>{boot}</plugins></pluginManagement>"
        f"<plugins><plugin><groupId>example</groupId>{plugin}</plugin></plugins>"
        "</build></project>",
    )
    _write(
        tmp_path,
        "app/pom.xml",
        f'<project xmlns="http://maven.apache.org/POM/4.0.0"><artifactId>app</artifactId>'
        f"<build><plugins>{boot}</plugins></build></project>",
    )
    entry = "app/src/main/java/Example.java"
    _write(tmp_path, entry, _BOOT_ENTRY)

    result = GenericMavenAdapter().inventory(tmp_path)
    (unit,) = result.units
    assert (unit.startup_module, unit.entrypoint, unit.dynamic_supported) == ("app", entry, False)
    assert [(gap.code, gap.path, gap.unit_id) for gap in result.gaps] == [
        ("dynamic_analysis_unsupported", "pom.xml", "reactor"),
        ("spring_boot_main_class_unverified", "app/pom.xml", "reactor"),
    ]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_generic_inventory_rejects_dtd_before_entity_expansion(
    tmp_path: Path, encoding: str
) -> None:
    (tmp_path / "pom.xml").write_bytes(
        (
            '<!DOCTYPE project [<!ENTITY artifact "untrusted">]>'
            "<project><artifactId>&artifact;</artifactId></project>"
        ).encode(encoding)
    )
    result = GenericMavenAdapter().inventory(tmp_path)
    assert result.units == ()
    assert [(gap.code, gap.path) for gap in result.gaps] == [("pom_dtd_forbidden", "pom.xml")]


def test_web_inventory_reports_bindings_and_gaps_without_evaluating_vite(tmp_path: Path) -> None:
    _package(tmp_path)
    _write(
        tmp_path,
        "vite.config.ts",
        r"""
import { defineConfig } from 'vite'
const unrelated = { server: { proxy: { '/ignored': 'http://127.0.0.1:8080' } } }
export default defineConfig({
  server: {
    proxy: {
      // '/comment': 'http://127.0.0.1:8091',
      '/market-api': {
        rewrite: (path) => path.replace(/^\/market-api/, ''),
        target: "http://127.0.0.1:8091",
      },
      '/mall-api': 'http://127.0.0.1:8080',
      '/remote': 'http://example.invalid:8091',
      '/computed': { target: process.env.BACKEND },
    },
  },
});
""",
    )
    report = inspect_web_unit(tmp_path, ("group-buy-market",))
    assert report.unit_id == "group-buy-web" and report.package_version == "0.1.0"
    assert dict(report.technologies) == {"vue": "^3.5.13", "vite": "^6.2.2"}
    assert [(row.prefix, row.target, row.backend_unit_id) for row in report.proxy_bindings] == [
        ("/market-api", "http://127.0.0.1:8091", "group-buy-market"),
        ("/mall-api", "http://127.0.0.1:8080", None),
        ("/remote", "http://example.invalid:8091", None),
    ]
    assert [(gap.code, gap.path) for gap in report.gaps] == [
        ("dynamic_e2e_unsupported", "."),
        ("unknown_proxy_backend", "vite.config.ts#server.proxy[/mall-api]"),
        ("unknown_proxy_backend", "vite.config.ts#server.proxy[/remote]"),
        ("unsupported_vite_proxy_target", "vite.config.ts#server.proxy[/computed]"),
    ]
    assert report.dynamic_e2e_supported is False and report.not_concuragent_ui is True
    assert WebInventoryReport.model_validate_json(report.model_dump_json()) == report
    with pytest.raises(ValidationError, match="frozen"):
        report.proxy_bindings[0].target = "http://127.0.0.1:8080"
    with pytest.raises(ValidationError, match="frozen"):
        report.unit_id = "concuragent-ui"


@pytest.mark.parametrize(
    ("source", "gap"),
    [
        ("export default {server: {proxy: {}}}", "missing_server_proxy"),
        ("export default defineConfig(() => config)", "unsupported_vite_proxy_config"),
        ("export default {server: {proxy: {...other}}}", "unsupported_vite_proxy_config"),
        (
            "export default {server: {proxy: {'/bad': 'http://localhost:no'}}}",
            "unsupported_vite_proxy_target",
        ),
    ],
)
def test_web_inventory_reports_unsupported_js_configs(
    tmp_path: Path, source: str, gap: str
) -> None:
    _package(tmp_path)
    _write(tmp_path, "vite.config.js", source)
    report = inspect_web_unit(tmp_path, ())
    assert not report.proxy_bindings
    assert {item.code for item in report.gaps} == {"dynamic_e2e_unsupported", gap}


def test_web_inventory_can_read_plain_js_proxy(tmp_path: Path) -> None:
    _package(tmp_path)
    _write(
        tmp_path,
        "vite.config.js",
        "export default {server: {proxy: {'/mall': 'http://127.0.0.1:8080'}}}",
    )
    report = inspect_web_unit(tmp_path, ("s-pay-mall-ddd",))
    assert report.proxy_bindings[0].backend_unit_id == "s-pay-mall-ddd"
    assert {item.code for item in report.gaps} == {"dynamic_e2e_unsupported"}


def test_web_inventory_rejects_concuragent_workbench_path() -> None:
    root = Path(__file__).resolve().parents[2]
    with pytest.raises(RunError, match="concuragent_ui_not_supported"):
        inspect_web_unit(root / "src" / ".." / "web", ())


def test_compatibility_matrix_separates_runtime_evidence_from_class_major() -> None:
    java17, java8 = load_jdk_profiles()
    assert (java17, java8) == (jdk17_bytecode8_profile(), jdk8_runtime_profile())
    matrix = compatibility_matrix()
    assert set(matrix) == {"jdk17-bytecode8", "jdk8-runtime"}
    for profile, version, requirement in (
        (java17, 17, "ineligible"),
        (java8, 8, "observed_jdk8_execution"),
    ):
        row = matrix[profile.profile_id]
        assert row.profile == profile and row.java8_evidence_requirement == requirement
        assert (profile.compile_jdk, profile.runtime_jdk) == (version, version)
        assert (profile.target_bytecode, profile.class_major) == (8, 52)
        assert (profile.tool_jdk, profile.rapid_jdk) == (21, "17/21")
    assert not java17.java8_runtime_evidence and java8.java8_runtime_evidence
    assert java8.unsupported_jvm_flags == ()
    flags = ("-XX:MaxPermSize=256m", "-XX:+PrintGCDateStamps")
    digest = "sha256:" + "a" * 64
    for profile, status in ((java17, "blocked"), (java8, "ok")):
        result = preflight_jdk(profile, 52, flags, digest)
        assert result.status == status and result.java8_runtime_evidence is False


def _suite_inputs(root: Path) -> dict[Path, str]:
    files = [root / "group-buy-web" / name for name in ("package.json", "vite.config.ts")]
    for name in ("group-buy-market", "s-pay-mall-ddd"):
        project = root / name
        poms = [project / "pom.xml", *sorted(project.glob("*/pom.xml"))]
        files.extend(poms)
        for pom in poms:
            files.extend((pom.parent / "src/main/java").rglob("*.java"))
    return {file: hashlib.sha256(file.read_bytes()).hexdigest() for file in files}


@pytest.mark.skipif(
    not _SUITE.is_dir(), reason="optional real group-buy-suite checkout not present"
)
def test_real_suite_inventory_is_read_only() -> None:
    before = _suite_inputs(_SUITE)
    adapter = GenericMavenAdapter()
    units = []
    for name in ("group-buy-market", "s-pay-mall-ddd"):
        result = adapter.inventory(_SUITE / name)
        (unit,) = result.units
        assert unit.unit_id == name and len(unit.module_inventory) >= 2
        assert unit.startup_module == f"{name}-app"
        assert unit.entrypoint == f"{name}-app/src/main/java/cn/bugstack/Application.java"
        assert [(gap.code, gap.path) for gap in result.gaps] == [
            ("dynamic_analysis_unsupported", "pom.xml"),
            ("spring_boot_main_class_unverified", f"{name}-app/pom.xml"),
        ]
        units.append(unit)
    assert dict(units[1].technologies)["java"] == "1.8"
    assert dict(units[1].technologies)["spring-boot"] == "2.7.12"
    report = inspect_web_unit(_SUITE / "group-buy-web", units)
    assert [(row.prefix, row.target, row.backend_unit_id) for row in report.proxy_bindings] == [
        ("/market-api", "http://127.0.0.1:8091", "group-buy-market"),
        ("/mall-api", "http://127.0.0.1:8080", "s-pay-mall-ddd"),
    ]
    assert {gap.code for gap in report.gaps} == {"dynamic_e2e_unsupported"}
    assert _suite_inputs(_SUITE) == before
