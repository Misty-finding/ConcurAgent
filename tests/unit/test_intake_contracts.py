import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from concuragent.domains.concurrency.intake.contracts import ModuleSpec, Proposal, Scope

EXAMPLE = Path(__file__).resolve().parents[2] / "docs/intake/s1-example.json"


def test_documented_intake() -> None:
    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    module = ModuleSpec.model_validate_json(json.dumps(data["module"]))
    proposal = Proposal.model_validate_json(json.dumps(data["proposal"]))
    scope = Scope.model_validate_json(json.dumps(data["scope"]))
    assert module.entries[0].entry_id == proposal.entry_id == "t01"
    assert [(c.start, c.end) for c in proposal.citations] == [(8, 11), (47, 50)]
    assert scope.snapshot == module.snapshot


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("entries", []),
        ("entries", [{"entry_id": "t", "case_key": "a"}, {"entry_id": "t", "case_key": "b"}]),
        ("entries", [{"entry_id": "t", "case_key": "a"}, {"entry_id": "q", "case_key": "a"}]),
        ("entries", [{"entry_id": "2t", "case_key": "a"}]),
        ("source", "C:/ThreadCase.java"),
        ("source", "../ThreadCase.java"),
        ("source", "src/ThreadCase.java"),
        ("schema_version", 2),
        ("schema_version", True),
        ("unexpected", "value"),
    ],
)
def test_invalid_module(field: str, value: Any) -> None:
    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))["module"]
    with pytest.raises(ValidationError):
        ModuleSpec.model_validate_json(json.dumps(data | {field: value}))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("citations", [{"start": -1, "end": 5}]),
        ("citations", [{"start": 8, "end": 5}]),
        ("citations", [{"start": "1", "end": 5}]),
        ("citations", [{"start": 1, "end": 81}]),
        ("approved", True),
        ("argv", ["java"]),
        ("entry_id", "with spaces"),
        ("field", "value:J"),
        ("reason", "  "),
    ],
)
def test_invalid_proposal(field: str, value: Any) -> None:
    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))["proposal"]
    with pytest.raises(ValidationError):
        Proposal.model_validate_json(json.dumps(data | {field: value}))
