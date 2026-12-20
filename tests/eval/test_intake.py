import copy
import json

import pytest

from concuragent.contracts.run import RunError
from evals.intake import Design, compare


def item(identifier, state, records, verdict=None, phase="first"):
    return dict(
        item_id=identifier,
        module_ref="a" * 64,
        snapshot="b" * 64,
        target="shared write",
        field="points:I",
        phase=phase,
        state=state,
        rounds=records,
        verdict=verdict,
        action="review" if state == "effective" else "handoff",
        limits={"tokens": 30000, "turns": 8, "seconds": 600},
        entries=["e1", "e2"],
    )


def run(number, verdict, dispositions):
    return dict(
        round=number,
        status="completed",
        run_id=f"run-{number}",
        mode="demo",
        wait_ms=700,
        machine_ms=350,
        real_requests=0,
        usage={"used": 100, "unknown": 0},
        evidence=dict(
            verdict=verdict,
            cleanup=True,
            result_ref=f"raw-{number}",
            trials=[{"disposition": v} for v in dispositions],
        ),
    )


def setup(seconds=450):
    entries = [
        item(
            "A",
            "effective",
            [
                run(1, "inconclusive", ("control_ok", "gap")),
                run(2, "not_reproduced", ("control_ok", "review")),
            ],
            "not_reproduced",
        ),
        item(
            "B",
            "unresolved",
            [run(1, "inconclusive", ("control_ok", "handoff"))],
            "inconclusive",
            phase="repeat",
        ),
        item("C", "not_started", []),
    ]
    groups = ("manual", "script", "agent")
    design = Design.model_validate_json(
        json.dumps(
            dict(
                schema_version=1,
                evidence="synthetic",
                truth={"A": "positive", "B": "protected", "C": "positive"},
                arms=[
                    dict(
                        group=g,
                        batch_id=g,
                        timing=[
                            dict(
                                item_id=k,
                                round=n,
                                preparation=seconds,
                                approval=0,
                                correction=0,
                                review=0,
                            )
                            for k, n in [("A", 1), ("A", 2), ("B", 1), ("C", 0)]
                        ],
                    )
                    for g in groups
                ],
            )
        )
    )
    return design, {
        g: dict(batch_id=g, group=g, total=3, effective=3, items=copy.deepcopy(entries))
        for g in groups
    }


def test_denominator_and_quality_on_matched_groups():
    design, batches = setup()
    result = compare(design, batches)
    assert not result["model_effect_measured"]
    for arm in result["arms"]:
        counts = arm["overall"]
        assert counts["effective"] == 1 and counts["planned"] == 3
        assert counts["human_seconds"] == 1800 and counts["effective_per_human_hour"] == 2
        assert counts["positive_misses"] == 1 and counts["known_unresolved"] == 2
        assert counts["protected_false_confirmations"] == 0 and counts["handoffs"] == 1
        assert arm["phases"]["repeat"]["planned"] == 1
        assert [r["round"] for r in arm["rows"]] == [1, 2, 1, 0]


@pytest.mark.parametrize("seconds", [0, None])
def test_unknown_or_zero_effort_does_not_borrow_machine_time(seconds):
    design, batches = setup(seconds)
    result = compare(design, batches)
    for arm in result["arms"]:
        assert arm["overall"]["human_seconds"] == seconds
        assert arm["overall"]["effective_per_human_hour"] is None


def test_changed_budget_and_unplanned_timing_fail_comparison():
    design, batches = setup()
    batches["agent"]["items"][0]["limits"]["tokens"] += 1
    with pytest.raises(RunError, match="unmatched_intake_eval"):
        compare(design, batches)
    design, batches = setup()
    first = design.arms[0]
    invalid = first.model_copy(
        update={"timing": (*first.timing, first.timing[0].model_copy(update={"item_id": "D"}))}
    )
    with pytest.raises(RunError, match="intake_eval_unknown_timing"):
        compare(design.model_copy(update={"arms": (invalid, *design.arms[1:])}), batches)


def test_false_confirmation_and_simulated_model_requests_not_real_gain():
    design, batches = setup()
    reports = batches["agent"]["items"][1]
    reports["state"], reports["verdict"] = "effective", "confirmed"
    reports["rounds"][0] = run(1, "confirmed", ("control_ok", "review"))
    reports["rounds"][0]["real_requests"] = 2
    result = compare(design, batches)
    agent = result["arms"][2]
    assert agent["overall"]["protected_false_confirmations"] == 1
    assert result["model_requests"] == 2 and not result["model_effect_measured"]
