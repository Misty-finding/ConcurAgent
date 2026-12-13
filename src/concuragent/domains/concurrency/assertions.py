"""先验收执行质量，再按冻结契约裁定；不把未复现等同安全。"""

from typing import Literal

from concuragent.contracts.run import RunError

from .contracts import Observation, Scenario, Trial


def qualify(
    spec: Scenario, raw: bytes, mode: str, seed: int, attempt_id: str, elapsed: int
) -> Trial:
    try:
        obs = Observation.model_validate_json(raw)
    except ValueError:
        raise RunError("invalid_trial_output") from None
    valid = (
        obs.mode == mode
        and obs.seed == seed
        and obs.initial == 0
        and obs.completed == spec.requests
        and obs.hits == spec.requests
        and obs.threads == (1 if mode == "serial" else spec.threads)
    )
    verdict: Literal["passed", "violated"] = "passed" if obs.actual == spec.requests else "violated"
    return Trial(
        **obs.model_dump(),
        attempt_id=attempt_id,
        elapsed_ms=elapsed,
        verdict=verdict if valid else "invalid",
    )


def schedule(spec: Scenario) -> list[tuple[str, int]]:
    return [("serial", 0), ("outer", 0), ("plain", 0), *(("controlled", s) for s in spec.seeds)]


def evaluate(spec: Scenario, trials: list[Trial]) -> Literal["passed", "violated"]:
    if [(t.mode, t.seed) for t in trials] != schedule(spec):
        raise RunError("missing_trials")
    if any(t.verdict == "invalid" for t in trials):
        raise RunError("invalid_observation")
    if any(t.verdict != "passed" for t in trials[:2]):
        raise RunError("failed_control")
    return "violated" if any(t.verdict == "violated" for t in trials[2:]) else "passed"
