"""P1 的完成条件由工具事实决定。"""

from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import Plan, Test
from concuragent.contracts.run import RunError


def check_goal(plan: Plan, frame: Frame) -> bool:
    """成功修改必须绑定同一测试集在修复前后的不同版本。"""
    step = plan.steps[frame.turn - 1]
    last = frame.history[-1]
    if isinstance(step, Test):
        expected = 0 if step.expected == "pass" else 1
        if last.exit_code != expected or not last.tests_run:
            raise RunError("test_failed" if last.exit_code == 1 else "unexpected_test_result")
    if frame.turn < len(plan.steps):
        return False
    if plan.goal == "repair":
        tests = [r for r in frame.history if r.tool == "test"]
        failed = [r for r in tests if r.before == frame.origin and r.exit_code == 1]
        if not failed or frame.origin == frame.snapshot:
            raise RunError("missing_failure_or_patch")
        if tests[-1].after != frame.snapshot or not tests[-1].passed:
            raise RunError("unverified_patch")
        if failed[0].tests_run != tests[-1].tests_run:
            raise RunError("test_count_changed")
        if not failed[0].suite or failed[0].suite != tests[-1].suite:
            raise RunError("test_suite_changed")
    elif not any(r.tool == "read" for r in frame.history):
        raise RunError("missing_evidence")
    return True
