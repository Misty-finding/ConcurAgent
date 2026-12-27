"""Pure pre-reservation policy for a workflow model call, not a dispatch permit."""

from collections.abc import Mapping

from concuragent.budget.remote import Charge
from concuragent.contracts.profiles import Admission, BudgetProfile, check_stage_admittance
from concuragent.contracts.workflow import ArtifactRef, BudgetStage


def check_model_admission(
    profile: BudgetProfile,
    stage: BudgetStage,
    charge: Charge,
    *,
    evidence: Mapping[str, ArtifactRef],
    pool: Mapping[str, int],
    stage_requests: int,
    stage_tokens: int,
) -> Admission:
    """Evaluate one new R05 charge, including a retry or schema correction.

    The caller must supply verified run-local artifacts keyed by evidence kind,
    remote.account() for the run, and same-transaction totals for this stage
    across all tasks. Include outstanding requests and their full bounds until
    settled. An allow still requires atomic reservation before Request.claim().
    """
    limits = next(item for item in profile.stages if item.stage == stage)
    present = []
    for name in limits.required_refs:
        ref = evidence.get(name)
        if isinstance(ref, ArtifactRef) and ref.ref.strip() and ref.path.strip():
            present.append(name)
    decision = check_stage_admittance(profile, stage, stage_requests, stage_tokens, present)
    if decision != "allow":
        return decision

    # The shared check also admits *execution* of zero-cost deterministic steps.
    # This entry point is exclusively for model calls.
    if not limits.max_requests or not limits.max_tokens:
        return "blocked"

    turns = pool["turns"]
    counts = (
        turns,
        pool["turn_limit"],
        pool["token_limit"],
        pool["used"],
        pool["held"],
        pool["unknown"],
    )
    if any(type(value) is not int or value < 0 for value in counts):
        raise ValueError("pool values must be nonnegative integers")
    if type(charge.turn) is not int or type(charge.output) is not int or charge.output <= 0:
        raise ValueError("invalid model charge")
    committed = pool["used"] + pool["held"] + pool["unknown"]
    if stage_requests > turns or stage_tokens > committed:
        raise ValueError("stage usage exceeds run usage")

    # Agent.next_turn advances even for corrections. Count all prior tickets,
    # including reservations, rather than only requests already dispatched.
    if (
        charge.turn != turns + 1
        or charge.turn > min(profile.max_turns, pool["turn_limit"])
        or turns >= profile.global_max_requests
        or committed + charge.bound > min(profile.global_max_tokens, pool["token_limit"])
        or stage_tokens + charge.bound > limits.max_tokens
    ):
        return limits.degrade_target
    return "allow"
