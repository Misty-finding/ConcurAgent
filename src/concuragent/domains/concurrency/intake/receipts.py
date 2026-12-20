"""Preserve what happened, including attempts with unusable evidence."""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from concuragent.contracts.intake import Identifier, Version
from concuragent.domains.concurrency.contracts import Contract

from .contracts import RunId, Sha

Mode = Literal["control", "capture"]
Execution = Literal["not_started", "started", "returned", "unknown"]
Quality = Literal["not_checked", "eligible", "invalid", "incomplete"]
CoverageState = Literal["not_checked", "covered", "not_covered"]
Cleanup = Literal["pending", "done", "failed"]
Disposition = Literal["reconcile", "handoff", "control_ok", "gap", "review"]


class AttemptReceipt(Contract):
    schema_version: Version
    run_id: RunId
    job_id: RunId
    attempt_id: RunId
    plan_ref: Sha
    entry_id: Identifier
    mode: Mode
    execution: Execution
    quality: Quality
    coverage: CoverageState
    cleanup: Cleanup
    reason: Annotated[str, Field(min_length=1, max_length=300)]
    raw_ref: Sha | None

    @model_validator(mode="after")
    def check_evidence(self) -> Self:
        if self.execution == "returned" and self.quality == "eligible" and self.raw_ref is None:
            raise ValueError("eligible return requires a raw artifact")
        if self.mode == "control" and self.coverage != "not_checked":
            raise ValueError("control cannot claim capture coverage")
        return self


def classify(receipt: AttemptReceipt) -> Disposition:
    if receipt.execution in ("started", "unknown") or receipt.cleanup != "done":
        return "reconcile"
    if receipt.execution != "returned" or receipt.quality != "eligible":
        return "handoff"
    if receipt.mode == "control":
        return "control_ok"
    if receipt.coverage == "not_covered":
        return "gap"
    if receipt.coverage == "covered":
        return "review"
    return "handoff"
