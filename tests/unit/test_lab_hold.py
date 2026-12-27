import json
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from concuragent.storage.artifacts import digest
from concuragent.storage.lab_hold import (
    LabCleanupEvidence,
    LabHold,
    LabHoldDisposition,
    LegacyLabHold,
    OperatorDecision,
    decode_hold,
    encode_hold,
    evaluate_disposition,
)

RUN_ID = "a" * 32
RECEIPT = "b" * 64


@pytest.fixture
def hold() -> LabHold:
    return LabHold(
        hold_id="c" * 32,
        run_id=RUN_ID,
        state_dir=r"D:\workspace\state",
        source_root=r"D:\workspace\项目",
        owner_id="local-workflow:" + "d" * 32,
        owner_epoch=1,
        created_at=datetime(2020, 1, 2, tzinfo=UTC),
    )


def _decision(raw: bytes, **changes: object) -> OperatorDecision:
    return OperatorDecision.model_validate(
        {
            "action": "archive_and_release",
            "operator_id": "local-operator",
            "reason": "Verified the completed lab cleanup receipt",
            "hold_sha256": digest(raw),
            "receipt_sha256": RECEIPT,
            **changes,
        }
    )


def _evidence(raw: bytes, **changes: object) -> LabCleanupEvidence:
    return LabCleanupEvidence.model_validate(
        {
            "kind": "lab_cleanup_completed",
            "hold_sha256": digest(raw),
            "receipt_sha256": RECEIPT,
            **changes,
        }
    )


@pytest.mark.parametrize("paths", [None, ("/local/state", "/local/source")])
def test_round_trip_preserves_version_and_attribution(
    hold: LabHold, paths: tuple[str, str] | None
) -> None:
    if paths is not None:
        hold = LabHold.model_validate(
            {**hold.model_dump(), "state_dir": paths[0], "source_root": paths[1]}
        )
    raw = encode_hold(hold)
    assert json.loads(raw)["schema_version"] == 1
    assert decode_hold(raw) == hold


def test_legacy_raw_run_id_remains_blocking_even_with_a_decision_and_evidence() -> None:
    raw = RUN_ID.encode("ascii")
    assert decode_hold(raw) == LegacyLabHold(run_id=RUN_ID)
    assert (
        evaluate_disposition(raw, _decision(raw), verified_evidence=_evidence(raw))
        == LabHoldDisposition.LEGACY_HOLD
    )


@pytest.mark.parametrize(
    "raw",
    [b"", b"\xff", b'{"schema_version":1,', b"[]", b"[" * 2000],
    ids=["empty", "invalid-utf8", "truncated", "not-an-object", "excessive-nesting"],
)
def test_malformed_bytes_fail_closed(raw: bytes) -> None:
    with pytest.raises(ValueError, match="invalid_lab_hold"):
        decode_hold(raw)
    assert evaluate_disposition(raw) == LabHoldDisposition.INVALID_HOLD


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema_version", 2),
        ("schema_version", True),
        ("schema_version", 1.0),
        ("hold_id", "not-an-id"),
        ("run_id", "../run"),
        ("state_dir", r"D:state"),
        ("source_root", "/local/../source"),
        ("owner_id", "remote-owner"),
        ("owner_epoch", 0),
        ("owner_epoch", True),
        ("created_at", "2020-01-02T00:00:00"),
        ("created_at", "not-a-date"),
        ("unexpected", "value"),
    ],
)
def test_invalid_version_or_attribution_stays_blocked(
    hold: LabHold, field: str, value: object
) -> None:
    raw = json.dumps({**hold.model_dump(mode="json"), field: value}).encode()
    assert (
        evaluate_disposition(raw, _decision(raw), verified_evidence=_evidence(raw))
        == LabHoldDisposition.INVALID_HOLD
    )


@pytest.mark.parametrize("field", ["schema_version", "state_dir", "owner_epoch"])
def test_required_wire_fields_cannot_default(hold: LabHold, field: str) -> None:
    payload = hold.model_dump(mode="json", exclude={field})
    raw = json.dumps(payload).encode()
    assert evaluate_disposition(raw) == LabHoldDisposition.INVALID_HOLD


def test_duplicate_json_members_cannot_change_attribution(hold: LabHold) -> None:
    raw = encode_hold(hold)[:-1] + b',"owner_epoch":7}'
    assert evaluate_disposition(raw) == LabHoldDisposition.INVALID_HOLD


def test_old_hold_still_requires_both_operator_decision_and_evidence(hold: LabHold) -> None:
    raw = encode_hold(hold)
    assert evaluate_disposition(raw) == LabHoldDisposition.RETAIN
    assert evaluate_disposition(raw, verified_evidence=_evidence(raw)) == LabHoldDisposition.RETAIN
    assert evaluate_disposition(raw, _decision(raw)) == LabHoldDisposition.EVIDENCE_REQUIRED


def test_operator_can_keep_hold_even_with_positive_evidence(hold: LabHold) -> None:
    raw = encode_hold(hold)
    keep = _decision(raw, action="retain", reason="Wait for review", receipt_sha256=None)
    assert (
        evaluate_disposition(raw, keep, verified_evidence=_evidence(raw))
        == LabHoldDisposition.RETAIN
    )


@pytest.mark.parametrize(
    "changes",
    [{"operator_id": " "}, {"reason": "\t"}, {"receipt_sha256": None}, {"action": "force"}],
)
def test_release_requires_attributable_explicit_decision(
    hold: LabHold, changes: dict[str, object]
) -> None:
    with pytest.raises(ValidationError):
        _decision(encode_hold(hold), **changes)


@pytest.mark.parametrize(
    "kind", ["old_hold", "missing_ledger", "no_containers", "cleanup_pending", "done"]
)
def test_ambiguous_facts_are_not_lab_cleanup_evidence(hold: LabHold, kind: str) -> None:
    with pytest.raises(ValidationError):
        _evidence(encode_hold(hold), kind=kind)


def test_replaced_hold_invalidates_previous_decision_and_receipt(hold: LabHold) -> None:
    old = encode_hold(hold)
    replacement = LabHold.model_validate({**hold.model_dump(), "hold_id": "e" * 32})
    current = encode_hold(replacement)
    assert (
        evaluate_disposition(current, _decision(old), verified_evidence=_evidence(current))
        == LabHoldDisposition.STALE_DECISION
    )
    assert (
        evaluate_disposition(current, _decision(current), verified_evidence=_evidence(old))
        == LabHoldDisposition.EVIDENCE_MISMATCH
    )


def test_operator_must_approve_the_exact_verified_receipt(hold: LabHold) -> None:
    raw = encode_hold(hold)
    assert (
        evaluate_disposition(
            raw, _decision(raw), verified_evidence=_evidence(raw, receipt_sha256="f" * 64)
        )
        == LabHoldDisposition.EVIDENCE_MISMATCH
    )
    assert (
        evaluate_disposition(raw, _decision(raw), verified_evidence=_evidence(raw))
        == LabHoldDisposition.ELIGIBLE_FOR_ARCHIVE
    )
