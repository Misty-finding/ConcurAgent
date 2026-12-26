"""Pure budget and JDK profile validation used before any side effect."""

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, TypeAdapter, model_validator

from concuragent.contracts.workflow import BudgetStage, WorkflowModel

_DETERMINISTIC = frozenset(
    {
        BudgetStage.PREFLIGHT,
        BudgetStage.ENVIRONMENT,
        BudgetStage.BUILD,
        BudgetStage.RUN,
        BudgetStage.RAPID,
        BudgetStage.REPORT,
        BudgetStage.CLEANUP,
    }
)
_MODEL = frozenset(set(BudgetStage) - _DETERMINISTIC)
_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
_OLD_JVM_FLAGS = ("MaxPermSize", "PrintGCDateStamps")
type DegradeTarget = Literal["partial", "blocked"]
type Admission = DegradeTarget | Literal["allow", "blocked_needs_evidence"]


class StageBudget(WorkflowModel):
    stage: BudgetStage
    max_requests: int = Field(ge=0)
    max_tokens: int = Field(ge=0)
    wall_time_seconds: int = Field(gt=0)
    required_refs: tuple[str, ...] = ()
    degrade_target: DegradeTarget


class BudgetProfile(WorkflowModel):
    profile_id: str = Field(min_length=1)
    global_max_requests: int = Field(ge=0)
    global_max_tokens: int = Field(ge=0)
    max_turns: int = Field(ge=0)
    max_modules: int = Field(ge=1)
    allow_borrowing: bool = Field(default=False, json_schema_extra={"const": False})
    stages: tuple[StageBudget, ...]

    @model_validator(mode="after")
    def validate_budget(self) -> Self:
        if self.allow_borrowing is not False:
            raise ValueError("borrowing between stages is forbidden")
        by_stage = [item.stage for item in self.stages]
        if set(by_stage) != set(BudgetStage) or len(by_stage) != len(set(by_stage)):
            raise ValueError("stages must contain each BudgetStage exactly once")
        for item in self.stages:
            if item.stage in _DETERMINISTIC and (item.max_requests or item.max_tokens):
                raise ValueError(f"deterministic stage {item.stage.value} must have zero budget")
        requests = sum(item.max_requests for item in self.stages if item.stage in _MODEL)
        tokens = sum(item.max_tokens for item in self.stages if item.stage in _MODEL)
        if requests != self.global_max_requests:
            raise ValueError("global_max_requests must equal model stage sum")
        if tokens != self.global_max_tokens:
            raise ValueError("global_max_tokens must equal model stage sum")
        return self


def _stage(
    stage: BudgetStage,
    requests: int,
    tokens: int,
    wall_time: int,
    required_refs: tuple[str, ...],
    degrade: DegradeTarget,
) -> StageBudget:
    return StageBudget(
        stage=stage,
        max_requests=requests,
        max_tokens=tokens,
        wall_time_seconds=wall_time,
        required_refs=required_refs,
        degrade_target=degrade,
    )


def _budget_profile(
    profile_id: str,
    requests: int,
    tokens: int,
    turns: int,
    max_modules: int,
    model: tuple[tuple[int, int], ...],
) -> BudgetProfile:
    model_stages = (
        BudgetStage.STRUCTURE,
        BudgetStage.SCENARIO,
        BudgetStage.INSTRUMENTATION,
        BudgetStage.ANALYSIS,
        BudgetStage.REVIEW,
        BudgetStage.EXCEPTION_RESERVE,
    )
    required = {
        BudgetStage.STRUCTURE: ("snapshot",),
        BudgetStage.SCENARIO: ("module_inventory",),
        BudgetStage.INSTRUMENTATION: ("scenario_contract",),
        BudgetStage.ANALYSIS: ("trace_quality", "trial_results"),
        BudgetStage.REVIEW: ("candidate",),
        BudgetStage.EXCEPTION_RESERVE: ("exception_context",),
    }
    stages = [
        _stage(stage, 0, 0, 300, (), "blocked")
        for stage in (
            BudgetStage.PREFLIGHT,
            BudgetStage.ENVIRONMENT,
            BudgetStage.BUILD,
            BudgetStage.RUN,
            BudgetStage.RAPID,
            BudgetStage.REPORT,
            BudgetStage.CLEANUP,
        )
    ]
    stages.extend(
        _stage(stage, pair[0], pair[1], 600, required[stage], "partial")
        for stage, pair in zip(model_stages, model, strict=True)
    )
    return BudgetProfile(
        profile_id=profile_id,
        global_max_requests=requests,
        global_max_tokens=tokens,
        max_turns=turns,
        max_modules=max_modules,
        stages=tuple(stages),
    )


def single_entry_m1a_budget() -> BudgetProfile:
    return _budget_profile(
        "single-entry-m1a",
        12,
        40_000,
        12,
        1,
        ((2, 6000), (2, 6000), (2, 6000), (3, 12000), (2, 6000), (1, 4000)),
    )


def full_module_budget() -> BudgetProfile:
    return _budget_profile(
        "full-module",
        24,
        78_000,
        24,
        6,
        ((6, 18000), (4, 12000), (4, 12000), (5, 20000), (4, 12000), (1, 4000)),
    )


def _config_path(name: str) -> Path:
    return Path(__file__).resolve().parents[3] / "configs" / "workflow" / name


def _load_profiles[T: tuple[WorkflowModel, ...]](
    path: Path, adapter: TypeAdapter[T], expected: T
) -> T:
    actual = adapter.validate_json(path.read_text(encoding="utf-8"), strict=True)
    if actual != expected:
        raise ValueError(f"{path} differs from code constants")
    return actual


def load_budget_profiles(path: Path | None = None) -> tuple[BudgetProfile, BudgetProfile]:
    return _load_profiles(
        path or _config_path("budget-profiles.json"),
        TypeAdapter(tuple[BudgetProfile, BudgetProfile]),
        (single_entry_m1a_budget(), full_module_budget()),
    )


class JdkProfile(WorkflowModel):
    profile_id: str = Field(min_length=1)
    compile_jdk: int = Field(gt=0)
    target_bytecode: int = Field(gt=0)
    class_major: int = Field(gt=0)
    runtime_jdk: int = Field(gt=0)
    tool_jdk: int = Field(gt=0)
    rapid_jdk: str = Field(min_length=1)
    # Profile eligibility; evidence for an individual run belongs to its result.
    java8_runtime_evidence: bool
    unsupported_jvm_flags: tuple[str, ...] = ()
    image_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_jdk_matrix(self) -> Self:
        if self.target_bytecode < 8 or self.class_major != self.target_bytecode + 44:
            raise ValueError("class_major must match target_bytecode")
        if self.java8_runtime_evidence and self.runtime_jdk != 8:
            raise ValueError("java8_runtime_evidence requires runtime_jdk 8")
        return self


class JdkPreflightInput(WorkflowModel):
    observed_class_major: int | None
    observed_jvm_flags: tuple[str, ...] = ()
    image_digest: str | None = None


class JdkPreflightResult(WorkflowModel):
    status: Literal["ok", "blocked"]
    reasons: tuple[str, ...] = ()
    evidence_disclaimer: str
    java8_runtime_evidence: bool


class JdkCompatibilityRow(WorkflowModel):
    profile: JdkProfile
    java8_evidence_requirement: Literal["ineligible", "observed_jdk8_execution"]


def jdk17_bytecode8_profile() -> JdkProfile:
    return JdkProfile(
        profile_id="jdk17-bytecode8",
        compile_jdk=17,
        target_bytecode=8,
        class_major=52,
        runtime_jdk=17,
        tool_jdk=21,
        rapid_jdk="17/21",
        java8_runtime_evidence=False,
        unsupported_jvm_flags=_OLD_JVM_FLAGS,
    )


def jdk8_runtime_profile() -> JdkProfile:
    return JdkProfile(
        profile_id="jdk8-runtime",
        compile_jdk=8,
        target_bytecode=8,
        class_major=52,
        runtime_jdk=8,
        tool_jdk=21,
        rapid_jdk="17/21",
        java8_runtime_evidence=True,
        unsupported_jvm_flags=(),
    )


def compatibility_matrix() -> dict[str, JdkCompatibilityRow]:
    """Describe both profiles and the evidence required separately from static checks."""
    java17, java8 = jdk17_bytecode8_profile(), jdk8_runtime_profile()
    return {
        java17.profile_id: JdkCompatibilityRow(
            profile=java17, java8_evidence_requirement="ineligible"
        ),
        java8.profile_id: JdkCompatibilityRow(
            profile=java8, java8_evidence_requirement="observed_jdk8_execution"
        ),
    }


def load_jdk_profiles(path: Path | None = None) -> tuple[JdkProfile, JdkProfile]:
    return _load_profiles(
        path or _config_path("jdk-profiles.json"),
        TypeAdapter(tuple[JdkProfile, JdkProfile]),
        (jdk17_bytecode8_profile(), jdk8_runtime_profile()),
    )


def _exhausted(used: int, limit: int) -> bool:
    return used >= limit if limit else used > 0


def check_stage_admittance(
    profile: BudgetProfile,
    stage: BudgetStage,
    used_requests: int,
    used_tokens: int,
    present_refs: Iterable[str],
) -> Admission:
    """Check cumulative usage before another model request or a deterministic step."""
    if any(type(used) is not int or used < 0 for used in (used_requests, used_tokens)):
        raise ValueError("usage values must be nonnegative integers")
    budget = next(item for item in profile.stages if item.stage == stage)
    missing = set(budget.required_refs) - set(present_refs)
    if missing:
        return "blocked_needs_evidence"
    if stage in _MODEL and (budget.max_requests == 0 or budget.max_tokens == 0):
        return budget.degrade_target
    if _exhausted(used_requests, budget.max_requests) or _exhausted(used_tokens, budget.max_tokens):
        return budget.degrade_target
    return "allow"


def preflight_jdk(
    profile: JdkProfile,
    observed_class_major: int | None,
    observed_jvm_flags: Iterable[str],
    image_digest: str | None,
) -> JdkPreflightResult:
    reasons: list[str] = []
    if observed_class_major != profile.class_major:
        reasons.append(
            f"class_major_mismatch: expected {profile.class_major}, observed {observed_class_major}"
        )
    flags = {
        flag.strip().removeprefix("-XX:").lstrip("+-").partition("=")[0]
        for flag in observed_jvm_flags
    }
    reasons.extend(
        f"unsupported_jvm_flag: {name}" for name in profile.unsupported_jvm_flags if name in flags
    )
    if image_digest is None or _SHA256.fullmatch(image_digest) is None:
        reasons.append("image_digest_unlocked")
    elif profile.image_digest is not None and image_digest != profile.image_digest:
        reasons.append("image_digest_mismatch")
    return JdkPreflightResult(
        status="blocked" if reasons else "ok",
        reasons=tuple(reasons),
        evidence_disclaimer=(
            f"Bytecode {profile.target_bytecode} / runtime JDK {profile.runtime_jdk}: "
            "this preflight does not provide Java 8 runtime evidence."
        ),
        java8_runtime_evidence=False,
    )
