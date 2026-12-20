from typing import Any

import pytest
from pydantic import ValidationError

from concuragent.domains.concurrency.intake.receipts import AttemptReceipt, classify

BASE: dict[str, Any] = dict(
    schema_version=1,
    run_id="1" * 32,
    job_id="2" * 32,
    attempt_id="3" * 32,
    plan_ref="a" * 64,
    entry_id="t1",
    mode="capture",
    execution="returned",
    quality="eligible",
    coverage="covered",
    cleanup="done",
    reason="observed",
    raw_ref="b" * 64,
)


@pytest.mark.parametrize(
    ("change", "action"),
    [
        ({}, "review"),
        ({"coverage": "not_covered"}, "gap"),
        ({"coverage": "not_checked"}, "handoff"),
        ({"mode": "control", "coverage": "not_checked"}, "control_ok"),
        (
            {"execution": "not_started", "quality": "not_checked", "coverage": "not_checked"},
            "handoff",
        ),
        ({"quality": "invalid", "coverage": "not_checked"}, "handoff"),
        ({"quality": "incomplete", "coverage": "not_checked"}, "handoff"),
        ({"quality": "incomplete", "coverage": "not_checked", "cleanup": "failed"}, "reconcile"),
        ({"execution": "unknown"}, "reconcile"),
        ({"execution": "started"}, "reconcile"),
    ],
)
def test_receipt_classification(change: dict[str, Any], action: str) -> None:
    receipt = AttemptReceipt.model_validate(BASE | change)
    assert classify(receipt) == action
    assert receipt.execution == change.get("execution", "returned")


@pytest.mark.parametrize("change", [{"raw_ref": None}, {"mode": "control"}, {"confirmed": True}])
def test_receipt_rejects_invalid_claims(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        AttemptReceipt.model_validate(BASE | change)
