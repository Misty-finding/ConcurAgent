import json
from pathlib import Path

import pytest

from concuragent.domains.concurrency.intake.contracts import FrozenPlan, ModuleSpec
from concuragent.domains.concurrency.intake.coverage import assess_coverage

DATA = Path(__file__).resolve().parents[2] / "docs/intake/s1-example.json"


@pytest.mark.parametrize(
    ("accesses", "status"),
    [
        ([(2, 1, "READ"), (2, 1, "WRITE")], "not_covered"),
        ([(2, 1, "WRITE"), (3, 2, "WRITE")], "not_covered"),
        ([(2, 1, "WRITE"), (3, 1, "READ")], "covered"),
        ([(2, 1, "READ"), (3, 1, "READ")], "not_covered"),
        ([(2, 1, "WRITE"), (3, 1, "OTHER")], "not_covered"),
        ([], "not_covered"),
        (
            [
                (2, 1, "ACQUIRE"),
                (2, 1, "WRITE"),
                (2, 1, "RELEASE"),
                (3, 1, "ACQUIRE"),
                (3, 1, "WRITE"),
                (3, 1, "RELEASE"),
            ],
            "covered",
        ),
    ],
)
def test_group_by_field_and_instance(accesses: list[tuple[int, int, str]], status: str) -> None:
    data = json.loads(DATA.read_text(encoding="utf-8"))
    module = ModuleSpec.model_validate_json(json.dumps(data["module"]))
    plan = FrozenPlan.model_validate_json(
        json.dumps(
            {
                "schema_version": 1,
                "scope": data["scope"],
                "module_ref": data["expected"]["module_ref"],
                "proposal": data["proposal"],
            }
        )
    )
    rows = [
        dict(
            sequence=i,
            thread_id=tid,
            object_id=oid,
            event="WRITE" if kind == "OTHER" else kind,
            variable=("other.Class" if kind == "OTHER" else module.main_class) + ".value:I",
        )
        for i, (tid, oid, kind) in enumerate(accesses, 1)
    ]
    result = assess_coverage(plan, module, rows)
    assert result.status == status
    assert result.accesses == sum(kind in ("READ", "WRITE") for _, _, kind in accesses)
    if status == "covered":
        assert result.evidence == ((1, 2) if len(rows) == 2 else (2, 5))
    else:
        assert not result.evidence
