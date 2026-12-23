"""Integration tests for the U4c offline booking runner port using a counting stub."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from concuragent.contracts.run import RunError
from concuragent.domains.booking.contracts import EXPORT_FORMAT, SCENARIO_ID, CleanupState
from concuragent.domains.booking.runner import (
    ADAPTER_PENDING,
    BookingApproval,
    BookingRunBudget,
    BookingRunnerService,
    BookingRunRequest,
    DriverHandle,
    DriverResult,
    DriverState,
    DriverStatus,
    plan_booking_run,
)
from concuragent.reports.booking import render_booking_run
from concuragent.storage.artifacts import digest

PROJECT = digest(b"booking-project")
SNAPSHOT = digest(b"booking-snapshot-v1")
OTHER_SNAPSHOT = digest(b"booking-snapshot-v2")
INPUT_FP = digest(b"booking-input-v1")
ENV_ID = "isolated-booking-stub"


def _make_raw_export(
    *,
    snapshot: str = SNAPSHOT,
    cleanup: CleanupState = "verified",
    terminal_collected: bool = True,
) -> tuple[bytes, dict[str, str]]:
    blob = b'{"synthetic":true}'
    sha = digest(blob)
    payload: dict[str, Any] = {
        "schema_version": 1,
        "format": EXPORT_FORMAT,
        "scenario_id": SCENARIO_ID,
        "task_id": "stub-job-1",
        "source_origin": "approved_isolated_runner",
        "suite_version": "booking-stub@v1",
        "module": "server/lab-app",
        "project_id": PROJECT,
        "snapshot_digest": snapshot,
        "input_fingerprint": INPUT_FP,
        "started_at": "2026-12-23T12:00:00Z",
        "finished_at": "2026-12-23T12:00:04Z",
        "execution_status": "completed",
        "admission": {
            "total": 100,
            "accepted": 1,
            "rejected_participation": 90,
            "rate_limited": 9,
            "other": 0,
        },
        "effect": {
            "terminal_collected": terminal_collected,
            "team_count": 1 if terminal_collected else None,
            "occupied_groups": 1 if terminal_collected else None,
            "redis_participant_bound": True if terminal_collected else None,
            "redis_slot_occupancy": 1 if terminal_collected else None,
            "duplicate_sql_zero": True if terminal_collected else None,
        },
        "cleanup": cleanup,
        "artifacts": [
            {"name": "r.json", "role": "raw_responses", "sha256": sha},
            {"name": "s.json", "role": "sql_snapshot", "sha256": sha},
            {"name": "d.json", "role": "redis_snapshot", "sha256": sha},
        ],
    }
    return json.dumps(payload).encode("utf-8"), {"r.json": sha, "s.json": sha, "d.json": sha}


@dataclass
class CountingStubDriver:
    submit_count: int = 0
    cancel_count: int = 0
    state: DriverState = "running"
    fail_submit: bool = False
    fail_status: bool = False
    fail_collect: bool = False
    result_snapshot: str = SNAPSHOT
    driver_cleanup: CleanupState = "verified"
    terminal_collected: bool = True
    seen: list[str] = field(default_factory=list)

    def submit(self, request: BookingRunRequest) -> DriverHandle:
        self.submit_count += 1
        self.seen.append(request.request_id)
        if self.fail_submit:
            raise TimeoutError("connection dropped")
        return DriverHandle(
            job_id=f"job-{self.submit_count}", request_id=request.request_id, state="accepted"
        )

    def status(self, job_id: str) -> DriverStatus:
        if self.fail_status:
            raise ConnectionError("network down")
        return DriverStatus(job_id=job_id, state=self.state)

    def collect(self, job_id: str) -> DriverResult:
        if self.fail_collect:
            raise RuntimeError("missing output")
        raw, digests = _make_raw_export(
            snapshot=self.result_snapshot,
            cleanup=self.driver_cleanup,
            terminal_collected=self.terminal_collected,
        )
        return DriverResult(
            job_id=job_id,
            raw_report=raw,
            report_path="tests/evidence/stub-export.json",
            artifact_digests=digests,
            cleanup_state=self.driver_cleanup,
        )

    def cancel(self, job_id: str) -> DriverStatus:
        self.cancel_count += 1
        self.state = "cancelled"
        return DriverStatus(job_id=job_id, state="cancelled", detail="cancelled_by_user")


def _plan() -> tuple[BookingRunRequest, str, BookingApproval]:
    req, plan_hash = plan_booking_run(
        project_id=PROJECT,
        snapshot_digest=SNAPSHOT,
        env_id=ENV_ID,
        input_version="v1",
        cleanup_scope="isolated-schema-and-vhost",
        budget=BookingRunBudget(max_seconds=120, max_requests=100),
    )
    approval = BookingApproval(
        plan_digest=plan_hash,
        request_id=req.request_id,
        approved_by="tester",
        approved_at=100.0,
        expires_at=500.0,
    )
    return req, plan_hash, approval


def test_guards_no_driver_env_scenario_and_approval() -> None:
    req, plan_hash, approval = _plan()
    with pytest.raises(RunError, match="unsupported_scenario"):
        plan_booking_run(
            project_id=PROJECT,
            snapshot_digest=SNAPSHOT,
            env_id=ENV_ID,
            input_version="v1",
            cleanup_scope="scope",
            budget=BookingRunBudget(max_seconds=60, max_requests=10),
            scenario_id="other.scenario",
        )

    no_driver = BookingRunnerService(allowed_envs=frozenset({ENV_ID}))
    with pytest.raises(RunError, match="booking_driver_unavailable"):
        no_driver.submit("r1", req, plan_hash, approval, now=200.0)

    stub = CountingStubDriver()
    service = BookingRunnerService(driver=stub, allowed_envs=frozenset({ENV_ID}))
    with pytest.raises(RunError, match="unsupported_scenario"):
        service.submit(
            "r1", req.model_copy(update={"scenario_id": "other"}), plan_hash, approval, now=200.0
        )
    with pytest.raises(RunError, match="unregistered_environment"):
        service.submit(
            "r1", req.model_copy(update={"env_id": "prod"}), plan_hash, approval, now=200.0
        )
    with pytest.raises(RunError, match="plan_mismatch"):
        service.submit("r1", req, digest(b"other"), approval, now=200.0)
    with pytest.raises(RunError, match="approval_required"):
        service.submit("r1", req, plan_hash, None, now=200.0)
    with pytest.raises(RunError, match="approval_mismatch"):
        service.submit(
            "r1",
            req,
            plan_hash,
            approval.model_copy(update={"request_id": digest(b"x")}),
            now=200.0,
        )
    with pytest.raises(RunError, match="approval_expired"):
        service.submit("r1", req, plan_hash, approval, now=500.0)
    assert stub.submit_count == 0


def test_idempotent_single_job_and_restart_recovery(tmp_path: Path) -> None:
    state_file = tmp_path / "booking-runs.json"
    req, plan_hash, approval = _plan()
    stub = CountingStubDriver(state="completed")
    service = BookingRunnerService(
        driver=stub, allowed_envs=frozenset({ENV_ID}), state_path=state_file
    )

    first = service.submit("run-1", req, plan_hash, approval, now=200.0)
    dup = service.submit("run-1", req, plan_hash, approval, now=201.0)
    same_req_other_run = service.submit("run-2", req, plan_hash, approval, now=202.0)
    assert first.job_id == dup.job_id == same_req_other_run.job_id == "job-1"
    assert stub.submit_count == 1
    assert first.adapter_status == ADAPTER_PENDING

    # Reopening service from state file reconciles without resubmitting
    restarted = BookingRunnerService(
        driver=stub, allowed_envs=frozenset({ENV_ID}), state_path=state_file
    )
    assert restarted.submit("run-1", req, plan_hash, approval, now=205.0).job_id == "job-1"
    assert stub.submit_count == 1
    done = restarted.reconcile("run-1")
    assert done.review is not None and done.review.status == "satisfied"
    assert done.adapter_status == ADAPTER_PENDING
    rendered = render_booking_run(done)
    assert "适配待验" in rendered and "本次业务断言满足" in rendered

    # Cannot attach a second distinct plan to the same run_id
    req2, plan2 = plan_booking_run(
        project_id=PROJECT,
        snapshot_digest=SNAPSHOT,
        env_id=ENV_ID,
        input_version="v2",
        cleanup_scope="isolated-schema-and-vhost",
        budget=BookingRunBudget(max_seconds=120, max_requests=100),
    )
    approval2 = approval.model_copy(update={"plan_digest": plan2, "request_id": req2.request_id})
    with pytest.raises(RunError, match="run_already_has_job"):
        restarted.submit("run-1", req2, plan2, approval2, now=210.0)


def test_unknown_submit_cleanup_mismatch_version_missing_and_cancel() -> None:
    req, plan_hash, approval = _plan()

    # Submit timeout -> unknown, never blindly resubmitted
    drop_stub = CountingStubDriver(fail_submit=True)
    drop_svc = BookingRunnerService(driver=drop_stub, allowed_envs=frozenset({ENV_ID}))
    unknown = drop_svc.submit("r-drop", req, plan_hash, approval, now=200.0)
    assert unknown.state == "unknown" and unknown.job_id == ""
    assert drop_svc.submit("r-drop", req, plan_hash, approval, now=201.0).state == "unknown"
    assert drop_svc.reconcile("r-drop").state == "unknown"
    assert drop_svc.cancel("r-drop").state == "unknown"
    assert drop_stub.submit_count == 1
    assert "尚未收集到有效导出报告" in render_booking_run(unknown)

    # Cleanup pending overrides report
    cleanup_stub = CountingStubDriver(state="completed", driver_cleanup="pending")
    cleanup_svc = BookingRunnerService(driver=cleanup_stub, allowed_envs=frozenset({ENV_ID}))
    cleanup_svc.submit("r-cl", req, plan_hash, approval, now=200.0)
    cl_rec = cleanup_svc.reconcile("r-cl")
    assert cl_rec.review is not None and cl_rec.review.status == "insufficient_evidence"

    # Version mismatch
    ver_stub = CountingStubDriver(state="completed", result_snapshot=OTHER_SNAPSHOT)
    ver_svc = BookingRunnerService(driver=ver_stub, allowed_envs=frozenset({ENV_ID}))
    ver_svc.submit("r-ver", req, plan_hash, approval, now=200.0)
    ver_rec = ver_svc.reconcile("r-ver")
    assert ver_rec.review is not None and ver_rec.review.status == "version_mismatch"

    # Missing terminal effect
    nt_stub = CountingStubDriver(state="completed", terminal_collected=False)
    nt_svc = BookingRunnerService(driver=nt_stub, allowed_envs=frozenset({ENV_ID}))
    nt_svc.submit("r-nt", req, plan_hash, approval, now=200.0)
    nt_rec = nt_svc.reconcile("r-nt")
    assert nt_rec.review is not None and nt_rec.review.status == "insufficient_evidence"

    # Collect failure and status failure preserve state
    err_stub = CountingStubDriver(state="completed", fail_collect=True)
    err_svc = BookingRunnerService(driver=err_stub, allowed_envs=frozenset({ENV_ID}))
    err_svc.submit("r-cf", req, plan_hash, approval, now=200.0)
    assert (err_svc.reconcile("r-cf").last_error or "").startswith("collect_failed:")
    err_stub.fail_status = True
    assert err_svc.reconcile("r-cf").state == "unknown"

    # Cancel running job
    run_stub = CountingStubDriver(state="running")
    run_svc = BookingRunnerService(driver=run_stub, allowed_envs=frozenset({ENV_ID}))
    run_svc.submit("r-can", req, plan_hash, approval, now=200.0)
    cancelled = run_svc.cancel("r-can")
    assert cancelled.state == "cancelled" and run_stub.cancel_count == 1
    with pytest.raises(RunError, match="unknown_booking_run"):
        run_svc.get("missing")

    # Missing driver on reconcile / cancel raises
    detached = BookingRunnerService(driver=None, allowed_envs=frozenset({ENV_ID}))
    detached._records["r-can"] = cancelled
    with pytest.raises(RunError, match="booking_driver_unavailable"):
        detached.reconcile("r-can")
    with pytest.raises(RunError, match="booking_driver_unavailable"):
        detached.cancel("r-can")
