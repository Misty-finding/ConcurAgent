"""Wire format and operator disposition policy for the checkout's M1a lab hold.

This module only handles data. Eligibility is not release authority: a future
caller must own the lab writer lock, prove the old worker quiescent, reread the
hold under that lock, and verify the committed cleanup and operator records
before archiving and releasing it. Startup ledger recovery provides no such proof.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import PurePosixPath, PureWindowsPath
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, field_validator, model_validator

from concuragent.contracts.workflow import Sha256, WorkflowModel
from concuragent.storage.artifacts import digest

_ID_PATTERN = r"[0-9a-f]{32}"
_Id = Annotated[str, Field(pattern=rf"^{_ID_PATTERN}$")]


class LabHold(WorkflowModel):
    """Attribution at publication, including the original local workflow lease."""

    hold_id: _Id
    run_id: _Id
    state_dir: str
    source_root: str
    owner_id: str = Field(pattern=rf"^local-workflow:{_ID_PATTERN}$")
    owner_epoch: int = Field(gt=0)
    created_at: AwareDatetime

    @field_validator("state_dir", "source_root")
    @classmethod
    def _absolute_path(cls, value: str) -> str:
        paths = (PurePosixPath(value), PureWindowsPath(value))
        if (
            not value.isprintable()
            or not any(p.is_absolute() for p in paths)
            or any(".." in p.parts for p in paths)
        ):
            raise ValueError("expected an absolute path without parent traversal")
        return value

    @field_validator("created_at", mode="before")
    @classmethod
    def _timestamp(cls, value: object) -> object:
        return datetime.fromisoformat(value) if isinstance(value, str) else value


@dataclass(frozen=True, slots=True)
class LegacyLabHold:
    """An exact raw run ID, with insufficient attribution for this release policy."""

    run_id: str


def encode_hold(hold: LabHold) -> bytes:
    """Prepare bytes for publication by the launcher while it owns the lab lock."""
    return hold.model_dump_json().encode("utf-8")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def decode_hold(raw: bytes) -> LabHold | LegacyLabHold:
    """Read exact legacy IDs or strict versioned records; invalid bytes still block."""
    if re.fullmatch(_ID_PATTERN.encode("ascii"), raw):
        return LegacyLabHold(run_id=raw.decode("ascii"))
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
        if not isinstance(data, dict) or "schema_version" not in data:
            raise ValueError("schema_version required")
        return LabHold.model_validate(data)
    except (ValueError, RecursionError):
        raise ValueError("invalid_lab_hold") from None


class OperatorDecision(WorkflowModel):
    """An explicit decision about the exact hold bytes and, for release, receipt."""

    action: Literal["retain", "archive_and_release"]
    operator_id: str
    reason: str
    hold_sha256: Sha256
    receipt_sha256: Sha256 | None = None

    @field_validator("operator_id", "reason")
    @classmethod
    def _nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("operator and reason must be nonblank")
        return value

    @model_validator(mode="after")
    def _require_receipt_for_release(self) -> Self:
        if self.action == "archive_and_release" and self.receipt_sha256 is None:
            raise ValueError("release requires a specific cleanup receipt")
        return self


class LabCleanupEvidence(WorkflowModel):
    """Facts supplied by a trusted verifier of a committed whole-lab cleanup receipt.

    Both digests refer to exact stored bytes. Neither a per-operation status nor
    an operator's claim is a substitute for independently verifying that receipt.
    """

    kind: Literal["lab_cleanup_completed"]
    hold_sha256: Sha256
    receipt_sha256: Sha256


class LabHoldDisposition(StrEnum):
    INVALID_HOLD = "invalid_hold"
    LEGACY_HOLD = "legacy_hold"
    RETAIN = "retain"
    STALE_DECISION = "stale_decision"
    EVIDENCE_REQUIRED = "evidence_required"
    EVIDENCE_MISMATCH = "evidence_mismatch"
    ELIGIBLE_FOR_ARCHIVE = "eligible_for_archive"


def evaluate_disposition(
    raw: bytes,
    decision: OperatorDecision | None = None,
    *,
    verified_evidence: LabCleanupEvidence | None = None,
) -> LabHoldDisposition:
    """Match an explicit decision and verified receipt to the current hold bytes.

    A matching result is advisory; the hold remains in place. Age, ledger
    absence, and resource absence are never evidence of completed cleanup.
    """
    try:
        hold = decode_hold(raw)
    except ValueError:
        return LabHoldDisposition.INVALID_HOLD
    if isinstance(hold, LegacyLabHold):
        return LabHoldDisposition.LEGACY_HOLD
    if decision is None:
        return LabHoldDisposition.RETAIN
    hold_sha256 = digest(raw)
    if decision.hold_sha256 != hold_sha256:
        return LabHoldDisposition.STALE_DECISION
    if decision.action != "archive_and_release":
        return LabHoldDisposition.RETAIN
    if verified_evidence is None:
        return LabHoldDisposition.EVIDENCE_REQUIRED
    if (
        verified_evidence.kind != "lab_cleanup_completed"
        or verified_evidence.hold_sha256 != hold_sha256
        or verified_evidence.receipt_sha256 != decision.receipt_sha256
    ):
        return LabHoldDisposition.EVIDENCE_MISMATCH
    return LabHoldDisposition.ELIGIBLE_FOR_ARCHIVE
