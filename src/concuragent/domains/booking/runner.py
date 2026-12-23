"""Offline driver port and single-job lifecycle service for booking duplicate-submit tests.

The existing booking integration script (`tests/lab-integration.mjs`) runs a full 33-check
suite sharing schema/vhost state and has no standalone single-check entry. This adapter
therefore defines a bounded driver port for an approved isolated runner and keeps status at
``adapter_pending_verification`` until a real single-case receipt is verified.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Final, Literal, Protocol

from pydantic import Field

from concuragent.contracts.run import RunError
from concuragent.domains.booking.contracts import (
    SCENARIO_ID,
    TRUSTED_SOURCES,
    BookingEvidenceReview,
    CleanupState,
)
from concuragent.domains.booking.evidence import verify_booking_evidence
from concuragent.domains.concurrency.contracts import Contract
from concuragent.storage.artifacts import digest

ADAPTER_PENDING: Final = "adapter_pending_verification"
SINGLE_CHECK_GAP: Final = (
    "现有 tests/lab-integration.mjs 为整套 33 项集成脚本，不支持单独运行目标用例；"
    "未接入受审单项驱动前禁止回退执行整套或调用任意地址。"
)

DriverState = Literal["accepted", "running", "completed", "failed", "cancelled", "unknown"]


class BookingRunBudget(Contract):
    max_seconds: int = Field(ge=1, le=3600)
    max_requests: int = Field(ge=1, le=500)


class BookingRunRequest(Contract):
    schema_version: Literal[1] = 1
    request_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    project_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    snapshot_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    scenario_id: str = Field(min_length=1, max_length=120)
    env_id: str = Field(min_length=1, max_length=64)
    input_version: str = Field(min_length=1, max_length=64)
    cleanup_scope: str = Field(min_length=1, max_length=200)
    budget: BookingRunBudget


class BookingApproval(Contract):
    plan_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    approved_by: str = Field(min_length=1, max_length=120)
    approved_at: float = Field(ge=0)
    expires_at: float = Field(gt=0)


class DriverHandle(Contract):
    job_id: str = Field(min_length=1, max_length=128)
    request_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    state: DriverState


class DriverStatus(Contract):
    job_id: str = Field(min_length=1, max_length=128)
    state: DriverState
    detail: str = ""


class DriverResult(Contract):
    job_id: str = Field(min_length=1, max_length=128)
    raw_report: bytes
    report_path: str = Field(min_length=1, max_length=200)
    artifact_digests: dict[str, str] | None = None
    cleanup_state: CleanupState = "unknown"


class BookingRunRecord(Contract):
    schema_version: Literal[1] = 1
    run_id: str = Field(min_length=1, max_length=128)
    plan_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    project_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    snapshot_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    scenario_id: str
    env_id: str
    input_version: str
    cleanup_scope: str
    job_id: str = ""
    state: DriverState = "unknown"
    adapter_status: Literal["adapter_pending_verification"] = ADAPTER_PENDING
    cleanup_state: CleanupState = "unknown"
    review: BookingEvidenceReview | None = None
    last_error: str | None = None


class BookingDriver(Protocol):
    """Port implemented by a separately audited, isolated single-case booking runner."""

    def submit(self, request: BookingRunRequest) -> DriverHandle: ...
    def status(self, job_id: str) -> DriverStatus: ...
    def collect(self, job_id: str) -> DriverResult: ...
    def cancel(self, job_id: str) -> DriverStatus: ...


def plan_booking_run(
    *,
    project_id: str,
    snapshot_digest: str,
    env_id: str,
    input_version: str,
    cleanup_scope: str,
    budget: BookingRunBudget,
    scenario_id: str = SCENARIO_ID,
) -> tuple[BookingRunRequest, str]:
    """Create a deterministic booking run request and its frozen plan digest."""
    if scenario_id != SCENARIO_ID:
        raise RunError("unsupported_scenario")
    material = json.dumps(
        {
            "project_id": project_id,
            "snapshot_digest": snapshot_digest,
            "scenario_id": scenario_id,
            "env_id": env_id,
            "input_version": input_version,
            "cleanup_scope": cleanup_scope,
            "budget": budget.model_dump(mode="json"),
        },
        sort_keys=True,
        ensure_ascii=False,
    ).encode("utf-8")
    plan_hash = digest(material)
    request_id = digest(f"booking-req:{plan_hash}".encode("ascii"))
    request = BookingRunRequest(
        request_id=request_id,
        project_id=project_id,
        snapshot_digest=snapshot_digest,
        scenario_id=scenario_id,
        env_id=env_id,
        input_version=input_version,
        cleanup_scope=cleanup_scope,
        budget=budget,
    )
    return request, plan_hash


def _digest_for_request(request: BookingRunRequest) -> str:
    _, plan_hash = plan_booking_run(
        project_id=request.project_id,
        snapshot_digest=request.snapshot_digest,
        env_id=request.env_id,
        input_version=request.input_version,
        cleanup_scope=request.cleanup_scope,
        budget=request.budget,
        scenario_id=request.scenario_id,
    )
    return plan_hash


def _apply_driver_cleanup(
    review: BookingEvidenceReview, cleanup_state: CleanupState
) -> BookingEvidenceReview:
    if cleanup_state == "verified":
        return review
    note = f"驱动返回资源清理未核实：{cleanup_state}"
    status = "insufficient_evidence" if review.status == "satisfied" else review.status
    gaps = review.gaps if note in review.gaps else (*review.gaps, note)
    return review.model_copy(
        update={
            "status": status,
            "completeness": "incomplete",
            "cleanup_status": cleanup_state,
            "gaps": gaps,
        }
    )


class BookingRunnerService:
    """Bounded orchestration for one registered booking scenario per run."""

    def __init__(
        self,
        *,
        driver: BookingDriver | None = None,
        allowed_envs: frozenset[str] = frozenset(),
        trusted_sources: frozenset[str] = TRUSTED_SOURCES,
        state_path: Path | None = None,
    ) -> None:
        self.driver = driver
        self.allowed_envs = allowed_envs
        self.trusted_sources = trusted_sources
        self.state_path = state_path
        self._records: dict[str, BookingRunRecord] = {}
        self._by_request: dict[str, str] = {}
        if state_path is not None and state_path.exists():
            self._load()

    def _load(self) -> None:
        assert self.state_path is not None
        raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        for entry in raw.get("records", []):
            record = BookingRunRecord.model_validate(entry)
            self._records[record.run_id] = record
            self._by_request[record.request_id] = record.run_id

    def _save(self) -> None:
        if self.state_path is None:
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"records": [r.model_dump(mode="json") for r in self._records.values()]},
            ensure_ascii=False,
            indent=2,
        )
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, self.state_path)

    def get(self, run_id: str) -> BookingRunRecord:
        record = self._records.get(run_id)
        if record is None:
            raise RunError("unknown_booking_run")
        return record

    def submit(
        self,
        run_id: str,
        request: BookingRunRequest,
        plan_digest: str,
        approval: BookingApproval | None,
        *,
        now: float,
    ) -> BookingRunRecord:
        if request.scenario_id != SCENARIO_ID:
            raise RunError("unsupported_scenario")
        if self.driver is None:
            raise RunError("booking_driver_unavailable")
        if request.env_id not in self.allowed_envs:
            raise RunError("unregistered_environment")
        if _digest_for_request(request) != plan_digest:
            raise RunError("plan_mismatch")
        if approval is None:
            raise RunError("approval_required")
        if approval.plan_digest != plan_digest or approval.request_id != request.request_id:
            raise RunError("approval_mismatch")
        if now >= approval.expires_at:
            raise RunError("approval_expired")

        if existing_run := self._by_request.get(request.request_id):
            return self._records[existing_run]
        if existing := self._records.get(run_id):
            if existing.plan_digest != plan_digest:
                raise RunError("run_already_has_job")
            return existing

        try:
            handle = self.driver.submit(request)
        except Exception as exc:
            record = BookingRunRecord(
                run_id=run_id,
                plan_digest=plan_digest,
                request_id=request.request_id,
                project_id=request.project_id,
                snapshot_digest=request.snapshot_digest,
                scenario_id=request.scenario_id,
                env_id=request.env_id,
                input_version=request.input_version,
                cleanup_scope=request.cleanup_scope,
                state="unknown",
                last_error=f"submit_outcome_unknown:{type(exc).__name__}",
            )
        else:
            record = BookingRunRecord(
                run_id=run_id,
                plan_digest=plan_digest,
                request_id=request.request_id,
                project_id=request.project_id,
                snapshot_digest=request.snapshot_digest,
                scenario_id=request.scenario_id,
                env_id=request.env_id,
                input_version=request.input_version,
                cleanup_scope=request.cleanup_scope,
                job_id=handle.job_id,
                state=handle.state,
            )
        self._records[run_id] = record
        self._by_request[request.request_id] = run_id
        self._save()
        return record

    def reconcile(self, run_id: str) -> BookingRunRecord:
        record = self.get(run_id)
        if not record.job_id:
            return record
        if self.driver is None:
            raise RunError("booking_driver_unavailable")
        try:
            status = self.driver.status(record.job_id)
        except Exception as exc:
            updated = record.model_copy(
                update={
                    "state": "unknown",
                    "last_error": f"status_unavailable:{type(exc).__name__}",
                }
            )
            self._records[run_id] = updated
            self._save()
            return updated

        updated = record.model_copy(
            update={"state": status.state, "last_error": status.detail or None}
        )
        if status.state == "completed":
            try:
                result = self.driver.collect(record.job_id)
                review = verify_booking_evidence(
                    result.raw_report,
                    report_path=result.report_path,
                    expected_project_id=record.project_id,
                    expected_snapshot=record.snapshot_digest,
                    trusted_sources=self.trusted_sources,
                    verified_artifact_digests=result.artifact_digests,
                )
                review = _apply_driver_cleanup(review, result.cleanup_state)
                updated = updated.model_copy(
                    update={
                        "cleanup_state": result.cleanup_state,
                        "review": review,
                        "last_error": None,
                    }
                )
            except Exception as exc:
                updated = updated.model_copy(
                    update={"last_error": f"collect_failed:{type(exc).__name__}"}
                )
        self._records[run_id] = updated
        self._save()
        return updated

    def cancel(self, run_id: str) -> BookingRunRecord:
        record = self.get(run_id)
        if not record.job_id:
            return record
        if self.driver is None:
            raise RunError("booking_driver_unavailable")
        status = self.driver.cancel(record.job_id)
        updated = record.model_copy(
            update={"state": status.state, "last_error": status.detail or None}
        )
        self._records[run_id] = updated
        self._save()
        return updated
