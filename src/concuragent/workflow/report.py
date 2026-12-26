"""Create the M0 report and index each evidence object by its SHA-256."""

from pathlib import Path
from typing import Literal

from concuragent.contracts.workflow import (
    AnalysisUnit,
    ArtifactRef,
    BudgetSummary,
    SnapshotIdentity,
    TraceQuality,
    TrialResult,
    VerdictKind,
    WorkflowModel,
    WorkflowReport,
)
from concuragent.storage.artifacts import publish, put

JDK_LIMIT = "Bytecode 8 / runtime 17: no Java 8 runtime evidence."
RECOVERY_LIMIT = "M1a 不支持进程崩溃自动恢复（M1b 实现）"

type CleanupState = Literal["pending", "done", "failed", "unknown", "cleanup_pending"]


class ArtifactManifestEntry(ArtifactRef):
    """An evidence object; ref is its logical name within the run."""

    def as_ref(self) -> ArtifactRef:
        return ArtifactRef(ref=self.ref, path=self.path, sha256=self.sha256)


class ArtifactManifest(WorkflowModel):
    run_id: str
    entries: tuple[ArtifactManifestEntry, ...] = ()


def build_m1a_report(
    snapshot: SnapshotIdentity | None,
    *,
    snapshot_absence: ArtifactRef | None = None,
    units: tuple[AnalysisUnit, ...] = (),
    trials: tuple[TrialResult, ...] = (),
    trace_quality: TraceQuality | None = None,
    verdict: VerdictKind,
    cleanup_state: CleanupState,
    gaps: tuple[str, ...] = (),
    budget_summary: BudgetSummary,
) -> WorkflowReport:
    if snapshot is not None:
        snapshot_sha = snapshot.manifest_sha256
    elif snapshot_absence is not None:
        snapshot_sha = snapshot_absence.sha256
    else:
        raise ValueError("provide the snapshot or its persisted absence record")
    return WorkflowReport(
        snapshot_sha256=snapshot_sha,
        verdict=verdict,
        units=units,
        trials=trials,
        java8_runtime_evidence=False,
        cleanup_state=cleanup_state,
        gaps=tuple(
            dict.fromkeys(
                (
                    *gaps,
                    *(trace_quality.gaps if trace_quality else ()),
                    JDK_LIMIT,
                    RECOVERY_LIMIT,
                )
            )
        ),
        budget_summary=budget_summary,
    )


def put_evidence(folder: Path, name: str, content: str) -> ArtifactManifestEntry:
    key = put(folder, content)
    return ArtifactManifestEntry(ref=name, path=str(folder / key), sha256=key)


def persist_report(
    artifacts_dir: Path, report: WorkflowReport, manifest: ArtifactManifest
) -> tuple[ArtifactRef, ArtifactRef]:
    report_text = report.model_dump_json(indent=2)
    report_ref = put_evidence(artifacts_dir, "report.json", report_text)
    manifest_text = ArtifactManifest(
        run_id=manifest.run_id, entries=(*manifest.entries, report_ref)
    ).model_dump_json(indent=2)
    manifest_ref = put_evidence(artifacts_dir, "artifact_manifest.json", manifest_text)
    publish(artifacts_dir / "report.json", report_text.encode("utf-8"))
    for name in (manifest_ref.ref, "manifest.json"):
        publish(artifacts_dir / name, manifest_text.encode("utf-8"))
    return report_ref.as_ref(), manifest_ref.as_ref()
