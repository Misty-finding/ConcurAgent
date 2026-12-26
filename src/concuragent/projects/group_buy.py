"""Adapt the existing GroupBuy business harness for the single-entry workflow."""

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Literal, cast
from uuid import uuid4

from concuragent.contracts.profiles import jdk17_bytecode8_profile, preflight_jdk
from concuragent.contracts.run import RunError
from concuragent.contracts.tools import ReadError
from concuragent.contracts.workflow import (
    ArtifactRef,
    EnvironmentPlan,
    ScenarioContract,
    WorkflowModel,
)
from concuragent.domains.concurrency.business import fixtures, maven, oracle, source, trial
from concuragent.domains.concurrency.business.contract import Business
from concuragent.infra.profiles import Project
from concuragent.memory.experience import ProfileMemory
from concuragent.policy.paths import resolve_source
from concuragent.storage.artifacts import digest
from concuragent.workspace.copy import materialize

from ._inventory import MARKET, UNITS, inventory_suite
from .adapter import (
    AdapterManifest,
    BuildBundle,
    BuildOutcome,
    ModuleInventory,
    ResolvedAnalysisUnit,
    TrialMode,
)

_ROOT = Path(__file__).resolve().parents[3]
_JDK = jdk17_bytecode8_profile()
_IMAGE_TAG = "concuragent-maven:17"
_ENDPOINT = cast(str, Business.model_fields["endpoint"].default)
_DCC_COUNT = 5
# Matches maven.overlay exactly; the legacy helper only exposes the mutating operation.
_DCC = re.compile(r'@DCCValue\("\w+:([^"\\]+)"\)\s+(private (?:volatile )?String \w+)(?: = ",")?;')
# The audited sources use this declaration and put the closing brace at its indent.
# This bounds the offline check; the JavaParser catalog remains authoritative.
_LOCK_METHOD = re.compile(
    rb"^(?P<indent>[ \t]*)public[ \t]+[^\r\n(){}]+?[ \t]+lockMarketPayOrder\s*"
    rb"\([^(){};]*\)(?:\s+throws\s+[^{};]+)?\s*\{[ \t]*\r?$"
    rb"(?P<body>.*?)^(?P=indent)\}[ \t]*\r?$",
    re.MULTILINE | re.DOTALL,
)
_FIXTURE_SQL = ("compat-v1.sql", "seed-v1.sql")
_HEALTHCHECKS = (
    "mysql: primary plus replica connection/applier ON and replica read_only=1",
    "redis: three masters, cluster_state=ok, 16384 assigned slots",
    "rabbitmq: three running cluster nodes",
)


class DriftCheck(WorkflowModel):
    path: str
    target: str
    expected_matches: int
    matches: int | None = None
    lines: tuple[int, ...] = ()
    state: Literal["ok", "drift", "missing", "unreadable"]
    code: Literal["dcc_drift", "probe_drift"] | None = None


def _target_lines(data: bytes, target: str) -> tuple[int, ...]:
    methods = list(_LOCK_METHOD.finditer(data))
    if len(methods) != 1:
        return ()
    method = methods[0]
    first_line = data.count(b"\n", 0, method.start("body")) + 1
    needle = target.encode()
    return tuple(
        index
        for index, line in enumerate(method["body"].splitlines(), first_line)
        if line.strip() == needle
    )


def _check(
    root: Path,
    path: str,
    target: str,
    expected: int,
    code: Literal["dcc_drift", "probe_drift"],
) -> DriftCheck:
    result = DriftCheck(path=path, target=target, expected_matches=expected, state="ok")
    try:
        file = resolve_source(root, path)
        if code == "dcc_drift":
            count = len(_DCC.findall(file.read_text(encoding="utf-8")))
            lines: tuple[int, ...] = ()
        else:
            lines = _target_lines(file.read_bytes(), target)
            count = len(lines)
    except FileNotFoundError:
        return result.model_copy(update={"state": "missing", "code": code})
    except (OSError, UnicodeError, ReadError):
        return result.model_copy(update={"state": "unreadable", "code": code})
    result = result.model_copy(update={"matches": count, "lines": lines})
    return (
        result if count == expected else result.model_copy(update={"state": "drift", "code": code})
    )


def _artifact(path: Path, ref: str) -> ArtifactRef:
    return ArtifactRef(
        path=path.relative_to(_ROOT).as_posix(), sha256=digest(path.read_bytes()), ref=ref
    )


def _owner(owner: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{32}", owner):
        raise RunError("invalid_owner")
    return owner


class GroupBuySuiteAdapter:
    def __init__(
        self,
        *,
        builder: Callable[
            [str, Path, Path, str, ProfileMemory | None, str, TrialMode], maven.Bundle
        ] = maven.build,
        runner: Callable[
            [Path, Path, str, str, str, maven.Bundle, TrialMode, Callable[[str], None]],
            oracle.Observation,
        ] = trial.drive,
        cleaner: Callable[[str, Path, str], None] = trial.cleanup,
        cache: ProfileMemory | None = None,
    ) -> None:
        self._builder = builder
        self._runner = runner
        self._cleaner = cleaner
        self._cache = cache

    def manifest(self) -> AdapterManifest:
        return AdapterManifest(
            adapter_id="group-buy-suite",
            version="1.0.0",
            supported_units=UNITS,
            jdk_profile_id=_JDK.profile_id,
            image_tag=_IMAGE_TAG,
            class_major=_JDK.class_major,
            java8_runtime_evidence=_JDK.java8_runtime_evidence,
            hardcoded_constraints=(
                f"lock entry: POST {_ENDPOINT} ({source.ENTRY})",
                *(
                    f"TARGETS[{mark}]: {path}#lockMarketPayOrder: {target}"
                    for mark, path, target in maven.TARGETS
                ),
                f"{maven.DCC}: {_DCC_COUNT} DCC defaults required; otherwise dcc_drift",
                *(
                    f"overlay: {maven.BOOT}{name}"
                    for name in ("Application.java", "Drive.java", "config/RedisClientConfig.java")
                ),
                f"overlay: freeze defaults in {maven.DCC}",
            ),
        )

    def inventory(self, root: Path) -> ModuleInventory:
        return inventory_suite(root)

    def resolve_app(self, root: Path, unit_id: str) -> ResolvedAnalysisUnit:
        if unit_id not in UNITS:
            raise RunError(f"unknown_unit: {unit_id}")
        for unit in self.inventory(root).units:
            if unit.unit_id == unit_id and unit.kind != "other":
                return unit
        raise RunError(f"unit_unavailable: {unit_id}")

    def scenario_catalog(self, unit_id: str) -> tuple[ScenarioContract, ...]:
        """Disabled units have inventory only (M4) and no dynamic scenarios."""
        if unit_id not in UNITS:
            raise RunError(f"unknown_unit: {unit_id}")
        if unit_id != MARKET:
            return ()
        project = Project.load(fixtures.PROJECT)
        return (
            ScenarioContract(
                scenario_id="group-buy-market.lock-order.m1a",
                entry=f"POST {_ENDPOINT}",
                legal_inputs=(_artifact(maven.ASSETS / "Drive.java", "lock-order.request"),),
                assertions=(
                    "Clean initial state: zero orders, teams and locks; background work disabled.",
                    "Serial: 2 HTTP 200/0000 responses, no probes. Parallel: 16 HTTP 200/0000 "
                    "responses, 16 entry hits on >=2 threads and 1-16 lock hits.",
                    "MySQL: one order, team and lock; Redis: stock 0 and reservation leader.",
                ),
                required_dependencies=tuple(
                    _artifact(fixtures.PROJECT, name) for name in project.services
                ),
                fixture_digest=self.fixture_digest(),
                cleanup_method="trial.cleanup: remove attempt containers and release its fixture lease "
                "(MySQL database/user, Redis prefix/ACL, RabbitMQ vhost/user).",
            ),
        )

    def prepare_environment(self, run_id: str, owner: str) -> EnvironmentPlan:
        if not run_id:
            raise RunError("missing_run_id")
        project = Project.load(fixtures.PROJECT)
        return EnvironmentPlan(
            profile=project.lab,
            namespace=project.namespace(run_id, _owner(owner)),
            healthchecks=_HEALTHCHECKS,
            effective_config_ref=_artifact(maven.ASSETS / "application.properties", "app.config"),
            fixture_digest=self.fixture_digest(),
            bootstrap_required=True,
        )

    def check_dcc_drift(self, source_root: Path) -> DriftCheck:
        return _check(source_root, maven.DCC, "DCCService.java", _DCC_COUNT, "dcc_drift")

    def verify_targets(self, source_root: Path) -> tuple[DriftCheck, ...]:
        """Check exact trimmed anchors in the audited method, before JavaParser validation."""
        return tuple(
            _check(source_root, path, target, 1, "probe_drift") for _, path, target in maven.TARGETS
        )

    def prepare_workspace(self, source_root: Path, work: Path) -> str:
        """Freeze a new work tree and apply the legacy overlay only to that copy."""
        snapshot = materialize(source_root, work, maven=True)
        for check in (self.check_dcc_drift(work), *self.verify_targets(work)):
            if check.code:
                raise RunError(check.code)
        self.fixture_digest(work)
        maven.overlay(work)
        return snapshot

    def instrument_parallel(
        self, work: Path, catalog_stage: Path, *, image_digest: str, owner: str
    ) -> tuple[maven.Anchor, ...]:
        """Use the legacy JavaParser catalog and instrument only the prepared work copy."""
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_digest):
            raise RunError("image_digest_unlocked")
        try:
            driver = resolve_source(work, maven.BOOT + "Drive.java")
            if driver.read_bytes() != (maven.ASSETS / "Drive.java").read_bytes():
                raise RunError("workspace_not_prepared")
        except (ReadError, OSError) as exc:
            raise RunError("workspace_not_prepared") from exc
        anchors = maven.index(image_digest, work, catalog_stage, _owner(owner))
        maven.instrument(work, anchors)
        return tuple(anchors)

    @staticmethod
    def class_major(class_bytes: bytes) -> int:
        if len(class_bytes) < 8 or not class_bytes.startswith(b"\xca\xfe\xba\xbe"):
            raise RunError("invalid_class_header")
        return int.from_bytes(class_bytes[6:8], "big")

    @staticmethod
    def fixture_digest(work: Path | None = None) -> str:
        """Fingerprint the approved DDL pin plus the exact normalized SQL overlays."""
        if work is not None:
            try:
                resolve_source(work, fixtures.SCHEMA)
                fixtures.fixture(work)
            except (OSError, ReadError, UnicodeError) as exc:
                raise RunError("fixture_unreadable") from exc
        recipe = (
            fixtures.DDL_HASH,
            *(
                digest((maven.ASSETS / name).read_text(encoding="utf-8").encode())
                for name in _FIXTURE_SQL
            ),
        )
        return digest(json.dumps(recipe).encode())

    @staticmethod
    def cache_key(
        *, image_digest: str, jdk_profile_id: str, class_major: int, fixture_digest: str
    ) -> str:
        """Salt the legacy cache key, which also hashes the work tree and trial mode."""
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_digest):
            raise RunError("image_digest_unlocked")
        if not re.fullmatch(r"[0-9a-f]{64}", fixture_digest):
            raise RunError("invalid_fixture_digest")
        if not jdk_profile_id or type(class_major) is not int or class_major <= 0:
            raise RunError("invalid_jdk_identity")
        return digest(
            json.dumps(
                ("group-buy-build-v1", image_digest, jdk_profile_id, class_major, fixture_digest)
            ).encode()
        )

    def build(
        self,
        work: Path,
        stage: Path,
        *,
        image: str,
        image_digest: str,
        observed_class_major: int,
        observed_jvm_flags: tuple[str, ...] = (),
        owner: str | None = None,
        mode: TrialMode = "serial",
    ) -> BuildOutcome:
        result = preflight_jdk(_JDK, observed_class_major, observed_jvm_flags, image_digest)
        reasons = result.reasons
        if image not in (_IMAGE_TAG, image_digest):
            reasons += ("build_image_mismatch",)
        bundle = None
        if not reasons:
            salt = self.cache_key(
                image_digest=image_digest,
                jdk_profile_id=_JDK.profile_id,
                class_major=observed_class_major,
                fixture_digest=self.fixture_digest(),
            )
            attempt = _owner(owner) if owner is not None else uuid4().hex
            built = self._builder(image_digest, work, stage, attempt, self._cache, salt, mode)
            bundle = BuildBundle(key=built.key, sha=built.sha, cached=built.cached)
        return BuildOutcome(
            status="blocked" if reasons else "ok",
            reasons=reasons,
            bundle=bundle,
            evidence_disclaimer=result.evidence_disclaimer,
            java8_runtime_evidence=result.java8_runtime_evidence,
        )

    def run_trial(
        self,
        work: Path,
        stage: Path,
        run_id: str,
        owner: str,
        image: str,
        bundle: BuildBundle,
        mode: TrialMode,
        phase: Callable[[str], None],
    ) -> oracle.Observation:
        legacy = maven.Bundle(key=bundle.key, sha=bundle.sha, cached=bundle.cached)
        return self._runner(work, stage, run_id, _owner(owner), image, legacy, mode, phase)

    def cleanup(self, run_id: str, job: Path, owner: str) -> None:
        self._cleaner(run_id, job, _owner(owner))
