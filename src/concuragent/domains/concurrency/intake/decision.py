"""Decide whether a verified control/capture pair permits one follow-up."""

from dataclasses import dataclass
from typing import Literal

from concuragent.contracts.run import RunError

from .receipts import AttemptReceipt, classify

Action = Literal["reconcile", "stop", "handoff", "review", "propose_followup"]


@dataclass(frozen=True, slots=True)
class Decision:
    action: Action
    reason: str
    previous_ref: str | None = None


@dataclass(frozen=True, slots=True)
class Observation:
    snapshot: str
    plan_ref: str
    run_id: str
    result_ref: str
    receipts: tuple[AttemptReceipt, AttemptReceipt]
    builds: tuple[str | None, str | None]
    analysis_reason: str
    cleanup_complete: bool = True


def decide(
    observation: Observation | None,
    *,
    snapshot: str,
    plan_ref: str,
    run_id: str,
    round_no: int,
    entries: tuple[str, ...],
    tokens: int,
    turns: int,
    seconds: float,
    cancelled: bool,
    outstanding: bool = False,
) -> Decision:
    if observation is None:
        if outstanding:
            return Decision("reconcile", "first_attempt_unsettled")
        return Decision(
            "stop" if cancelled else "handoff", "cancelled" if cancelled else "missing_observation"
        )
    control, capture = observation.receipts
    if (
        (observation.snapshot, observation.plan_ref, observation.run_id)
        != (snapshot, plan_ref, run_id)
        or (control.mode, capture.mode) != ("control", "capture")
        or control.job_id != capture.job_id
        or control.attempt_id == capture.attempt_id
        or control.entry_id != capture.entry_id
        or capture.entry_id not in entries
        or any(r.run_id != run_id or r.plan_ref != plan_ref for r in (control, capture))
        or (observation.builds[1] is not None and observation.builds[0] != observation.builds[1])
    ):
        raise RunError("intake_round_mismatch")
    left, right, ref = classify(control), classify(capture), observation.result_ref
    if outstanding or not observation.cleanup_complete or "reconcile" in (left, right):
        return Decision("reconcile", "attempt_or_cleanup_unsettled", ref)
    if cancelled:
        return Decision("stop", "cancelled", ref)
    if left != "control_ok":
        return Decision("handoff", control.reason, ref)
    if right == "review":
        return Decision("review", observation.analysis_reason, ref)
    if right != "gap":
        return Decision("handoff", capture.reason, ref)
    if not observation.builds[0]:
        return Decision("handoff", "missing_build_provenance", ref)
    if observation.analysis_reason != "target_not_covered":
        return Decision("handoff", observation.analysis_reason, ref)
    if round_no != 1:
        return Decision("handoff", "round_limit", ref)
    if not any(e != capture.entry_id for e in entries):
        return Decision("handoff", "no_alternative_entry", ref)
    if tokens <= 0 or turns <= 0 or seconds <= 0:
        return Decision("handoff", "budget_or_deadline_exhausted", ref)
    return Decision("propose_followup", "target_not_covered", ref)
