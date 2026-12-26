"""Project discovery and execution seams for the workflow runner."""

from collections.abc import Callable
from pathlib import Path
from typing import Literal, Protocol

from pydantic import Field

from concuragent.contracts.profiles import JdkPreflightResult
from concuragent.contracts.workflow import (
    AnalysisUnit,
    EnvironmentPlan,
    ScenarioContract,
    Sha256,
    WorkflowModel,
)

type TrialMode = Literal["serial", "parallel"]


class AdapterManifest(WorkflowModel):
    adapter_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    supported_units: tuple[str, ...]
    jdk_profile_id: str = Field(min_length=1)
    image_tag: str = Field(min_length=1)
    class_major: int = Field(gt=0)
    java8_runtime_evidence: bool
    hardcoded_constraints: tuple[str, ...]


class ResolvedAnalysisUnit(AnalysisUnit):
    """Discovery details; build and entry paths are relative to root_path."""

    build_file: str | None = None
    startup_module: str | None = None
    entrypoint: str | None = None
    technologies: tuple[tuple[str, str], ...] = ()
    dynamic_supported: bool = False
    note: str = ""


class InventoryGap(WorkflowModel):
    code: str
    path: str
    unit_id: str | None = None


class ModuleInventory(WorkflowModel):
    """Suite inventory; each unit retains the workflow's per-module rows."""

    units: tuple[ResolvedAnalysisUnit, ...] = ()
    gaps: tuple[InventoryGap, ...] = ()


class BuildBundle(WorkflowModel):
    key: Sha256
    sha: Sha256
    cached: bool = False


class BuildOutcome(JdkPreflightResult):
    """A successful preflight makes the delegated build receipt available."""

    bundle: BuildBundle | None = None


class ProjectAdapter[ObservationT](Protocol):
    def manifest(self) -> AdapterManifest: ...

    def inventory(self, root: Path) -> ModuleInventory: ...

    def resolve_app(self, root: Path, unit_id: str) -> AnalysisUnit: ...

    def scenario_catalog(self, unit_id: str) -> tuple[ScenarioContract, ...]: ...

    def prepare_environment(self, run_id: str, owner: str) -> EnvironmentPlan: ...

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
    ) -> JdkPreflightResult: ...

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
    ) -> ObservationT: ...

    def cleanup(self, run_id: str, job: Path, owner: str) -> None: ...
