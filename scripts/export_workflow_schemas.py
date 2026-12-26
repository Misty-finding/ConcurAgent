"""Export and verify the checked-in JSON Schemas for M0 contracts."""

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, TypeAdapter

from concuragent.contracts.profiles import (
    BudgetProfile,
    JdkPreflightInput,
    JdkPreflightResult,
    JdkProfile,
    StageBudget,
)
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
    WorkflowEventEnvelope,
    WorkflowReport,
    WorkflowStage,
)

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "contracts"
MODELS: dict[str, type[BaseModel]] = {
    "artifact-ref": ArtifactRef,
    "snapshot-identity": SnapshotIdentity,
    "module-inventory": ModuleInventory,
    "analysis-unit": AnalysisUnit,
    "scenario-contract": ScenarioContract,
    "environment-plan": EnvironmentPlan,
    "instrumentation-plan": InstrumentationPlan,
    "trial-result": TrialResult,
    "trace-quality": TraceQuality,
    "candidate": Candidate,
    "review-conclusion": ReviewConclusion,
    "budget-summary": BudgetSummary,
    "workflow-report": WorkflowReport,
    "workflow-event-envelope": WorkflowEventEnvelope,
    "stage-budget": StageBudget,
    "budget-profile": BudgetProfile,
    "jdk-profile": JdkProfile,
    "jdk-preflight-input": JdkPreflightInput,
    "jdk-preflight-result": JdkPreflightResult,
}


def expected_files() -> dict[Path, str]:
    schemas = {name: model.model_json_schema() for name, model in MODELS.items()}
    schemas["workflow-stage"] = TypeAdapter(WorkflowStage).json_schema()
    return {
        OUTPUT
        / f"{name}.schema.json": json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n"
        for name, schema in schemas.items()
    }


def export() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for path, content in expected_files().items():
        path.write_text(content, encoding="utf-8", newline="\n")


def check() -> int:
    expected = expected_files()
    actual_paths = {path for path in OUTPUT.glob("*.schema.json") if path.is_file()}
    drift = actual_paths ^ expected.keys()
    drift.update(
        path
        for path in actual_paths & expected.keys()
        if path.read_bytes() != expected[path].encode()
    )
    for path in sorted(drift):
        print(f"schema drift: {path}")
    if not drift:
        print(f"schema check passed: {len(expected)} files")
    return int(bool(drift))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if checked-in schemas drift")
    args = parser.parse_args(argv)
    if args.check:
        return check()
    export()
    print(f"exported schemas to {OUTPUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
