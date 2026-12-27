from dataclasses import replace

import pytest

from concuragent.budget.admission import check_model_admission
from concuragent.budget.remote import Charge
from concuragent.contracts.profiles import (
    BudgetProfile,
    check_stage_admittance,
    load_budget_profiles,
)
from concuragent.contracts.workflow import ArtifactRef, BudgetStage

SINGLE, FULL = load_budget_profiles()
CALL = Charge(1, "agent", b"packet", 500)
TRACE = ArtifactRef(ref="trace-quality.json", path="objects/trace", sha256="a" * 64)
TRIALS = ArtifactRef(ref="trials.json", path="objects/trials", sha256="b" * 64)
PROOF = {"trace_quality": TRACE, "trial_results": TRIALS}


def pool(turns: int = 0, used: int = 0) -> dict[str, int]:
    # A larger physical pool must never increase the profile's limits.
    return dict(turns=turns, used=used, held=0, unknown=0, token_limit=100_000, turn_limit=100)


@pytest.mark.parametrize("profile", [SINGLE, FULL], ids=lambda p: p.profile_id)
def test_model_gate_is_stricter_than_deterministic_execution(profile: BudgetProfile) -> None:
    for limit in profile.stages:
        stage = limit.stage
        if limit.max_requests == 0:
            assert check_stage_admittance(profile, stage, 0, 0, ()) == "allow"
            assert (
                check_model_admission(
                    profile, stage, CALL, evidence={}, pool=pool(), stage_requests=0, stage_tokens=0
                )
                == "blocked"
            )
        else:
            assert (
                check_model_admission(
                    profile, stage, CALL, evidence={}, pool=pool(), stage_requests=0, stage_tokens=0
                )
                == "blocked_needs_evidence"
            )


@pytest.mark.parametrize(
    "evidence",
    [
        {"trace_quality": TRACE},
        {"trial_results": TRIALS, "candidate": TRACE},
        {**PROOF, "trace_quality": TRACE.model_copy(update={"path": " "})},
    ],
)
def test_missing_proof_precedes_exhaustion(evidence: dict[str, ArtifactRef]) -> None:
    assert (
        check_model_admission(
            SINGLE,
            BudgetStage.ANALYSIS,
            replace(CALL, turn=4),
            evidence=evidence,
            pool=pool(3, 12_000),
            stage_requests=3,
            stage_tokens=12_000,
        )
        == "blocked_needs_evidence"
    )


@pytest.mark.parametrize(
    ("profile", "requests", "tokens"), [(SINGLE, 3, 12_000), (FULL, 5, 20_000)]
)
def test_stage_bounds_include_next_charge_without_borrowing(
    profile: BudgetProfile, requests: int, tokens: int
) -> None:
    def check(prior: int, used: int) -> str:
        return check_model_admission(
            profile,
            BudgetStage.ANALYSIS,
            replace(CALL, turn=prior + 1),
            evidence=PROOF,
            pool=pool(prior, used),
            stage_requests=prior,
            stage_tokens=used,
        )

    assert check(requests - 1, tokens - CALL.bound) == "allow"
    assert check(requests - 1, tokens - CALL.bound + 1) == "partial"
    assert check(requests, 0) == "partial"


def test_run_limits_are_independent_of_stage_headroom() -> None:
    def check(profile: BudgetProfile, usage: dict[str, int], turn: int) -> str:
        return check_model_admission(
            profile,
            BudgetStage.ANALYSIS,
            replace(CALL, turn=turn),
            evidence=PROOF,
            pool=usage,
            stage_requests=0,
            stage_tokens=0,
        )

    # Separate the request and turn ceilings, which coincide in the shipped profiles.
    more_turns = SINGLE.model_copy(update={"max_turns": 20})
    assert check(more_turns, pool(12), 13) == "partial"
    assert check(SINGLE.model_copy(update={"max_turns": 1}), pool(1), 2) == "partial"
    assert check(SINGLE, pool(1) | {"turn_limit": 1}, 2) == "partial"
    assert check(SINGLE, pool(1), 1) == "partial"
    assert check(SINGLE, pool(1), 3) == "partial"
    assert check(SINGLE, pool() | {"token_limit": CALL.bound - 1}, 1) == "partial"
    exact = pool(9, SINGLE.global_max_tokens - CALL.bound)
    assert check(SINGLE, exact, 10) == "allow"
    assert check(SINGLE, exact | {"used": exact["used"] + 1}, 10) == "partial"


@pytest.mark.parametrize(
    "field", ["turns", "used", "held", "unknown", "stage_requests", "stage_tokens"]
)
def test_negative_usage_cannot_create_credit(field: str) -> None:
    usage = pool()
    stage = dict(stage_requests=0, stage_tokens=0)
    (stage if field in stage else usage)[field] = -1
    with pytest.raises(ValueError):
        check_model_admission(
            SINGLE, BudgetStage.ANALYSIS, CALL, evidence=PROOF, pool=usage, **stage
        )
