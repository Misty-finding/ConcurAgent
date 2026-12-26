"""Strict, serializable contracts for the M0 workflow hand-off points."""

import json
from enum import StrEnum
from typing import Annotated, Literal, Never, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator


class WorkflowStage(StrEnum):
    DRAFT = "draft"
    PLANNED = "planned"
    APPROVED = "approved"
    PREPARING = "preparing"
    READY = "ready"
    INSTRUMENTED = "instrumented"
    BUILT = "built"
    RUNNING = "running"
    COLLECTED = "collected"
    ANALYZED = "analyzed"
    REVIEWING = "reviewing"
    REPORTED = "reported"
    CLEANED = "cleaned"
    BLOCKED = "blocked"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INCONCLUSIVE = "inconclusive"
    BLOCKED_NEEDS_EVIDENCE = "blocked_needs_evidence"


class VerdictKind(StrEnum):
    CONFIRMED = "confirmed"
    NOT_REPRODUCED = "not_reproduced"
    INCONCLUSIVE = "inconclusive"
    PARTIAL = "partial"
    BLOCKED = "blocked"


class BudgetStage(StrEnum):
    PREFLIGHT = "preflight"
    ENVIRONMENT = "environment"
    BUILD = "build"
    RUN = "run"
    RAPID = "rapid"
    REPORT = "report"
    CLEANUP = "cleanup"
    STRUCTURE = "structure"
    SCENARIO = "scenario"
    INSTRUMENTATION = "instrumentation"
    ANALYSIS = "analysis"
    REVIEW = "review"
    EXCEPTION_RESERVE = "exception_reserve"


def _strict_version(value: object) -> object:
    if type(value) is not int:
        raise ValueError("schema_version must be an integer")
    return value


Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class WorkflowModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    schema_version: Annotated[Literal[1], BeforeValidator(_strict_version)] = 1


class ArtifactRef(WorkflowModel):
    """A content-addressed path plus the stable logical reference used in reports."""

    sha256: Sha256
    path: str = Field(min_length=1)
    ref: str = Field(min_length=1)


class SnapshotIdentity(WorkflowModel):
    snapshot_id: str = Field(min_length=1)
    source_root: str = Field(min_length=1)
    manifest_sha256: Sha256
    file_count: int = Field(ge=0)
    jdk_profile_id: str = Field(min_length=1)
    maven_version: str = Field(min_length=1)
    created_at: str = Field(min_length=1)


class ModuleInventory(WorkflowModel):
    module_id: str = Field(min_length=1)
    path: str = Field(min_length=1)
    build_file: str = Field(min_length=1)
    source_ref: ArtifactRef | None = None


class AnalysisUnit(WorkflowModel):
    unit_id: str = Field(min_length=1)
    kind: Literal["maven_service", "frontend_web", "other"]
    name: str = Field(min_length=1)
    root_path: str = Field(min_length=1)
    module_inventory: tuple[ModuleInventory, ...] = ()


class ScenarioContract(WorkflowModel):
    scenario_id: str = Field(min_length=1)
    entry: str = Field(min_length=1)
    legal_inputs: tuple[ArtifactRef, ...] = ()
    assertions: tuple[str, ...] = ()
    required_dependencies: tuple[ArtifactRef, ...] = ()
    fixture_digest: Sha256
    cleanup_method: str = Field(min_length=1)
    needs_evidence: tuple[str, ...] = ()


class EnvironmentPlan(WorkflowModel):
    profile: str = Field(min_length=1)
    namespace: str = Field(min_length=1)
    healthchecks: tuple[str, ...] = ()
    effective_config_ref: ArtifactRef
    fixture_digest: Sha256
    bootstrap_required: bool


class InstrumentationPlan(WorkflowModel):
    plan_hash: Sha256
    approval_hash: Sha256
    probes: tuple[str, ...] = ()
    anchors: tuple[ArtifactRef, ...] = ()
    locmap_ref: ArtifactRef


class TrialResult(WorkflowModel):
    trial_id: str = Field(min_length=1)
    mode: Literal["serial_baseline", "parallel_trial", "perturbed"]
    seed: int
    fixture_digest: Sha256
    artifact_refs: tuple[ArtifactRef, ...] = ()
    assertions_passed: bool
    status: Literal["passed", "failed", "inconclusive", "blocked", "cancelled"]


class TraceQuality(WorkflowModel):
    target_hit: bool
    event_count: int = Field(ge=0)
    complete: bool
    gaps: tuple[str, ...] = ()
    rapid_eligible: bool


class Candidate(WorkflowModel):
    candidate_id: str = Field(min_length=1)
    claim: str = Field(min_length=1)
    source_refs: tuple[ArtifactRef, ...] = ()
    evidence_refs: tuple[ArtifactRef, ...] = ()


class ReviewConclusion(WorkflowModel):
    review_id: str = Field(min_length=1)
    candidate_id: str = Field(min_length=1)
    review_session: str = Field(min_length=1)
    source_refs: tuple[ArtifactRef, ...] = ()
    verdict: Literal["supported", "excluded", "evidence_insufficient"]
    rationale: str = Field(min_length=1)

    @model_validator(mode="after")
    def require_source_for_conclusion(self) -> Self:
        if self.verdict != "evidence_insufficient" and not self.source_refs:
            raise ValueError("supported or excluded reviews require source_refs")
        return self


class BudgetSummary(WorkflowModel):
    profile_id: str = Field(min_length=1)
    requests_used: int = Field(ge=0)
    tokens_used: int = Field(ge=0)
    max_requests: int = Field(ge=0)
    max_tokens: int = Field(ge=0)


class WorkflowReport(WorkflowModel):
    snapshot_sha256: Sha256
    verdict: VerdictKind
    java8_runtime_evidence: bool
    units: tuple[AnalysisUnit, ...] = ()
    trials: tuple[TrialResult, ...] = ()
    candidates: tuple[Candidate, ...] = ()
    reviews: tuple[ReviewConclusion, ...] = ()
    cleanup_state: Literal["pending", "done", "failed", "unknown", "cleanup_pending"]
    gaps: tuple[str, ...] = ()
    budget_summary: BudgetSummary


def _reject_json_constant(value: str) -> Never:
    raise ValueError(f"refs contains an invalid JSON constant: {value}")


class WorkflowEventEnvelope(WorkflowModel):
    """Matches the columns of migration 012's workflow_events table."""

    run_id: str = Field(min_length=1)
    seq: int = Field(gt=0)
    ts: str = Field(min_length=1)
    stage: str
    task_id: str
    type: str
    status: str
    refs: str = Field(json_schema_extra={"contentMediaType": "application/json"})
    elapsed_ms: int = Field(ge=0)

    @field_validator("refs")
    @classmethod
    def validate_refs_json(cls, value: str) -> str:
        json.loads(value, parse_constant=_reject_json_constant)
        return value
