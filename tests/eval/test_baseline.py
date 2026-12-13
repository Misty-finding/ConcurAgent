"""历史验收记录独立校准，不使用新系统的预算计算。"""

from pathlib import Path

import pytest

from evals.baseline import replay


def test_frozen_costs_and_control_groups() -> None:
    result = replay()
    assert result["required_by_stage"] == {
        "experiment_plan": 18434,
        "audit": 26462,
        "trace_analysis": 24011,
    }
    assert result["peak"] == 26462
    assert result["audit_shortfall"] == 1443
    assert result["preflight_required"] == 92000
    assert result["actual_tokens"] == 13152
    assert result["model_seconds"] == 80.64
    assert result["counter_trials_per_variant"] == 3
    assert result["counter"] == {"buggy": 0, "fixed": 3}


def test_modified_sample_is_not_silently_accepted(tmp_path: Path) -> None:
    sample = tmp_path / "other.json"
    sample.write_bytes(b"{}")
    with pytest.raises(ValueError, match="baseline_changed"):
        replay(sample)
