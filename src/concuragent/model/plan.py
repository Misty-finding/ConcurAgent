"""离线 provider 以持久化轮次寻址，不靠内存迭代器恢复。"""

from pydantic import TypeAdapter

from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import AgentAction, Plan, ToolAction
from concuragent.contracts.run import RunError

ACTION = TypeAdapter(ToolAction)
AGENT_ACTION = TypeAdapter(AgentAction)


def packet_cost(plan: Plan, frame: Frame) -> int:
    """模拟输入单位：固定目标、动作和上一次实际观测的 UTF-8 字节数。"""
    previous = frame.history[-1].preview if frame.history else ""
    step = plan.steps[frame.turn - 1]
    return len((plan.goal + step.model_dump_json() + previous).encode())


def scripted_response(plan: Plan, turn: int) -> str:
    if turn < 1 or turn > len(plan.steps):
        raise RunError("script_exhausted")
    return plan.steps[turn - 1].model_dump_json()


def decode(plan: Plan, frame: Frame) -> ToolAction:
    """固定脚本只能要求当前轮的已登记动作，不能更改文件或权限。"""
    action = ACTION.validate_json(frame.response)
    if action != plan.steps[frame.turn - 1]:
        raise RunError("action_changed")
    return action
