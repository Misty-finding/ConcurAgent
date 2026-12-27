"""Read-only planning for the one browser-executable M1a analysis unit."""

import json
from asyncio import to_thread
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Final, Literal

from concuragent.app.project_inspection import _root as local_root
from concuragent.app.workflow_service import WORKFLOW_KIND, WorkflowConfig
from concuragent.contracts.profiles import jdk17_bytecode8_profile, preflight_jdk
from concuragent.contracts.run import RunError
from concuragent.contracts.tools import ReadError
from concuragent.contracts.workflow import EnvironmentPlan, ScenarioContract, Sha256, WorkflowModel
from concuragent.domains.concurrency.business import fixtures, maven
from concuragent.infra import lab
from concuragent.projects._inventory import MARKET, _maven_unit
from concuragent.projects.adapter import InventoryGap, ResolvedAnalysisUnit
from concuragent.projects.group_buy import DriftCheck, GroupBuySuiteAdapter
from concuragent.storage.artifacts import digest
from concuragent.storage.workflow import WorkflowStore
from concuragent.workflow import M1aDeps
from concuragent.workflow.environment import EnvironmentReceipt
from concuragent.workspace.copy import materialize

_REPO = Path(__file__).resolve().parents[3]
_BOOTSTRAP_ENV = _REPO / ".concuragent" / "lab.env"
_JDK = jdk17_bytecode8_profile()
_ADAPTER = GroupBuySuiteAdapter()
START_ACTION: Final = "execute_m1a"


class Action(WorkflowModel):
    id: str
    impact: str
    evidence: tuple[str, ...]


class Environment(WorkflowModel):
    profile: str
    healthchecks: tuple[str, ...]
    effective_config_path: str
    effective_config_sha256: Sha256
    fixture_digest: Sha256
    bootstrap_required: bool


class WorkflowPlan(WorkflowModel):
    workflow: Literal["single-entry-m1a"] = WORKFLOW_KIND
    root: str
    unit: ResolvedAnalysisUnit
    source_fingerprint: Sha256
    output_scope_digest: Sha256
    image_id: str
    class_major: int
    jdk_profile_id: str
    runtime_inputs_digest: Sha256
    environment: Environment
    scenario: ScenarioContract
    instrumentation_checks: tuple[DriftCheck, ...]
    tasks: tuple[str, ...]
    approval_action: Literal["execute_m1a"] = START_ACTION
    actions: tuple[Action, ...]
    blockers: tuple[str, ...]


class PlanPreview(WorkflowModel):
    plan_digest: Sha256
    plan: WorkflowPlan


def canonical(value: object) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def plan_digest(plan: WorkflowPlan) -> str:
    return digest(canonical(plan.model_dump(mode="json")).encode())


def runtime_inputs(config: WorkflowConfig) -> str:
    # Hash the trusted inputs that the existing adapter/harness actually uses. Keep
    # JVM flags, lab.env and its credentials out of the browser and approval events.
    paths = (
        fixtures.PROJECT,
        _REPO / "infra/lab/compose.yaml",
        lab.LAB / "compose.yaml",
        _BOOTSTRAP_ENV,
        lab.ENV,
        *(
            maven.ASSETS / name
            for name in (
                "application.properties",
                "Application.java",
                "Drive.java",
                "RedisClientConfig.java",
                "Catalog.java",
                "compat-v1.sql",
                "seed-v1.sql",
            )
        ),
    )
    inputs: list[tuple[str, str | None]] = []
    for path in dict.fromkeys(paths):
        try:
            sha = digest(path.read_bytes())
        except FileNotFoundError:
            if path not in (lab.ENV, _BOOTSTRAP_ENV):
                raise
            sha = None  # Preview is also useful before the operator starts the lab.
        inputs.append((str(path), sha))
    return digest(
        canonical(
            (
                config.image_id,
                config.class_major,
                config.jvm_flags,
                fixtures.DDL_HASH,
                _JDK.model_dump(mode="json"),
                _ADAPTER.manifest().model_dump(mode="json"),
                inputs,
            )
        ).encode()
    )


def preview(root: Path, config: WorkflowConfig, *, home: Path, artifacts: Path) -> PlanPreview:
    """Read only the server's selected source and the fixed trusted recipe."""
    try:
        if local_root(root) != root:
            raise RunError("workflow_source_unavailable")
        source = root if root.name == MARKET else root / MARKET
        if not source.is_relative_to(root) or local_root(source) != source:
            raise RunError("workflow_source_unavailable")
        gaps: list[InventoryGap] = []
        unit = _maven_unit(source, MARKET, gaps)
        fingerprint = materialize(source, maven=True)
        trusted = runtime_inputs(config)
        (scenario,) = _ADAPTER.scenario_catalog(MARKET)
        env = _ADAPTER.prepare_environment("preview", "0" * 32)
        if trusted != runtime_inputs(config) or env.fixture_digest != scenario.fixture_digest:
            raise RunError("stale_plan")
        checks = (_ADAPTER.check_dcc_drift(source), *_ADAPTER.verify_targets(source))
        jdk = preflight_jdk(_JDK, config.class_major, config.jvm_flags, config.image_id)
        blockers = [
            *(gap.code for gap in gaps),
            *(c.code for c in checks if c.code is not None),
            *jdk.reasons,
        ]
        try:
            _ADAPTER.fixture_digest(source)
        except (RunError, OSError) as exc:
            blockers.append(str(exc) if isinstance(exc, RunError) else "fixture_unreadable")
    except (OSError, ValueError, ReadError) as exc:
        raise RunError("workflow_plan_unavailable") from exc
    except RunError as exc:
        if str(exc) in {"stale_plan", "workflow_source_unavailable"}:
            raise
        raise RunError("workflow_plan_unavailable") from exc

    plan = WorkflowPlan(
        root=str(root),
        unit=unit,
        source_fingerprint=fingerprint,
        output_scope_digest=digest(
            canonical((str(home.resolve()), str(artifacts.resolve()))).encode()
        ),
        image_id=config.image_id,
        class_major=config.class_major,
        jdk_profile_id=_JDK.profile_id,
        runtime_inputs_digest=trusted,
        scenario=scenario,
        environment=Environment(
            profile=env.profile,
            healthchecks=env.healthchecks,
            effective_config_path=env.effective_config_ref.path,
            effective_config_sha256=env.effective_config_ref.sha256,
            fixture_digest=env.fixture_digest,
            bootstrap_required=env.bootstrap_required,
        ),
        instrumentation_checks=checks,
        tasks=(
            "preflight",
            "environment",
            "serial_build",
            "serial_baseline",
            "instrumentation",
            "parallel_build",
            "parallel_trial",
            "cleanup",
            "report",
        ),
        actions=(
            Action(
                id="environment",
                impact="Bootstrap and check the operator-started local lab.",
                evidence=(env.effective_config_ref.path, "infra/lab/compose.yaml"),
            ),
            Action(
                id="fixture",
                impact="Initialize fixture SQL in a separate namespace per trial.",
                evidence=(fixtures.SCHEMA, "compat-v1.sql", "seed-v1.sql"),
            ),
            Action(
                id="instrumentation",
                impact="Apply the fixed overlay and add MARK probes to a copy.",
                evidence=tuple(dict.fromkeys(c.path for c in checks)),
            ),
            Action(
                id="execution",
                impact="Build offline, run the serial and parallel trials, then clean up.",
                evidence=(
                    unit.build_file or "pom.xml",
                    *(ref.path for ref in scenario.legal_inputs),
                ),
            ),
        ),
        blockers=tuple(dict.fromkeys(blockers)),
    )
    return PlanPreview(plan=plan, plan_digest=plan_digest(plan))


def freeze_source(plan: WorkflowPlan, destination: Path) -> Path:
    """Copy only the approved Maven inputs, then compare the bytes actually copied."""
    try:
        source = Path(plan.unit.root_path)
        if local_root(source) != source or destination.resolve() != destination:
            raise RunError("stale_plan")
        if materialize(source, destination, maven=True) != plan.source_fingerprint:
            raise RunError("stale_plan")
    except (OSError, ValueError, ReadError, RunError) as exc:
        raise RunError("stale_plan") from exc
    return destination


def checked_deps(plan: WorkflowPlan, config: WorkflowConfig, deps: M1aDeps) -> M1aDeps:
    """Recheck installed recipe inputs at the existing worker's dispatch boundaries."""

    def verify() -> None:
        try:
            current = runtime_inputs(config)
        except (OSError, ValueError) as exc:
            raise RunError("stale_plan") from exc
        if current != plan.runtime_inputs_digest:
            raise RunError("stale_plan")

    def guard[**P, T](call: Callable[P, T]) -> Callable[P, T]:
        def checked(*args: P.args, **kwargs: P.kwargs) -> T:
            verify()
            return call(*args, **kwargs)

        return checked

    async def bootstrap(
        env: EnvironmentPlan, store: WorkflowStore, run_id: str, task_id: str
    ) -> EnvironmentReceipt:
        await to_thread(verify)
        if (
            Environment(
                profile=env.profile,
                healthchecks=env.healthchecks,
                effective_config_path=env.effective_config_ref.path,
                effective_config_sha256=env.effective_config_ref.sha256,
                fixture_digest=env.fixture_digest,
                bootstrap_required=env.bootstrap_required,
            )
            != plan.environment
        ):
            raise RunError("stale_plan")
        return await deps.bootstrap(env, store, run_id, task_id)

    def prepare_workspace(source: Path, work: Path) -> str:
        verify()
        fingerprint = deps.prepare_workspace(source, work)
        if fingerprint != plan.source_fingerprint:
            raise RunError("stale_plan")
        return fingerprint

    return replace(
        deps,
        probe=guard(deps.probe),
        bootstrap=bootstrap,
        prepare_workspace=prepare_workspace,
        instrument=guard(deps.instrument),
        build=guard(deps.build),
        run_trial=guard(deps.run_trial),
        cleanup=guard(deps.cleanup),
    )
