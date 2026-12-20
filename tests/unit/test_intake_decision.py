from dataclasses import replace

import pytest

from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.intake.decision import Observation, decide
from concuragent.domains.concurrency.intake.receipts import AttemptReceipt

PLAN, RUN, SNAPSHOT, BUILD, REF = "a" * 64, "1" * 32, "b" * 64, "c" * 64, "d" * 64
BASE = dict(
    snapshot=SNAPSHOT,
    plan_ref=PLAN,
    run_id=RUN,
    round_no=1,
    entries=("e1", "e2"),
    tokens=9000,
    turns=3,
    seconds=3,
    cancelled=False,
)


def proof(**extra):
    core = dict(
        schema_version=1,
        run_id=RUN,
        job_id="2" * 32,
        plan_ref=PLAN,
        entry_id="e1",
        execution="returned",
        quality="eligible",
        cleanup="done",
        reason="verified",
        raw_ref=REF,
    )
    left = AttemptReceipt(**core, mode="control", attempt_id="3" * 32, coverage="not_checked")
    right = AttemptReceipt(**core, mode="capture", attempt_id="4" * 32, coverage="not_covered")
    return Observation(
        SNAPSHOT,
        PLAN,
        RUN,
        REF,
        (left, right.model_copy(update=extra)),
        (BUILD, BUILD),
        "target_not_covered",
    )


@pytest.mark.parametrize(
    ("change", "receipt", "action"),
    [
        ({}, {}, "propose_followup"),
        ({"cancelled": True}, {"cleanup": "pending"}, "reconcile"),
        ({"outstanding": True}, {}, "reconcile"),
        ({"cancelled": True}, {}, "stop"),
        ({}, {"quality": "incomplete"}, "handoff"),
        ({}, {"coverage": "covered"}, "review"),
        ({"round_no": 2}, {}, "handoff"),
        ({"entries": ("e1",)}, {}, "handoff"),
        ({"tokens": 0}, {}, "handoff"),
        ({"turns": 0}, {}, "handoff"),
        ({"seconds": 0}, {}, "handoff"),
    ],
)
def test_priority(change, receipt, action):
    result = decide(proof(**receipt), **(BASE | change))
    assert result.action == action and result.previous_ref == REF


def test_binding_mismatch_not_actionable():
    with pytest.raises(RunError, match="intake_round_mismatch"):
        decide(replace(proof(), builds=(BUILD, "3" * 64)), **BASE)
    with pytest.raises(RunError, match="intake_round_mismatch"):
        decide(proof(), **(BASE | {"snapshot": "5" * 64}))


def test_no_evidence_and_engine_failure_do_not_authorize_followup():
    assert decide(None, **BASE).action == "handoff"
    assert decide(None, **BASE, outstanding=True).action == "reconcile"
    assert decide(None, **(BASE | {"cancelled": True})).action == "stop"
    assert decide(replace(proof(), analysis_reason="engine_missing"), **BASE).action == "handoff"
    assert decide(replace(proof(), builds=(None, None)), **BASE).action == "handoff"


def test_engine_cleanup_failure_for_covered_target_requires_reconciliation():
    result = decide(
        replace(
            proof(coverage="covered"),
            analysis_reason="engine_cleanup_unverified",
            cleanup_complete=False,
        ),
        **BASE,
    )
    assert result.action == "reconcile" and result.previous_ref == REF
