"""离线 provider 以持久化轮次寻址，不靠内存迭代器恢复。"""

import json

from pydantic import TypeAdapter

from concuragent.contracts.agent import Reply
from concuragent.contracts.frame import Frame
from concuragent.contracts.intake import Proposal
from concuragent.contracts.plan import AgentAction, Plan, ToolAction
from concuragent.contracts.run import RunError
from concuragent.storage.journal import Journal

ACTION = TypeAdapter(ToolAction)
AGENT_ACTION = TypeAdapter(AgentAction)


def tool_call(reply: Reply) -> AgentAction:
    args = json.loads(reply.arguments)
    if not isinstance(args, dict) or "tool" in args:
        raise ValueError("invalid_tool_arguments")
    if reply.name == "experiment" and "proposal" in args:
        value = args["proposal"]
        if not isinstance(value, dict):
            raise ValueError("invalid_proposal")
        args["proposal"] = Proposal.model_validate_json(json.dumps(value, allow_nan=False))
    return AGENT_ACTION.validate_python({"tool": reply.name, **args})


async def check_call(
    log: Journal, frame: Frame, action: AgentAction, *, unique: bool = False
) -> None:
    """恢复时重新绑定账本中的原生调用，拒绝只替换帧或调用 ID。"""
    rows = await log.db.execute_fetchall(
        "SELECT reply FROM model_calls WHERE run_id=? AND turn=? AND role=? AND state='settled'",
        (log.id, frame.turn, frame.role),
    )
    try:
        raw = next((row[0] for row in rows), None)
        reply = Reply.model_validate_json(raw) if raw else None
        if (
            reply
            and (reply.call_id or f"call_{frame.turn}") == frame.call_id
            and tool_call(reply) == action
        ):
            if unique and await log.db.execute_fetchall(
                """SELECT 1 FROM model_calls WHERE run_id=? AND turn<? AND state='settled'
                AND json_extract(reply,'$.call_id')=?""",
                (log.id, frame.turn, frame.call_id),
            ):
                raise RunError("duplicate_native_call")
            return
    except ValueError:
        pass
    raise RunError("action_changed")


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
