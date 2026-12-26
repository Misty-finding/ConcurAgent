import json
import os
import re
import stat
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import pytest

from concuragent.contracts.run import RunError
from concuragent.contracts.workflow import ScenarioContract
from concuragent.domains.concurrency.business import fixtures, maven, oracle, source
from concuragent.memory.experience import ProfileMemory
from concuragent.projects import AdapterManifest, BuildBundle, GroupBuySuiteAdapter, ProjectAdapter
from concuragent.storage.artifacts import digest

MARKET = "group-buy-market"
MALL = "s-pay-mall-ddd"
WEB = "group-buy-web"
MODULES = ("api", "app", "domain", "trigger", "infrastructure", "types")
OWNER = "1" * 32
IMAGE = "sha256:" + "a" * 64
JAR = maven.Bundle(key="b" * 64, sha="c" * 64, cached=True)


def _write(root: Path, relative: str, content: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    return path


@pytest.fixture
def suite(tmp_path: Path) -> Path:
    suite_root = tmp_path / "suite"
    for unit, modules in ((MARKET, MODULES), (MALL, ("app", "domain"))):
        root = suite_root / unit
        children = "".join(f"<module>{unit}-{name}</module>" for name in modules)
        _write(
            root,
            "pom.xml",
            f'<project xmlns="http://maven.apache.org/POM/4.0.0">'
            f"<modules>{children}</modules></project>",
        )
        for name in modules:
            _write(root, f"{unit}-{name}/pom.xml", "<project/>")
        _write(
            root, f"{unit}-app/src/main/java/cn/bugstack/Application.java", "class Application {}"
        )
    _write(
        suite_root / MARKET,
        maven.BOOT + "config/RedisClientConfig.java",
        "class RedisClientConfig {}",
    )
    _write(
        suite_root / WEB,
        "package.json",
        json.dumps({"dependencies": {"vue": "^3.5.13"}, "devDependencies": {"vite": "^6.2.2"}}),
    )
    _write(suite_root / WEB, "index.html", "<!doctype html><div id='app'></div>")
    for _, file, target in maven.TARGETS:
        statement = target + ("\n        }" if target.endswith("{") else "")
        _write(
            suite_root / MARKET,
            file,
            f"""class Example {{
    public void lockMarketPayOrder() {{
        {statement}
    }}
    public void anotherMethod() {{
        {statement}
    }}
}}
""",
        )
    _write(
        suite_root / MARKET,
        maven.DCC,
        "\n".join(
            f'@DCCValue("key{i}:default{i}")\nprivate volatile String field{i};' for i in range(4)
        )
        + '\n@DCCValue("last:default4")\nprivate String field4 = ",";\n',
    )
    return suite_root


def test_inventory_and_resolve(suite: Path) -> None:
    adapter = GroupBuySuiteAdapter()
    inventory = adapter.inventory(suite)
    assert not inventory.gaps
    assert [(unit.unit_id, unit.kind) for unit in inventory.units] == [
        (MARKET, "maven_service"),
        (MALL, "maven_service"),
        (WEB, "frontend_web"),
    ]
    market, mall, web = (adapter.resolve_app(suite, unit.unit_id) for unit in inventory.units)
    assert [row.module_id for row in market.module_inventory] == [
        f"{MARKET}-{name}" for name in MODULES
    ]
    assert market.startup_module == MARKET + "-app"
    assert market.build_file == "pom.xml" and market.entrypoint is not None
    assert (Path(market.root_path) / market.entrypoint).is_file()
    assert market.dynamic_supported
    assert mall.startup_module == MALL + "-app" and not mall.dynamic_supported and "M4" in mall.note
    assert web.build_file == "package.json" and web.entrypoint == "index.html"
    assert dict(web.technologies) == {"vue": "^3.5.13", "vite": "^6.2.2"}
    assert "ConcurAgent/web (React)" in web.note and not web.dynamic_supported
    with pytest.raises(RunError, match="unknown_unit"):
        adapter.resolve_app(suite, "web")


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_dtd_and_entities_are_rejected(suite: Path, encoding: str) -> None:
    adapter = GroupBuySuiteAdapter()
    payload = '<!DOCTYPE project [<!ENTITY child "fake-app">]><project>&child;</project>'
    (suite / MARKET / "pom.xml").write_bytes(payload.encode(encoding))
    inventory = adapter.inventory(suite)
    assert inventory.units[0].kind == "other"
    assert not inventory.units[0].module_inventory
    assert [(gap.unit_id, gap.code) for gap in inventory.gaps] == [(MARKET, "pom_dtd_forbidden")]
    with pytest.raises(RunError, match="unit_unavailable"):
        adapter.resolve_app(suite, MARKET)


def test_inventory_gaps(suite: Path, tmp_path: Path) -> None:
    adapter = GroupBuySuiteAdapter()
    assert [gap.code for gap in adapter.inventory(tmp_path / "absent").gaps] == ["missing_root"]
    assert "not_suite_root" in {gap.code for gap in adapter.inventory(suite / MARKET).gaps}
    (suite / WEB).rename(suite / "not-web")
    (suite / MALL / "pom.xml").write_text("<project", encoding="utf-8")
    (suite / MARKET / f"{MARKET}-api/pom.xml").unlink()
    inventory = adapter.inventory(suite)
    assert not inventory.units[0].dynamic_supported
    assert [(gap.unit_id, gap.code) for gap in inventory.gaps] == [
        (MARKET, "missing_file"),
        (MALL, "invalid_pom"),
        (WEB, "missing_unit"),
    ]
    with pytest.raises(RunError, match="unit_unavailable"):
        adapter.resolve_app(suite, WEB)


def test_inventory_never_traverses_module_names(suite: Path) -> None:
    _write(
        suite / MARKET,
        "pom.xml",
        f"<project><modules><module>../{MALL}</module></modules></project>",
    )
    inventory = GroupBuySuiteAdapter().inventory(suite)
    assert not inventory.units[0].module_inventory
    assert [gap.code for gap in inventory.gaps] == [
        "invalid_maven_module",
        "missing_startup_module",
    ]


@pytest.mark.parametrize(
    "package, codes",
    [
        ("[]", {"invalid_package_json"}),
        ("{", {"invalid_package_json"}),
        ('{"dependencies": true}', {"invalid_package_json"}),
        ("{}", {"missing_vue", "missing_vite", "missing_file"}),
    ],
)
def test_web_manifest_gaps(suite: Path, package: str, codes: set[str]) -> None:
    _write(suite / WEB, "package.json", package)
    (suite / WEB / "index.html").unlink()
    assert {gap.code for gap in GroupBuySuiteAdapter().inventory(suite).gaps} == codes


def test_manifest_catalog_and_environment() -> None:
    adapter: ProjectAdapter[oracle.Observation] = GroupBuySuiteAdapter()
    manifest = adapter.manifest()
    assert AdapterManifest.model_validate_json(manifest.model_dump_json()) == manifest
    assert manifest.adapter_id == "group-buy-suite" and manifest.supported_units == (
        MARKET,
        MALL,
        WEB,
    )
    assert (manifest.jdk_profile_id, manifest.image_tag, manifest.class_major) == (
        "jdk17-bytecode8",
        "concuragent-maven:17",
        52,
    )
    assert not manifest.java8_runtime_evidence
    limitations = "\n".join(manifest.hardcoded_constraints)
    for item in (
        "dcc_drift",
        "DCCService.java",
        "Application.java",
        "Drive.java",
        "RedisClientConfig.java",
        source.ENTRY,
        source.LOCK,
        "lock_market_pay_order",
    ):
        assert item in limitations
    (scenario,) = adapter.scenario_catalog(MARKET)
    assert ScenarioContract.model_validate_json(scenario.model_dump_json()) == scenario
    assert scenario.entry == "POST /api/v1/gbm/trade/lock_market_pay_order"
    assert {dep.ref for dep in scenario.required_dependencies} == {"mysql", "redis", "rabbitmq"}
    assert (
        "HTTP 200/0000" in " ".join(scenario.assertions)
        and "trial.cleanup" in scenario.cleanup_method
    )
    for artifact in (*scenario.legal_inputs, *scenario.required_dependencies):
        assert digest(Path(artifact.path).read_bytes()) == artifact.sha256
    assert "CF0000000001" in Path(scenario.legal_inputs[0].path).read_text(encoding="utf-8")
    assert not adapter.scenario_catalog(MALL) and not adapter.scenario_catalog(WEB)
    with pytest.raises(RunError, match="unknown_unit"):
        adapter.scenario_catalog("absent")

    plan = adapter.prepare_environment("run", OWNER)
    assert plan.bootstrap_required and plan.profile == "concuragent-lab"
    assert plan.namespace == fixtures.scope("run", OWNER)
    assert plan.namespace != adapter.prepare_environment("run", "2" * 32).namespace
    assert plan.fixture_digest == scenario.fixture_digest
    assert {check.split(":")[0] for check in plan.healthchecks} == {"mysql", "redis", "rabbitmq"}
    assert (
        digest(Path(plan.effective_config_ref.path).read_bytes())
        == plan.effective_config_ref.sha256
    )
    with pytest.raises(RunError, match="missing_run_id"):
        adapter.prepare_environment("", OWNER)


def test_drift_is_read_only_and_scoped_to_lock_order(suite: Path, tmp_path: Path) -> None:
    adapter, work = GroupBuySuiteAdapter(), suite / MARKET
    dcc = work / maven.DCC
    original = dcc.read_bytes()
    assert adapter.check_dcc_drift(work).matches == 5
    assert all(check.lines == (3,) and check.code is None for check in adapter.verify_targets(work))
    assert dcc.read_bytes() == original

    dcc.write_bytes(original.replace(b'@DCCValue("last:default4")', b"@Changed"))
    drift = adapter.check_dcc_drift(work)
    assert (drift.state, drift.code, drift.matches) == ("drift", "dcc_drift", 4)
    copy = tmp_path / "drifted"
    with pytest.raises(RunError, match="dcc_drift"):
        adapter.prepare_workspace(work, copy)
    assert not (copy / (maven.BOOT + "Drive.java")).exists()
    dcc.unlink()
    assert adapter.check_dcc_drift(work).state == "missing"
    _, path, target = maven.TARGETS[0]
    entry = work / path
    entry.write_bytes(entry.read_bytes().replace(target.encode(), b"// stale anchor", 1))
    assert target.encode() in entry.read_bytes()  # Other methods are not a valid substitute.
    entry_check, lock_check = adapter.verify_targets(work)
    assert (entry_check.code, entry_check.matches, lock_check.code) == ("probe_drift", 0, None)


def test_workspace_fixture_overlay_and_instrumentation(
    suite: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter, source_root = GroupBuySuiteAdapter(), suite / MARKET
    ddl = "\n".join(f"CREATE TABLE t{i} (\n  id INT\n) ENGINE=InnoDB;" for i in range(10))
    schema = _write(source_root, fixtures.SCHEMA, ddl)
    monkeypatch.setattr(fixtures, "DDL_HASH", digest(ddl.encode()))
    before = {p: p.read_bytes() for p in source_root.rglob("*") if p.is_file()}
    work = tmp_path / "frozen"
    assert re.fullmatch(r"[a-f0-9]{64}", adapter.prepare_workspace(source_root, work))
    assert b"@DCCValue" not in (work / maven.DCC).read_bytes()
    assert (work / (maven.BOOT + "Drive.java")).read_bytes() == (
        maven.ASSETS / "Drive.java"
    ).read_bytes()
    assert adapter.fixture_digest(work) == adapter.fixture_digest()
    anchors = [
        maven.Anchor(
            path=path,
            mark=mark,
            line=3,
            mapped_line=4,
            source_hash=digest(before[source_root / path]),
            calls=(),
        )
        for mark, path, _ in maven.TARGETS
    ]
    index = Mock(return_value=anchors)
    monkeypatch.setattr(maven, "index", index)
    stage = tmp_path / "catalog"
    with pytest.raises(RunError, match="workspace_not_prepared"):
        adapter.instrument_parallel(source_root, stage, image_digest=IMAGE, owner=OWNER)
    assert adapter.instrument_parallel(work, stage, image_digest=IMAGE, owner=OWNER) == tuple(
        anchors
    )
    index.assert_called_once_with(IMAGE, work, stage, OWNER)
    for anchor in anchors:
        assert f"CA_MARK {anchor.mark} ".encode() in (work / anchor.path).read_bytes()
    assert before == {p: p.read_bytes() for p in source_root.rglob("*") if p.is_file()}
    schema.write_bytes(schema.read_bytes() + b"\n-- changed")
    with pytest.raises(RunError, match="schema_drift"):
        adapter.fixture_digest(source_root)

    assets = tmp_path / "assets"
    for asset in ("compat-v1.sql", "seed-v1.sql"):
        _write(assets, asset, (maven.ASSETS / asset).read_text(encoding="utf-8") + "\n-- changed")
    old_digest = adapter.fixture_digest()
    monkeypatch.setattr(maven, "ASSETS", assets)
    assert adapter.fixture_digest() != old_digest


def test_class_major() -> None:
    assert GroupBuySuiteAdapter.class_major(bytes.fromhex("cafebabe00000034")) == 52
    assert GroupBuySuiteAdapter.class_major(bytes.fromhex("cafebabe0000003d")) == 61
    with pytest.raises(RunError, match="invalid_class_header"):
        GroupBuySuiteAdapter.class_major(b"not a class")


@pytest.mark.parametrize(
    "image, image_digest, major, flags, reason",
    [
        ("concuragent-maven:17", IMAGE, 61, (), "class_major_mismatch"),
        ("concuragent-maven:17", IMAGE, 52, ("-XX:MaxPermSize=256m",), "unsupported_jvm_flag"),
        ("concuragent-maven:17", "unlocked", 52, (), "image_digest_unlocked"),
        ("other:17", IMAGE, 52, (), "build_image_mismatch"),
        ("sha256:" + "0" * 64, IMAGE, 52, (), "build_image_mismatch"),
    ],
)
def test_preflight_blocks_builder(
    tmp_path: Path, image: str, image_digest: str, major: int, flags: tuple[str, ...], reason: str
) -> None:
    builder = Mock(side_effect=AssertionError("blocked build called builder"))
    adapter = GroupBuySuiteAdapter(builder=builder)
    stage = tmp_path / "stage"
    result = adapter.build(
        tmp_path,
        stage,
        image=image,
        image_digest=image_digest,
        observed_class_major=major,
        observed_jvm_flags=flags,
    )
    assert result.status == "blocked" and result.bundle is None
    assert any(message.startswith(reason) for message in result.reasons)
    assert not result.java8_runtime_evidence and not stage.exists()
    builder.assert_not_called()


def test_build_delegates_with_immutable_image_and_bound_cache(tmp_path: Path) -> None:
    builder = Mock(return_value=JAR)
    cache = ProfileMemory(tmp_path / "cache")
    adapter = GroupBuySuiteAdapter(builder=builder, cache=cache)
    stage = tmp_path / "stage"
    result = adapter.build(
        tmp_path,
        stage,
        image=adapter.manifest().image_tag,
        image_digest=IMAGE,
        observed_class_major=52,
        owner=OWNER,
        mode="parallel",
    )
    assert result.status == "ok" and result.bundle == BuildBundle(
        key=JAR.key, sha=JAR.sha, cached=True
    )
    assert not result.java8_runtime_evidence and "runtime JDK 17" in result.evidence_disclaimer
    salt = adapter.cache_key(
        image_digest=IMAGE,
        jdk_profile_id="jdk17-bytecode8",
        class_major=52,
        fixture_digest=adapter.fixture_digest(),
    )
    builder.assert_called_once_with(IMAGE, tmp_path, stage, OWNER, cache, salt, "parallel")


def test_cache_key_binds_all_four_inputs() -> None:
    key = partial(
        GroupBuySuiteAdapter.cache_key,
        image_digest=IMAGE,
        jdk_profile_id="jdk17-bytecode8",
        class_major=52,
        fixture_digest="4" * 64,
    )
    assert (
        len(
            {
                key(),
                key(image_digest="sha256:" + "5" * 64),
                key(jdk_profile_id="another-jdk"),
                key(class_major=61),
                key(fixture_digest="6" * 64),
            }
        )
        == 5
    )
    with pytest.raises(RunError, match="invalid_fixture_digest"):
        key(fixture_digest="changed")


def test_trial_and_cleanup_delegate_offline(tmp_path: Path) -> None:
    observation = oracle.observe("serial", "", "", "0 0 0", 0, "unavailable")
    runner, cleaner, phase = Mock(return_value=observation), Mock(), Mock()
    adapter = GroupBuySuiteAdapter(runner=runner, cleaner=cleaner)
    bundle = BuildBundle(key=JAR.key, sha=JAR.sha, cached=True)
    stage = tmp_path / "stage"
    assert (
        adapter.run_trial(tmp_path, stage, "run", OWNER, IMAGE, bundle, "serial", phase)
        is observation
    )
    runner.assert_called_once_with(tmp_path, stage, "run", OWNER, IMAGE, JAR, "serial", phase)
    adapter.cleanup("run", stage, OWNER)
    with pytest.raises(RunError, match="invalid_owner"):
        adapter.cleanup("run", stage, "bad-owner")
    cleaner.assert_called_once_with("run", stage, OWNER)


def _tree_state(root: Path) -> dict[str, tuple[int, int, int]]:
    state: dict[str, tuple[int, int, int]] = {}
    pending = [root]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                state[entry.path] = (info.st_mode, info.st_size, info.st_mtime_ns)
                linked = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                if stat.S_ISDIR(info.st_mode) and not linked:
                    pending.append(Path(entry.path))
    return state


def test_real_suite_inventory_is_read_only() -> None:
    root = Path(r"D:\develop\group-buy-suite")
    if not root.is_dir():
        pytest.skip("local GroupBuy suite is absent")
    before = _tree_state(root)
    inventory = GroupBuySuiteAdapter().inventory(root)
    assert _tree_state(root) == before
    assert [(u.unit_id, u.kind) for u in inventory.units] == [
        (MARKET, "maven_service"),
        (MALL, "maven_service"),
        (WEB, "frontend_web"),
    ]
    assert len(inventory.units[0].module_inventory) == 6
