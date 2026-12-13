"""验证条件独立于模型的自然语言结论。"""

from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.frame import Frame


def assess(spec: AgentSpec, frame: Frame) -> str:
    if spec.goal == "inspect":
        return (
            "cited"
            if any(
                r.tool == "read" and r.after == frame.snapshot and r.path and r.path in frame.answer
                for r in frame.history
            )
            else "missing_citation"
        )
    tests = [r for r in frame.history if r.tool == "test"]
    baseline = [r for r in tests if r.before == frame.origin and r.exit_code == 1 and r.tests_run]
    if not baseline or frame.origin == frame.snapshot:
        return "missing_failure_or_patch"
    if tests[-1].after != frame.snapshot:
        return "retest"
    if not tests[-1].passed or not baseline[0].suite or baseline[0].suite != tests[-1].suite:
        return "unverified_patch"
    return "verified"
