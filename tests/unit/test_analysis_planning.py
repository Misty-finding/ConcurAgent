"""Synthetic, local-only Group Buy reactor; no build, parser process or runtime."""

import json
from pathlib import Path

import pytest

from concuragent.contracts.workflow import SnapshotIdentity
from concuragent.domains.concurrency.business import fixtures, maven, project, source
from concuragent.projects import GroupBuySuiteAdapter
from concuragent.projects._inventory import MALL, MARKET, WEB
from concuragent.storage.artifacts import digest
from concuragent.workflow.analysis_planning import (
    MarketAnalysisPreparation,
    prepare_market_analysis,
)

MODULES = tuple(
    f"{MARKET}-{name}" for name in ("types", "trigger", "infrastructure", "domain", "app", "api")
)
APP = maven.BOOT + "Application.java"
BOOT = "@SpringBootApplication class Application { public static void main(String[] args) {} }"
UPDATE = (
    '<update id="updateAddLockCount">update group_buy_order set lock_count=lock_count+1</update>'
)
NAMESPACE = "cn.bugstack.infrastructure.dao.IGroupBuyOrderDao"


def write(root: Path, name: str, text: str) -> None:
    path = project.native(root) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def reactor(market: Path, modules: tuple[str, ...]) -> None:
    rows = "".join(f"<module>{module}</module>" for module in modules)
    write(
        market,
        "pom.xml",
        f"<project><artifactId>{MARKET}</artifactId><modules>{rows}</modules></project>",
    )
    for name in modules:
        write(market, f"{name}/pom.xml", f"<project><artifactId>{name}</artifactId></project>")


@pytest.fixture
def market(tmp_path: Path) -> Path:
    root = tmp_path / MARKET
    reactor(root, MODULES)
    write(root, APP, BOOT)
    for _, path, target in maven.TARGETS:
        mapping = (
            '@RequestMapping("/api/v1/gbm/trade/")\nclass MarketTradeController {\n'
            '    @RequestMapping(value = "lock_market_pay_order", method = RequestMethod.POST)\n'
            if path == source.ENTRY
            else "class TradeLockOrderService {\n"
        )
        statement = target + ("\n        }" if target.endswith("{") else "")
        write(
            root,
            path,
            mapping + "    public void lockMarketPayOrder() {\n        " + statement + "\n    }\n}",
        )
    write(
        root,
        source.REPO,
        "class TradeRepository {\n"
        "    public void lockOutTradeNo(String trade) {}\n"
        "    public Object queryMarketPayOrderEntityByOutTradeNo(String n) { return null; }\n"
        "    public Object lockMarketPayOrder(Object arg) { return dao.updateAddLockCount(arg); }\n}",
    )
    write(root, source.XML, f'<mapper namespace="{NAMESPACE}">{UPDATE}</mapper>')
    return root


def files(root: Path) -> dict[str, str]:
    base = project.native(root)
    return {
        p.relative_to(base).as_posix(): digest(p.read_bytes())
        for p in base.rglob("*")
        if p.is_file()
    }


def snapshot(data: dict[str, str]) -> tuple[SnapshotIdentity, bytes]:
    manifest = json.dumps({"files": data}, sort_keys=True).encode()
    return (
        SnapshotIdentity(
            snapshot_id=digest(manifest),
            manifest_sha256=digest(manifest),
            file_count=len(data),
            source_root="not-used-for-reads",
            jdk_profile_id="fixture",
            maven_version="unobserved",
            created_at="test",
        ),
        manifest,
    )


def plan(
    root: Path, *, unit_id: str = MARKET, scenario_id: str | None = None
) -> MarketAnalysisPreparation:
    return prepare_market_analysis(
        GroupBuySuiteAdapter().inventory(root.parent),
        root,
        *snapshot(files(root)),
        unit_id=unit_id,
        scenario_id=scenario_id,
    )


def test_frozen_refs_stable_tasks_and_only_the_existing_recipe(market: Path) -> None:
    before = files(market)
    result = plan(market)
    assert result == plan(market)
    assert files(market) == before
    assert [t.module.path for t in result.tasks] == sorted(MODULES)
    assert len({task.task_id for task in result.tasks}) == 6
    assert result.reactor_ref and result.reactor_ref.sha256 == before["pom.xml"]
    assert result.startup_candidate_ref and result.startup_candidate_ref.path == APP
    ledger = [ref for task in result.tasks for ref in task.files]
    assert {ref.path for ref in ledger} == set(before) - {"pom.xml"}
    assert all(
        ref.sha256 == before[ref.path] and result.snapshot_manifest_sha256 in ref.ref
        for ref in ledger
    )
    for task in result.tasks:
        assert task.module.source_ref in task.files
        assert task.module.source_ref and task.module.source_ref.path == task.module.build_file
        assert all(ref.path.startswith(task.module.path + "/") for ref in task.files)
    assert all(gap.code == "module_java_source_unavailable" for gap in result.gaps)
    recipe = result.lock_order
    assert (recipe.contract,) == GroupBuySuiteAdapter().scenario_catalog(MARKET)
    assert tuple(ref.path for ref in recipe.source_refs) == tuple(project.FOCUS)
    assert all(ref in ledger for ref in recipe.source_refs)
    assert [check.lines for check in recipe.target_checks] == [(5,), (3,)]
    assert recipe.mapper_statement == source.mapper(
        (project.native(market) / source.XML).read_text("utf8")
    )
    assert {g.code for g in recipe.gaps} == {
        "structural_bindings_unverified",
        "lock_and_transaction_scope_unobserved",
        "fixture_and_trial_unverified",
        "fixture_source_unlisted",
    }

    reactor(market, tuple(reversed(MODULES)))
    changed = plan(market)
    assert result.snapshot_manifest_sha256 != changed.snapshot_manifest_sha256
    assert [t.task_id for t in result.tasks] == [t.task_id for t in changed.tasks]
    assert [ref.sha256 for ref in changed.lock_order.source_refs] == [
        ref.sha256 for ref in recipe.source_refs
    ]
    assert changed.lock_order.source_refs != recipe.source_refs


@pytest.mark.parametrize("unit_id", [MALL, WEB, "unknown", "../group-buy-market"])
def test_other_units_cannot_fall_back_to_market(market: Path, unit_id: str) -> None:
    result = plan(market, unit_id=unit_id)
    assert not result.tasks and not result.lock_order.contract
    assert result.gaps[0].code == "unit_out_of_scope"


def test_missing_and_ambiguous_suite_inventory(market: Path) -> None:
    suite = GroupBuySuiteAdapter().inventory(market.parent)
    for units, code in [((), "market_unit_missing"), (suite.units * 2, "ambiguous_market_unit")]:
        result = prepare_market_analysis(
            suite.model_copy(update={"units": units}), market, *snapshot(files(market))
        )
        assert not result.tasks and code in {gap.code for gap in result.gaps}


@pytest.mark.parametrize(
    "modules,code",
    [
        (MODULES + (MARKET + "-seventh",), "module_budget_exceeded"),
        (MODULES + (MODULES[0],), "invalid_maven_module"),
        (MODULES[:-1] + (MALL,), "module_out_of_scope"),
    ],
)
def test_invalid_reactor_never_returns_a_truncated_plan(
    market: Path, modules: tuple[str, ...], code: str
) -> None:
    reactor(market, modules)
    result = plan(market)
    assert not result.tasks and not result.lock_order.contract
    assert code in {gap.code for gap in result.gaps}


def test_missing_pom_and_duplicate_boot_candidates_block_scope(market: Path) -> None:
    pom = market / MODULES[0] / "pom.xml"
    pom.unlink()
    missing = plan(market)
    assert not missing.tasks and "missing_file" in {gap.code for gap in missing.gaps}
    reactor(market, MODULES)
    write(market, f"{MARKET}-api/src/main/java/Other.java", BOOT)
    ambiguous = plan(market)
    assert not ambiguous.tasks
    assert len([g for g in ambiguous.gaps if g.code == "ambiguous_startup_entry"]) == 2


def test_portable_module_identity_rejects_case_collisions(market: Path) -> None:
    reactor(market, MODULES[:-1] + (MARKET + "-APP",))
    result = plan(market)
    assert not result.tasks
    assert result.gaps[0].code == "ambiguous_module_path"


def test_snapshot_must_agree_with_suite_and_manifest(market: Path) -> None:
    suite = GroupBuySuiteAdapter().inventory(market.parent)
    snap, body = snapshot(files(market))
    assert (
        prepare_market_analysis(suite, market, snap, body + b" ").gaps[0].code
        == "snapshot_manifest_mismatch"
    )
    reactor(market, MODULES[:-1])
    mismatch = prepare_market_analysis(suite, market, *snapshot(files(market)))
    assert not mismatch.tasks and "market_reactor_mismatch" in {gap.code for gap in mismatch.gaps}


@pytest.mark.parametrize(
    "name", ["../escape.java", "bad\\name", "D:/other.java", "/other/pom.xml", "a/./b"]
)
def test_invalid_manifest_path_blocks_before_access(market: Path, name: str) -> None:
    suite = GroupBuySuiteAdapter().inventory(market.parent)
    result = prepare_market_analysis(suite, market, *snapshot({name: "a" * 64}))
    assert not result.tasks and result.gaps[0].code == "invalid_snapshot_file"


def test_coverage_does_not_guess_unlisted_or_stale_source(market: Path) -> None:
    suite = GroupBuySuiteAdapter().inventory(market.parent)
    ledger = files(market)
    del ledger[source.ENTRY]
    ledger[source.LOCK] = "b" * 64
    ledger["orphan.java"] = "a" * 64
    result = prepare_market_analysis(suite, market, *snapshot(ledger))
    assert len(result.tasks) == 6 and result.lock_order.contract is None
    assert {(g.code, g.path) for g in result.gaps} >= {
        ("file_outside_module_scope", "orphan.java"),
        ("snapshot_file_mismatch", source.LOCK),
    }
    assert {ref.path for ref in result.lock_order.source_refs} == {source.REPO, source.XML}
    assert not {source.ENTRY, source.LOCK, "orphan.java"} & {
        ref.path for t in result.tasks for ref in t.files
    }


@pytest.mark.parametrize("name", tuple(project.FOCUS))
def test_missing_lock_order_evidence_does_not_erase_module_tasks(market: Path, name: str) -> None:
    (project.native(market) / name).unlink()
    result = plan(market)
    assert len(result.tasks) == 6 and result.lock_order.contract is None
    assert [(g.code, g.path) for g in result.lock_order.gaps] == [("snapshot_file_unlisted", name)]


@pytest.mark.parametrize(
    "name,code",
    [
        (source.ENTRY, "probe_drift"),
        (source.LOCK, "probe_drift"),
        (source.REPO, "repository_method_missing_or_ambiguous"),
        (source.XML, "mapper_statement_missing_or_ambiguous"),
    ],
)
def test_no_first_match_for_ambiguous_evidence(market: Path, name: str, code: str) -> None:
    path = project.native(market) / name
    data = path.read_text("utf8")
    write(
        market, name, data.replace(UPDATE, UPDATE * 2) if name == source.XML else data + "\n" + data
    )
    result = plan(market)
    assert result.lock_order.contract is None
    assert (code, name) in {(g.code, g.path) for g in result.lock_order.gaps}


@pytest.mark.parametrize(
    "xml,code",
    [
        (f"<mapper>{UPDATE}</mapper>", "mapper_namespace_missing"),
        (
            f'<mapper namespace="{NAMESPACE}">{UPDATE.replace("+1", "+${value}")}</mapper>',
            "dynamic_mapper",
        ),
        ('<!DOCTYPE mapper [<!ENTITY x "foo">]><mapper/>', "mapper_entities_unsupported"),
        ("<broken>", "invalid_mapper"),
    ],
)
def test_unbound_mapper_is_not_described(market: Path, xml: str, code: str) -> None:
    write(market, source.XML, xml)
    result = plan(market)
    assert not result.lock_order.contract and result.lock_order.gaps[0].code == code


def test_no_route_or_scenario_substitution(market: Path) -> None:
    rejected = plan(market, scenario_id="settlement")
    assert rejected.lock_order.gaps[0].code == "scenario_out_of_scope"
    assert not rejected.lock_order.contract
    controller = (project.native(market) / source.ENTRY).read_text("utf8")
    write(market, source.ENTRY, controller.replace("lock_market_pay_order", "another_operation"))
    result = plan(market)
    assert not result.lock_order.contract
    assert result.lock_order.gaps[0].code == "lock_order_route_missing_or_ambiguous"


def test_wrong_fixture_cannot_inherit_the_catalog_pin(market: Path) -> None:
    write(market, fixtures.SCHEMA, "not the reviewed fixture")
    result = plan(market)
    assert result.tasks and result.lock_order.contract is None
    assert result.lock_order.gaps[0].code == "schema_drift"
    assert not result.lock_order.fixture_source_ref


@pytest.mark.parametrize("case", ["empty", "duplicate", "no_assertions", "missing_inputs"])
def test_catalog_must_provide_one_backed_contract(
    market: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    (recipe,) = GroupBuySuiteAdapter().scenario_catalog(MARKET)
    catalog = {
        "empty": (),
        "duplicate": (recipe, recipe),
        "no_assertions": (recipe.model_copy(update={"assertions": ()}),),
        "missing_inputs": (recipe.model_copy(update={"legal_inputs": ()}),),
    }[case]
    monkeypatch.setattr(GroupBuySuiteAdapter, "scenario_catalog", lambda self, unit: catalog)
    result = plan(market)
    assert result.tasks and result.lock_order.contract is None
    assert result.lock_order.gaps


def test_smaller_scope_and_other_unit_files_do_not_create_tasks(market: Path) -> None:
    reactor(market, (MARKET + "-app",))
    other = f"{MALL}/src/main/java/App.java"
    write(market, other, BOOT)
    result = plan(market)
    (task,) = result.tasks
    assert task.module.module_id == MARKET + "-app"
    assert (other, "file_outside_module_scope") in {(g.path, g.code) for g in result.gaps}
    assert not result.lock_order.contract
    assert not any(ref.path == other for ref in task.files)


def test_manifest_aliases_and_duplicate_json_keys_block(market: Path) -> None:
    suite = GroupBuySuiteAdapter().inventory(market.parent)
    snap, body = snapshot({"pom.xml": "a" * 64, "POM.xml": "b" * 64})
    ambiguous = prepare_market_analysis(suite, market, snap, body)
    assert not ambiguous.tasks and ambiguous.gaps[0].code == "ambiguous_snapshot_path"
    duplicate = b'{"files":{},"files":{}}'
    snap = snap.model_copy(update={"manifest_sha256": digest(duplicate)})
    invalid = prepare_market_analysis(suite, market, snap, duplicate)
    assert not invalid.tasks and invalid.gaps[0].code == "invalid_snapshot_manifest"
