"""Read-only C1/C2 preparation for the Group Buy market reactor.

Core calls GroupBuySuiteAdapter.inventory on the suite, freezes the selected
market into a pristine local workspace, and passes its SnapshotIdentity and
original snapshot-files.json bytes (the ``files`` map uses market-relative
paths). The workspace must stay immutable during this call. The file ledger
accounts for the supplied manifest; completeness of the snapshot is Core's job.

An empty ``tasks`` tuple blocks C1 admission. Otherwise use each task's ID once
per Run in WorkflowStore.create_task, with kind ``module_analysis``,
unit_path=module.path and stage=BudgetStage.STRUCTURE.value. Carry the manifest SHA,
inventory, file refs and gaps in Core's existing plan and stage artifacts. A
missing scenario contract blocks the C2 handoff independently of the C1 tasks.

Publish the reviewed plan through the existing artifact store. Use its digest
as plan_ref and bind each side-effecting action's hash to its exact inputs.
Use storage.recovery.create_approval_ticket with the expiry, approve_ticket
on the user's decision and consume_approval_ticket once at dispatch for that
Run, plan and action. Changes need fresh approval. No ticket is issued here.

C1 still needs the complete snapshot producer, persistent task admission and
coverage reporting. C2 hands off one existing recipe and static source checks.
Core still needs snapshot-bound structural catalog evidence for call/shared
state and runtime lock/transaction binding, fixture/environment qualification,
and stage wiring. No trial, probe insertion, or runtime verdict is produced.
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree

from concuragent.contracts.profiles import full_module_budget
from concuragent.contracts.run import RunError
from concuragent.contracts.tools import READ, ReadError
from concuragent.contracts.workflow import ArtifactRef, ScenarioContract, SnapshotIdentity
from concuragent.contracts.workflow import ModuleInventory as ModuleRow
from concuragent.domains.concurrency.business import fixtures, project, source
from concuragent.policy.paths import resolve_source
from concuragent.projects import (
    DriftCheck,
    GenericMavenAdapter,
    GroupBuySuiteAdapter,
    InventoryGap,
    ModuleInventory,
)
from concuragent.projects._inventory import MARKET, _parse_pom
from concuragent.storage.artifacts import digest

_POM = "pom.xml"
_MANIFEST = "snapshot-files.json"
_ADVISORY_MAVEN = {"spring_boot_main_class_unverified", "unresolved_maven_property"}


@dataclass(frozen=True, slots=True)
class ModuleTask:
    task_id: str
    module: ModuleRow
    files: tuple[ArtifactRef, ...]  # coverage of the supplied snapshot manifest


@dataclass(frozen=True, slots=True)
class LockOrderPreparation:
    """Static draft. Assertions and dependency refs are from the adapter, not observations."""

    contract: ScenarioContract | None = None
    source_refs: tuple[ArtifactRef, ...] = ()
    target_checks: tuple[DriftCheck, ...] = ()
    mapper_statement: source.Statement | None = None
    fixture_source_ref: ArtifactRef | None = None
    gaps: tuple[InventoryGap, ...] = ()


@dataclass(frozen=True, slots=True)
class MarketAnalysisPreparation:
    snapshot_manifest_sha256: str
    tasks: tuple[ModuleTask, ...] = ()
    reactor_ref: ArtifactRef | None = None
    startup_candidate_ref: ArtifactRef | None = None
    gaps: tuple[InventoryGap, ...] = ()
    lock_order: LockOrderPreparation = LockOrderPreparation()


def _gap(code: str, path: str = _POM, *, unit_id: str = MARKET) -> InventoryGap:
    return InventoryGap(code=code, path=path, unit_id=unit_id)


def _sorted_gaps(gaps: list[InventoryGap]) -> tuple[InventoryGap, ...]:
    return tuple(sorted(gaps, key=lambda item: (item.path, item.code, item.unit_id or "")))


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate JSON key")
    return values


def _files(snapshot: SnapshotIdentity, manifest: bytes) -> dict[str, ArtifactRef]:
    if digest(manifest) != snapshot.manifest_sha256:
        raise RunError("snapshot_manifest_mismatch")
    try:
        raw: object = json.loads(manifest, object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError) as exc:
        raise RunError("invalid_snapshot_manifest") from exc
    if not isinstance(raw, dict) or not isinstance(files := raw.get("files"), dict):
        raise RunError("invalid_snapshot_manifest")
    if len(files) != snapshot.file_count:
        raise RunError("snapshot_file_count_mismatch")
    if len({path.casefold() for path in files}) != len(files):
        raise RunError("ambiguous_snapshot_path")
    refs = {}
    for path, sha in sorted(files.items()):
        relative = PurePosixPath(path)
        if (
            not relative.parts
            or relative.anchor
            or relative.as_posix() != path
            or ".." in relative.parts
            or "\\" in path
            or ":" in path
            or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in path)
            or not isinstance(sha, str)
            or not re.fullmatch(r"[a-f0-9]{64}", sha)
        ):
            raise RunError("invalid_snapshot_file")
        refs[path] = ArtifactRef(
            path=path, sha256=sha, ref=f"snapshot:{snapshot.manifest_sha256}:{path}"
        )
    return refs


def _read(root: Path, ref: ArtifactRef) -> bytes:
    try:
        with resolve_source(root, ref.path).open("rb") as stream:
            raw = stream.read(READ.max_bytes + 1)
    except FileNotFoundError as exc:
        raise RunError("snapshot_file_missing") from exc
    except (OSError, ReadError) as exc:
        raise RunError("snapshot_file_unreadable") from exc
    if len(raw) > READ.max_bytes:
        raise RunError("snapshot_file_too_large")
    if digest(raw) != ref.sha256:
        raise RunError("snapshot_file_mismatch")
    return raw


def _lock_order(
    root: Path,
    refs: dict[str, ArtifactRef],
    verified: dict[str, bytes],
    file_gaps: list[InventoryGap],
    scenario_id: str | None,
) -> LockOrderPreparation:
    adapter = GroupBuySuiteAdapter()
    try:
        contracts = adapter.scenario_catalog(MARKET)
    except (OSError, RunError, ValueError):
        return LockOrderPreparation(gaps=(_gap("scenario_catalog_unavailable", source.ENTRY),))
    matches = [c for c in contracts if c.scenario_id == "group-buy-market.lock-order.m1a"]
    if len(matches) != 1:
        return LockOrderPreparation(gaps=(_gap("lock_order_missing_or_ambiguous", source.ENTRY),))
    (contract,) = matches
    if scenario_id is not None and scenario_id != contract.scenario_id:
        return LockOrderPreparation(gaps=(_gap("scenario_out_of_scope", source.ENTRY),))
    if (
        not (contract.legal_inputs and contract.assertions and contract.required_dependencies)
        or contract.needs_evidence
    ):
        return LockOrderPreparation(gaps=(_gap("scenario_evidence_incomplete", source.ENTRY),))

    gaps = [gap for gap in file_gaps if gap.path in project.FOCUS]
    gaps.extend(_gap("snapshot_file_unlisted", path) for path in project.FOCUS if path not in refs)
    source_refs = tuple(refs[path] for path in project.FOCUS if path in verified)
    if gaps:
        return LockOrderPreparation(source_refs=source_refs, gaps=_sorted_gaps(gaps))

    checks = adapter.verify_targets(root)
    gaps.extend(_gap(check.code, check.path) for check in checks if check.code is not None)
    # Conservative lexical gate for the one audited route, not a Spring resolver.
    verb, _, endpoint = contract.entry.partition(" ")
    if verb != "POST" or not endpoint.startswith("/"):
        return LockOrderPreparation(
            source_refs=source_refs, gaps=(_gap("invalid_lock_entry", source.ENTRY),)
        )
    base, _, route = endpoint.rpartition("/")
    controller = verified[source.ENTRY]
    for annotation in (
        f'@RequestMapping("{base}/")',
        f'@RequestMapping(value = "{route}", method = RequestMethod.POST)',
    ):
        if sum(line.strip() == annotation.encode() for line in controller.splitlines()) != 1:
            gaps.append(_gap("lock_order_route_missing_or_ambiguous", source.ENTRY))
            break
    # The business catalog also fixes the repository lookup. Require a single
    # declaration, not a same-named call or the first match in arbitrary files.
    repo = verified[source.REPO]
    for symbol in (
        project.FOCUS[source.REPO],
        project.FOCUS[source.ENTRY],
        project.FOCUS[source.LOCK].partition(".")[2],
    ):
        declaration = rb"(?m)^[ \t]*public[ \t]+[\w.<>]+[ \t]+" + re.escape(symbol.encode())
        if len(re.findall(declaration, repo)) != 1:
            gaps.append(_gap("repository_method_missing_or_ambiguous", source.REPO))
            break
    mapper = None
    try:
        xml = verified[source.XML].decode("utf-8-sig")
        # A stock MyBatis DOCTYPE is fine: ElementTree does not load external DTDs.
        if re.search(r"<!ENTITY|<!DOCTYPE[^>]*\[", xml, re.IGNORECASE):
            raise RunError("mapper_entities_unsupported")
        mapper = source.mapper(xml)
        if not ElementTree.fromstring(xml).get("namespace"):
            raise RunError("mapper_namespace_missing")
        if mapper.dynamic:
            raise RunError("dynamic_mapper")
        if not re.search(rb"\." + re.escape(mapper.sql_id.encode()) + rb"\s*\(", repo):
            gaps.append(_gap("mapper_call_unverified", source.REPO))
    except (UnicodeError, RunError) as exc:
        code = str(exc) if isinstance(exc, RunError) else "invalid_mapper"
        gaps.append(
            _gap(
                "mapper_statement_missing_or_ambiguous" if code == "missing_mapper" else code,
                source.XML,
            )
        )
    if gaps:
        return LockOrderPreparation(
            source_refs=source_refs, target_checks=checks, gaps=_sorted_gaps(gaps)
        )

    # A text anchor and a mapper declaration do not resolve a call, prove a
    # held lock/transaction, or establish any outcome from the recipe.
    gaps = [
        _gap("structural_bindings_unverified", source.REPO),
        _gap("lock_and_transaction_scope_unobserved", source.LOCK),
        _gap("fixture_and_trial_unverified", fixtures.SCHEMA),
    ]
    fixture_ref = refs.get(fixtures.SCHEMA)
    if fixture_ref is None:
        gaps.append(_gap("fixture_source_unlisted", fixtures.SCHEMA))
    else:
        try:
            _read(root, fixture_ref)
            if adapter.fixture_digest(root) != contract.fixture_digest:
                raise RunError("fixture_digest_unapproved")
        except RunError as exc:
            return LockOrderPreparation(
                source_refs=source_refs,
                target_checks=checks,
                gaps=(_gap(str(exc), fixtures.SCHEMA),),
            )
    return LockOrderPreparation(
        contract, source_refs, checks, mapper, fixture_ref, _sorted_gaps(gaps)
    )


def prepare_market_analysis(
    suite: ModuleInventory,
    snapshot_root: Path,
    snapshot: SnapshotIdentity,
    manifest: bytes,
    *,
    unit_id: str = MARKET,
    scenario_id: str | None = None,
) -> MarketAnalysisPreparation:
    """Plan the declared market modules; corroborate discovery on the frozen copy."""
    manifest_sha = snapshot.manifest_sha256

    def blocked(*issues: InventoryGap) -> MarketAnalysisPreparation:
        return MarketAnalysisPreparation(
            manifest_sha,
            gaps=_sorted_gaps(list(issues)),
            lock_order=LockOrderPreparation(gaps=(_gap("module_scope_blocked", unit_id=unit_id),)),
        )

    if unit_id != MARKET:
        return blocked(_gap("unit_out_of_scope", unit_id=unit_id))
    selected = tuple(unit for unit in suite.units if unit.unit_id == unit_id)
    suite_gaps = [gap for gap in suite.gaps if gap.unit_id in (None, unit_id)]
    if len(selected) != 1:
        code = "market_unit_missing" if not selected else "ambiguous_market_unit"
        return blocked(*suite_gaps, _gap(code))
    (market,) = selected
    if market.kind != "maven_service" or suite_gaps or not market.module_inventory:
        return blocked(*suite_gaps, _gap("market_inventory_incomplete"))
    if len(market.module_inventory) > full_module_budget().max_modules:
        return blocked(_gap("module_budget_exceeded"))

    try:
        refs = _files(snapshot, manifest)
    except RunError as exc:
        return blocked(_gap(str(exc), _MANIFEST))
    try:
        root = snapshot_root.absolute()
        if root.drive.startswith("\\\\") or any(
            p.is_symlink() or p.is_junction() for p in (root, *root.parents)
        ):
            raise RunError("snapshot_root_out_of_scope")
        root = project.native(root)
        if _POM not in refs:
            return blocked(_gap("snapshot_file_unlisted"))
        pom = _parse_pom(_read(root, refs[_POM]))
        if [(n.text or "").strip() for n in pom.findall("{*}artifactId")] != [MARKET]:
            return blocked(_gap("market_artifact_missing_or_ambiguous"))
        declared = {(row.path, row.build_file) for row in market.module_inventory}
        # Do not let a different snapshot send the generic scanner into unrelated modules.
        names = [(n.text or "").strip() for n in pom.findall("{*}modules/{*}module")]
        if len(names) > full_module_budget().max_modules:
            return blocked(_gap("module_budget_exceeded"))
        if any(not name.startswith(f"{MARKET}-") or "/" in name for name in names):
            return blocked(_gap("module_out_of_scope"))
        if set(names) != {name for name, _ in declared}:
            return blocked(_gap("market_reactor_mismatch"))
        if len({path.casefold() for path in names}) != len(names):
            return blocked(_gap("ambiguous_module_path"))
    except RunError as exc:
        return blocked(_gap(str(exc)))
    except OSError:
        return blocked(_gap("snapshot_root_unreadable"))

    reactor = GenericMavenAdapter().inventory(root)
    gaps = [gap for gap in reactor.gaps if gap.code != "dynamic_analysis_unsupported"]
    if len(reactor.units) != 1 or reactor.units[0].unit_id != MARKET:
        return blocked(*gaps, _gap("snapshot_market_reactor_missing"))
    (unit,) = reactor.units
    if len(unit.module_inventory) > full_module_budget().max_modules:
        return blocked(*gaps, _gap("module_budget_exceeded"))
    if any(gap.code not in _ADVISORY_MAVEN for gap in gaps):
        return blocked(*gaps)

    modules = sorted(unit.module_inventory, key=lambda row: row.path)
    if {(row.path, row.build_file) for row in modules} != declared:
        return blocked(*gaps, _gap("market_reactor_mismatch"))
    entrypoint = unit.entrypoint
    if entrypoint is None or (unit.startup_module, entrypoint) != (
        market.startup_module,
        market.entrypoint,
    ):
        return blocked(*gaps, _gap("market_startup_unverified", entrypoint or _POM))

    by_module: dict[str, list[ArtifactRef]] = {row.path: [] for row in modules}
    focus: dict[str, bytes] = {}
    for path, ref in refs.items():
        if path in (_POM, fixtures.SCHEMA):
            continue
        module = path.partition("/")[0]
        if module in by_module and path != module:
            try:
                data = _read(root, ref)
                if path in project.FOCUS:
                    focus[path] = data
                by_module[module].append(ref)
            except RunError as exc:
                gaps.append(_gap(str(exc), path))
        else:
            gaps.append(_gap("file_outside_module_scope", path))
    verified = {ref.path: ref for group in by_module.values() for ref in group}
    for path in (*[row.build_file for row in modules], entrypoint):
        if path not in verified:
            if path not in refs:
                gaps.append(_gap("snapshot_file_unlisted", path))
            return blocked(*gaps)
    for module, files in by_module.items():
        if not any(ref.path.endswith(".java") for ref in files):
            gaps.append(_gap("module_java_source_unavailable", module))
    tasks = tuple(
        ModuleTask(
            f"full-module:{MARKET}:{row.path}",
            row.model_copy(update={"source_ref": refs[row.build_file]}),
            tuple(by_module[row.path]),
        )
        for row in modules
    )
    recipe = (
        _lock_order(root, refs, focus, gaps, scenario_id)
        if market.dynamic_supported
        else LockOrderPreparation(gaps=(_gap("market_scenario_unsupported", source.ENTRY),))
    )
    return MarketAnalysisPreparation(
        manifest_sha,
        tasks,
        refs[_POM],
        refs[entrypoint],
        _sorted_gaps(gaps),
        recipe,
    )
