"""Frozen contracts for the booking duplicate-submit evidence protocol."""

from __future__ import annotations

from typing import Final, Literal

from pydantic import Field, model_validator

from concuragent.domains.concurrency.contracts import Contract

SCENARIO_ID: Final = "booking.duplicate_submit.once"
TARGET_CLAIM: Final = "同一申请重复提交，只受理一次"
LEGACY_CHECK_NAME: Final = (
    "100 repeated submissions accept exactly once; "
    "others are participation or rate-limit rejections"
)
EXPORT_FORMAT: Final = "concuragent.booking.evidence.v1"
TRUSTED_SOURCES: Final = frozenset({"approved_isolated_runner", "ci_isolated_booking_task"})
REQUIRED_ARTIFACT_ROLES: Final = frozenset({"raw_responses", "sql_snapshot", "redis_snapshot"})

ArtifactRole = Literal["raw_responses", "sql_snapshot", "redis_snapshot", "cleanup_log", "other"]
CleanupState = Literal["verified", "pending", "failed", "unknown"]
Completeness = Literal["historical_only", "complete", "incomplete", "invalid"]
ReviewStatus = Literal[
    "historical_record",
    "version_mismatch",
    "insufficient_evidence",
    "execution_failed",
    "violated",
    "satisfied",
]

BASE_LIMITATIONS: Final = (
    "仅针对单一业务契约：同一申请重复提交，只受理一次。",
    "不代表 JVM 数据竞争或区域原子性结论。",
    "不由模型判定通过，仅基于本地报告与可核验摘要。",
)


class ArtifactRef(Contract):
    name: str = Field(min_length=1, max_length=120)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    role: ArtifactRole


class AdmissionCounts(Contract):
    total: int = Field(ge=0)
    accepted: int = Field(ge=0)
    rejected_participation: int = Field(ge=0)
    rate_limited: int = Field(ge=0)
    other: int = Field(ge=0)

    @model_validator(mode="after")
    def _balanced(self) -> AdmissionCounts:
        counted = self.accepted + self.rejected_participation + self.rate_limited + self.other
        if counted != self.total:
            raise ValueError("admission_counts_mismatch")
        return self


class BusinessEffect(Contract):
    terminal_collected: bool
    team_count: int | None = Field(default=None, ge=0)
    occupied_groups: int | None = Field(default=None, ge=0)
    redis_participant_bound: bool | None = None
    redis_slot_occupancy: int | None = Field(default=None, ge=0)
    duplicate_sql_zero: bool | None = None


class TrustedBookingExport(Contract):
    schema_version: Literal[1] = 1
    format: Literal["concuragent.booking.evidence.v1"] = "concuragent.booking.evidence.v1"
    scenario_id: str = Field(min_length=1, max_length=120)
    task_id: str = Field(min_length=1, max_length=120)
    source_origin: str = Field(min_length=1, max_length=120)
    suite_version: str = Field(min_length=1, max_length=120)
    module: str = Field(min_length=1, max_length=120)
    project_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    snapshot_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    started_at: str = Field(min_length=1, max_length=64)
    finished_at: str = Field(min_length=1, max_length=64)
    execution_status: Literal["completed", "failed", "interrupted"]
    admission: AdmissionCounts
    effect: BusinessEffect
    cleanup: CleanupState
    artifacts: tuple[ArtifactRef, ...] = ()
    notes: tuple[str, ...] = ()


class BookingEvidenceReview(Contract):
    schema_version: Literal[1] = 1
    scenario_id: str = SCENARIO_ID
    target_claim: str = TARGET_CLAIM
    report_path: str
    report_sha256: str
    format_kind: Literal["legacy_boolean", "trusted_export", "invalid"]
    status: ReviewStatus
    admission_summary: str
    effect_summary: str
    completeness: Completeness
    cleanup_status: Literal["verified", "pending", "failed", "unknown", "missing"]
    source_verified: bool
    version_matched: bool
    legacy_passed: bool | None = None
    legacy_milliseconds: int | None = None
    gaps: tuple[str, ...]
    limitations: tuple[str, ...]
    artifacts: tuple[ArtifactRef, ...] = ()
    task_id: str | None = None
    suite_version: str | None = None
    snapshot_digest: str | None = None
    input_fingerprint: str | None = None
