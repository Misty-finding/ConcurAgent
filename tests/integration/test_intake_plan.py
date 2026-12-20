import json
from pathlib import Path

import pytest

from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.intake.contracts import ModuleSpec, Proposal, Scope
from concuragent.domains.concurrency.intake.plan import freeze, load_frozen

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "docs/intake/s1-example.json"
SOURCE = ROOT / "src/concuragent/domains/concurrency/jvm/ThreadCase.java"


@pytest.fixture
def inputs(tmp_path: Path) -> tuple[Path, Scope, ModuleSpec, Proposal]:
    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    scope = Scope.model_validate_json(json.dumps(data["scope"]))
    module = ModuleSpec.model_validate_json(json.dumps(data["module"]))
    proposal = Proposal.model_validate_json(json.dumps(data["proposal"]))
    folder = tmp_path / scope.run_id
    (folder / "work").mkdir(parents=True)
    (folder / "objects").mkdir()
    (folder / "work" / module.source).write_bytes(SOURCE.read_bytes())
    return folder, scope, module, proposal


def test_canonical_refs(inputs: tuple[Path, Scope, ModuleSpec, Proposal]) -> None:
    folder, scope, module, proposal = inputs
    values = json.loads(EXAMPLE.read_text(encoding="utf-8"))["expected"]
    ref = freeze(*inputs)
    assert ref == values["plan_ref"]
    plan = load_frozen(folder, scope, ref)
    assert plan.module_ref == values["module_ref"]
    assert plan.proposal == proposal
    assert ref == freeze(
        folder,
        scope,
        ModuleSpec.model_validate_json(
            json.dumps(dict(reversed(list(module.model_dump(mode="json").items()))))
        ),
        proposal,
    )
    assert ref != freeze(folder, scope, module, proposal.model_copy(update={"entry_id": "t02"}))


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("entry", "entry_not_registered"),
        ("citation", "citation_out_of_range"),
        ("drift", "source_drift"),
        ("extra", "source_drift"),
        ("run", "scope_mismatch"),
    ],
)
def test_refused_without_publishing(
    inputs: tuple[Path, Scope, ModuleSpec, Proposal], case: str, reason: str
) -> None:
    folder, scope, module, proposal = inputs
    if case == "entry":
        proposal = proposal.model_copy(update={"entry_id": "unknown"})
    elif case == "citation":
        citation = proposal.citations[0].model_copy(update={"start": 500, "end": 501})
        proposal = proposal.model_copy(update={"citations": (citation,)})
    elif case == "drift":
        (folder / "work" / module.source).write_text("class ThreadCase {}", encoding="utf-8")
    elif case == "extra":
        (folder / "work" / ".ignored").touch()
    else:
        scope = scope.model_copy(update={"run_id": "2" * 32})
    with pytest.raises(RunError, match=reason):
        freeze(folder, scope, module, proposal)
    assert not list((folder / "objects").iterdir())


def test_reload_checks_toolchain_and_objects(
    inputs: tuple[Path, Scope, ModuleSpec, Proposal],
) -> None:
    folder, scope, _, _ = inputs
    ref = freeze(*inputs)
    with pytest.raises(RunError, match="toolchain_drift"):
        load_frozen(folder, scope.model_copy(update={"toolchain_ref": "f" * 64}), ref)
    path = folder / "objects" / load_frozen(folder, scope, ref).module_ref
    path.unlink()
    with pytest.raises(RunError, match="missing_artifact"):
        load_frozen(folder, scope, ref)
    path.write_text("{}", encoding="ascii")
    with pytest.raises(RunError, match="corrupt_artifact"):
        load_frozen(folder, scope, ref)
