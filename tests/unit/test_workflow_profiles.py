import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from concuragent.contracts.profiles import (
    BudgetProfile,
    JdkPreflightInput,
    JdkPreflightResult,
    JdkProfile,
    StageBudget,
    check_stage_admittance,
    compatibility_matrix,
    full_module_budget,
    jdk8_runtime_profile,
    jdk17_bytecode8_profile,
    load_budget_profiles,
    load_jdk_profiles,
    preflight_jdk,
    single_entry_m1a_budget,
)
from concuragent.contracts.workflow import BudgetStage

CONFIG_DIR = Path(__file__).resolve().parents[2] / "configs/workflow"
DIGEST = "sha256:" + "a" * 64


def test_budget_profiles_from_checked_in_config() -> None:
    single, full = load_budget_profiles()
    assert (single.profile_id, full.profile_id) == ("single-entry-m1a", "full-module")
    for profile, totals, allocations in (
        (single, (12, 40_000, 12, 1), ((2, 6), (2, 6), (2, 6), (3, 12), (2, 6), (1, 4))),
        (full, (24, 78_000, 24, 6), ((6, 18), (4, 12), (4, 12), (5, 20), (4, 12), (1, 4))),
    ):
        assert (
            profile.global_max_requests,
            profile.global_max_tokens,
            profile.max_turns,
            profile.max_modules,
        ) == totals
        model_stages = (
            BudgetStage.STRUCTURE,
            BudgetStage.SCENARIO,
            BudgetStage.INSTRUMENTATION,
            BudgetStage.ANALYSIS,
            BudgetStage.REVIEW,
            BudgetStage.EXCEPTION_RESERVE,
        )
        by_stage = {budget.stage: budget for budget in profile.stages}
        assert set(by_stage) == set(BudgetStage)
        for stage, (requests, thousands) in zip(model_stages, allocations, strict=True):
            assert (by_stage[stage].max_requests, by_stage[stage].max_tokens) == (
                requests,
                thousands * 1000,
            )
        for stage in set(BudgetStage) - set(model_stages):
            assert (by_stage[stage].max_requests, by_stage[stage].max_tokens) == (0, 0)
        assert BudgetProfile.model_validate_json(profile.model_dump_json()) == profile
        for budget in profile.stages:
            assert StageBudget.model_validate_json(budget.model_dump_json()) == budget


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("global_max_requests", 13, "global_max_requests"),
        ("global_max_tokens", 40_001, "global_max_tokens"),
        ("allow_borrowing", True, "borrowing"),
        ("allow_borrowing", 0, "boolean"),
        ("max_modules", 0, "greater than or equal"),
        ("stages", [], "exactly once"),
    ],
)
def test_rejects_inconsistent_budget_profile(field: str, value: object, message: str) -> None:
    payload = single_entry_m1a_budget().model_dump(mode="json") | {field: value}
    with pytest.raises(ValidationError, match=message):
        BudgetProfile.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize("field", ["max_requests", "max_tokens"])
def test_rejects_model_spend_in_deterministic_stage(field: str) -> None:
    payload = single_entry_m1a_budget().model_dump(mode="json")
    next(item for item in payload["stages"] if item["stage"] == "build")[field] = 1
    with pytest.raises(ValidationError, match="deterministic stage build"):
        BudgetProfile.model_validate_json(json.dumps(payload))


def test_rejects_duplicate_stage() -> None:
    payload = full_module_budget().model_dump(mode="json")
    payload["stages"].append(payload["stages"][0])
    with pytest.raises(ValidationError, match="exactly once"):
        BudgetProfile.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize(
    ("requests", "tokens", "expected"),
    [
        (1, 11_999, "allow"),
        (3, 0, "partial"),
        (4, 1, "partial"),
        (0, 12_000, "partial"),
        (0, 12_001, "partial"),
    ],
)
def test_stage_admission(requests: int, tokens: int, expected: str) -> None:
    profile = single_entry_m1a_budget()
    assert (
        check_stage_admittance(
            profile, BudgetStage.ANALYSIS, requests, tokens, {"trace_quality", "trial_results"}
        )
        == expected
    )


def test_missing_evidence_takes_priority_over_exhaustion() -> None:
    profile = single_entry_m1a_budget()
    assert (
        check_stage_admittance(profile, BudgetStage.ANALYSIS, 4, 13_000, {"trace_quality"})
        == "blocked_needs_evidence"
    )
    assert (
        check_stage_admittance(profile, BudgetStage.EXCEPTION_RESERVE, 0, 0, set())
        == "blocked_needs_evidence"
    )


def test_deterministic_stage_can_only_run_without_model_spend() -> None:
    profile = single_entry_m1a_budget()
    assert check_stage_admittance(profile, BudgetStage.RUN, 0, 0, ()) == "allow"
    assert check_stage_admittance(profile, BudgetStage.RUN, 1, 0, ()) == "blocked"
    assert check_stage_admittance(profile, BudgetStage.RUN, 0, 1, ()) == "blocked"


@pytest.mark.parametrize(
    ("stage_limit", "global_limit"),
    [("max_requests", "global_max_requests"), ("max_tokens", "global_max_tokens")],
)
def test_model_stage_without_either_allowance_blocks(stage_limit: str, global_limit: str) -> None:
    payload = single_entry_m1a_budget().model_dump(mode="json")
    budget = next(item for item in payload["stages"] if item["stage"] == "analysis")
    payload[global_limit] -= budget[stage_limit]
    budget[stage_limit] = 0
    profile = BudgetProfile.model_validate_json(json.dumps(payload))
    assert (
        check_stage_admittance(
            profile, BudgetStage.ANALYSIS, 0, 0, {"trace_quality", "trial_results"}
        )
        == "partial"
    )


@pytest.mark.parametrize(("requests", "tokens"), [(-1, 0), (0, -1)])
def test_negative_usage_cannot_restore_budget(requests: int, tokens: int) -> None:
    with pytest.raises(ValueError, match="nonnegative"):
        check_stage_admittance(
            single_entry_m1a_budget(), BudgetStage.ANALYSIS, requests, tokens, ()
        )


def test_jdk_profile_and_successful_preflight_roundtrip() -> None:
    profile, java8 = load_jdk_profiles()
    assert java8 == jdk8_runtime_profile()
    assert compatibility_matrix()[java8.profile_id].profile == java8
    assert profile.profile_id == "jdk17-bytecode8"
    assert (profile.compile_jdk, profile.target_bytecode, profile.class_major) == (17, 8, 52)
    assert (profile.runtime_jdk, profile.tool_jdk, profile.rapid_jdk) == (17, 21, "17/21")
    assert profile.java8_runtime_evidence is False
    assert profile.image_digest is None
    assert profile.unsupported_jvm_flags == ("MaxPermSize", "PrintGCDateStamps")
    assert JdkProfile.model_validate_json(profile.model_dump_json()) == profile
    observations = JdkPreflightInput(
        observed_class_major=52,
        observed_jvm_flags=("-Xmx512m", "-Dexample=MaxPermSize", "-XX:+PrintGCDateStampsExtra"),
        image_digest=DIGEST,
    )
    assert JdkPreflightInput.model_validate_json(observations.model_dump_json()) == observations
    result = preflight_jdk(
        profile, observations.observed_class_major, observations.observed_jvm_flags, DIGEST
    )
    assert result.status == "ok"
    assert result.reasons == ()
    assert result.java8_runtime_evidence is False
    assert "Java 8 runtime" in result.evidence_disclaimer
    assert JdkPreflightResult.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize("major", [55, 61, None])
def test_jdk_preflight_rejects_wrong_or_missing_class_major(major: int | None) -> None:
    result = preflight_jdk(jdk17_bytecode8_profile(), major, (), DIGEST)
    assert result.status == "blocked"
    assert result.reasons == (f"class_major_mismatch: expected 52, observed {major}",)


def test_jdk_preflight_reports_each_legacy_flag() -> None:
    flags = ("-XX:MaxPermSize=256m", "-XX:+PrintGCDateStamps", "-XX:-PrintGCDateStamps")
    result = preflight_jdk(jdk17_bytecode8_profile(), 52, flags, DIGEST)
    assert result.status == "blocked"
    assert result.reasons == (
        "unsupported_jvm_flag: MaxPermSize",
        "unsupported_jvm_flag: PrintGCDateStamps",
    )


@pytest.mark.parametrize("digest", [None, "concuragent-maven:17", "sha256:a", DIGEST + "\n"])
def test_jdk_preflight_rejects_unlocked_image(digest: str | None) -> None:
    result = preflight_jdk(jdk17_bytecode8_profile(), 52, (), digest)
    assert result.status == "blocked"
    assert result.reasons == ("image_digest_unlocked",)


def test_jdk_preflight_requires_match_when_profile_pins_image() -> None:
    payload = jdk17_bytecode8_profile().model_dump() | {"image_digest": DIGEST}
    profile = JdkProfile.model_validate(payload)
    assert preflight_jdk(profile, 52, (), DIGEST).status == "ok"
    result = preflight_jdk(profile, 52, (), "sha256:" + "b" * 64)
    assert result.status == "blocked"
    assert result.reasons == ("image_digest_mismatch",)


def test_jdk_preflight_cannot_produce_runtime_evidence() -> None:
    result = preflight_jdk(jdk8_runtime_profile(), 52, (), DIGEST)
    assert result.status == "ok"
    assert result.java8_runtime_evidence is False


@pytest.mark.parametrize(
    ("overrides", "message"),
    [({"class_major": 61}, "target_bytecode"), ({"java8_runtime_evidence": True}, "runtime_jdk")],
)
def test_jdk_profile_rejects_contradictions(overrides: dict[str, object], message: str) -> None:
    payload = jdk17_bytecode8_profile().model_dump() | overrides
    with pytest.raises(ValidationError, match=message):
        JdkProfile.model_validate(payload)


@pytest.mark.parametrize("filename", ["budget-profiles.json", "jdk-profiles.json"])
def test_valid_but_altered_config_is_rejected(filename: str, tmp_path: Path) -> None:
    path = tmp_path / filename
    payload = json.loads((CONFIG_DIR / filename).read_text(encoding="utf-8"))
    if filename.startswith("budget"):
        payload[0]["max_turns"] -= 1
        load = load_budget_profiles
    else:
        payload[0]["tool_jdk"] += 1
        load = load_jdk_profiles
    path.write_text(json.dumps(payload), encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="differs from"):
        load(path)
