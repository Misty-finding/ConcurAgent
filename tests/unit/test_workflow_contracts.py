import json
import subprocess
import sys
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

import pytest
from pydantic import ValidationError

from concuragent.contracts.workflow import (
    AnalysisUnit,
    ArtifactRef,
    BudgetSummary,
    Candidate,
    EnvironmentPlan,
    InstrumentationPlan,
    ModuleInventory,
    ReviewConclusion,
    ScenarioContract,
    SnapshotIdentity,
    TraceQuality,
    TrialResult,
    VerdictKind,
    WorkflowEventEnvelope,
    WorkflowModel,
    WorkflowReport,
    WorkflowStage,
)
from concuragent.storage.workflow import WorkflowEvent
from scripts import export_workflow_schemas

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = "a" * 64
FIXTURE = "b" * 64


def ref(name: str) -> ArtifactRef:
    return ArtifactRef(
        sha256=sha256(name.encode()).hexdigest(), path=f"artifacts/{name}", ref=f"artifact:{name}"
    )


@pytest.fixture
def contract_values() -> tuple[WorkflowModel, ...]:
    artifact = ref("fixture")
    inventory = ModuleInventory(
        module_id="market-api",
        path="group-buy-market/api",
        build_file="pom.xml",
        source_ref=artifact,
    )
    unit = AnalysisUnit(
        unit_id="market",
        kind="maven_service",
        name="group-buy-market",
        root_path="group-buy-market",
        module_inventory=(inventory,),
    )
    trial = TrialResult(
        trial_id="trial-1",
        mode="serial_baseline",
        seed=17,
        fixture_digest=FIXTURE,
        artifact_refs=(artifact,),
        assertions_passed=True,
        status="passed",
    )
    return (
        artifact,
        SnapshotIdentity(
            snapshot_id="snap-1",
            source_root="/workspace",
            manifest_sha256=MANIFEST,
            file_count=3,
            jdk_profile_id="jdk17-bytecode8",
            maven_version="3.9.9",
            created_at="2026-12-26T00:00:00Z",
        ),
        inventory,
        unit,
        ScenarioContract(
            scenario_id="lock-order",
            entry="POST /api/order",
            legal_inputs=(ref("legal-input.json"),),
            assertions=("status=200",),
            required_dependencies=(artifact,),
            fixture_digest=FIXTURE,
            cleanup_method="reset-fixture",
            needs_evidence=("db-ready",),
        ),
        EnvironmentPlan(
            profile="market-local",
            namespace="run-1",
            healthchecks=("mysql",),
            effective_config_ref=artifact,
            fixture_digest=FIXTURE,
            bootstrap_required=True,
        ),
        InstrumentationPlan(
            plan_hash="c" * 64,
            approval_hash="d" * 64,
            probes=("lock",),
            anchors=(ref("OrderService.java:42"),),
            locmap_ref=artifact,
        ),
        trial,
        TraceQuality(target_hit=True, event_count=12, complete=True, gaps=(), rapid_eligible=True),
        Candidate(
            candidate_id="cand-1",
            claim="lock ordering can overlap",
            source_refs=(artifact,),
            evidence_refs=(artifact,),
        ),
        ReviewConclusion(
            review_id="review-1",
            candidate_id="cand-1",
            review_session="session-1",
            source_refs=(artifact,),
            verdict="supported",
            rationale="source and trace agree",
        ),
        BudgetSummary(
            profile_id="single-entry-m1a",
            requests_used=4,
            tokens_used=8000,
            max_requests=12,
            max_tokens=40000,
        ),
        WorkflowReport(
            snapshot_sha256=MANIFEST,
            verdict=VerdictKind.CONFIRMED,
            java8_runtime_evidence=False,
            units=(unit,),
            trials=(trial,),
            candidates=(Candidate(candidate_id="cand-1", claim="claim"),),
            reviews=(
                ReviewConclusion(
                    review_id="r",
                    candidate_id="cand-1",
                    review_session="s",
                    source_refs=(artifact,),
                    verdict="excluded",
                    rationale="no",
                ),
            ),
            cleanup_state="done",
            gaps=(),
            budget_summary=BudgetSummary(
                profile_id="single-entry-m1a",
                requests_used=4,
                tokens_used=8000,
                max_requests=12,
                max_tokens=40000,
            ),
        ),
        WorkflowEventEnvelope(
            run_id="run-1",
            seq=1,
            ts="2026-12-26T00:00:00Z",
            stage="built",
            task_id="task-1",
            type="artifact",
            status="done",
            refs='{"artifact":"artifact:fixture"}',
            elapsed_ms=12,
        ),
    )


def test_all_workflow_contracts_round_trip(contract_values: tuple[WorkflowModel, ...]) -> None:
    for model in contract_values:
        assert type(model).model_validate_json(model.model_dump_json()) == model


def test_workflow_enums_cover_frozen_vocabulary() -> None:
    assert {item.value for item in VerdictKind} == {
        "confirmed",
        "not_reproduced",
        "inconclusive",
        "partial",
        "blocked",
    }
    assert {item.value for item in WorkflowStage} == set(
        "draft planned approved preparing ready instrumented built running collected analyzed "
        "reviewing reported cleaned blocked partial failed cancelled inconclusive "
        "blocked_needs_evidence".split()
    )


@pytest.mark.parametrize(
    ("model", "field", "value"),
    [
        (SnapshotIdentity, "file_count", -1),
        (ModuleInventory, "path", ""),
        (TrialResult, "mode", "parallel"),
        (TraceQuality, "event_count", -1),
        (WorkflowEventEnvelope, "elapsed_ms", -1),
        (WorkflowReport, "unexpected", True),
        (ArtifactRef, "sha256", "not-a-digest"),
        (ArtifactRef, "schema_version", True),
        (ArtifactRef, "schema_version", 2),
        (SnapshotIdentity, "file_count", "3"),
        (ReviewConclusion, "source_refs", []),
        (WorkflowEventEnvelope, "refs", "not-json"),
        (WorkflowEventEnvelope, "refs", "[NaN]"),
    ],
)
def test_contracts_reject_invalid_values(
    model: type[WorkflowModel],
    field: str,
    value: object,
    contract_values: tuple[WorkflowModel, ...],
) -> None:
    payload = next(item for item in contract_values if type(item) is model).model_dump(mode="json")
    with pytest.raises(ValidationError, match=field):
        model.model_validate_json(json.dumps(payload | {field: value}))


def test_contracts_are_frozen() -> None:
    artifact = ref("fixture")
    with pytest.raises(ValidationError, match="frozen"):
        artifact.path = "new-path"


def test_event_envelope_matches_storage_record() -> None:
    row = WorkflowEvent("run-1", 1, "2026-12-26 00:00:00", "build", "", "start", "running", "[]", 0)
    assert WorkflowEventEnvelope.model_validate(asdict(row)).model_dump(
        exclude={"schema_version"}
    ) == asdict(row)


def test_review_can_record_missing_source_evidence() -> None:
    review = ReviewConclusion(
        review_id="review-1",
        candidate_id="cand-1",
        review_session="independent",
        verdict="evidence_insufficient",
        rationale="source snapshot unavailable",
    )
    assert review.source_refs == ()


def test_schema_export_check_mode() -> None:
    result = subprocess.run(
        [sys.executable, "scripts/export_workflow_schemas.py", "--check"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_schema_check_detects_drift_without_rewriting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(export_workflow_schemas, "OUTPUT", tmp_path)
    assert export_workflow_schemas.main([]) == 0
    assert export_workflow_schemas.main(["--check"]) == 0
    changed = tmp_path / "scenario-contract.schema.json"
    missing = tmp_path / "workflow-report.schema.json"
    extra = tmp_path / "obsolete.schema.json"
    changed.write_bytes(changed.read_bytes().replace(b"\n", b"\r\n"))
    missing.unlink()
    extra.write_bytes(b"{}\n")

    assert export_workflow_schemas.main(["--check"]) == 1
    output = capsys.readouterr().out
    assert all(path.name in output for path in (changed, missing, extra))
    assert b"\r\n" in changed.read_bytes() and not missing.exists() and extra.exists()
