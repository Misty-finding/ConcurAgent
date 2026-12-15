"""持久化前台运行时；每个节点至多推进一个可核对的边。"""

import asyncio
from pathlib import Path

from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import AgentAction, Experiment, Plan, check_tool
from concuragent.contracts.run import RunError
from concuragent.model.plan import decode, packet_cost, scripted_response
from concuragent.runtime.finish import check_goal
from concuragent.storage.artifacts import get
from concuragent.storage.journal import Change
from concuragent.tools.invoke import authorize, invoke, stage
from concuragent.workspace.copy import materialize


async def tick(node: str, frame: Frame, plan: Plan, folder: Path) -> tuple[str, Change]:
    """只修改本轮 Frame，提交失败后由日志重载，不在事务内执行工具。"""
    work = folder / "work"
    change = Change(turn=frame.turn)
    match node:
        case "R01":
            return "R02", change
        case "R02":
            if await asyncio.to_thread(materialize, work) != frame.snapshot:
                raise RunError("stale_workspace")
            return "R03", change
        case "R03":
            return "R04", change
        case "R04":
            frame.packet_units = packet_cost(plan, frame)
            return "R05", change
        case "R05":
            amount = frame.packet_units + len(plan.steps[frame.turn - 1].model_dump_json().encode())
            return "R06", Change(frame.turn, amount)
        case "R06":
            frame.response = scripted_response(plan, frame.turn)
            return "R07", Change(frame.turn, response=frame.response)
        case "R07":
            used = frame.packet_units + len(frame.response.encode())
            return "R08", Change(frame.turn, used)
        case "R08":
            decode(plan, frame)
            return "T01", change
        case "R09":
            if frame.pending is None:
                raise RunError("missing_receipt")
            frame.history.append(frame.pending)
            frame.snapshot = frame.pending.after
            frame.pending = None
            return "R10", change
        case "R10":
            if check_goal(plan, frame):
                if await asyncio.to_thread(materialize, work) != frame.snapshot:
                    raise RunError("stale_workspace")
                frame.outcome = "completed"
                return "R11", change
            frame.turn += 1
            frame.response = frame.patch_ref = frame.expected_after = frame.action_hash = ""
            return "R03", change
        case "R11":
            if frame.outcome == "completed":
                if await asyncio.to_thread(materialize, work) != frame.snapshot:
                    raise RunError("stale_workspace")
            return "END", change
        case "R12":
            if frame.resume_at is None:
                raise RunError("missing_resume_point")
            target, frame.resume_at = frame.resume_at, None
            return target, change

    return await tool_tick(node, frame, plan.goal, folder, decode(plan, frame))


async def tool_tick(
    node: str, frame: Frame, goal: str, folder: Path, action: AgentAction
) -> tuple[str, Change]:
    work = folder / "work"
    change = Change(turn=frame.turn)
    match node:
        case "T01":
            check_tool(action, goal, frame.role == "review", isinstance(action, Experiment))
            return "T02", change
        case "T02":
            await asyncio.to_thread(authorize, work, action, frame, goal)
            return "T03", change
        case "T03":
            await asyncio.to_thread(stage, folder, action, frame, goal)
            return "T04", change
        case "T04":
            if isinstance(action, Experiment):
                raise RunError("missing_job_host")
            frame.pending = await invoke(folder, action, frame, goal)
            return "T05", change
        case "T05" | "T06":
            item = frame.pending
            if item is None or item.turn != frame.turn or item.before != frame.snapshot:
                raise RunError("missing_receipt")
            if item.after != frame.expected_after or item.tool != action.tool:
                raise RunError("invalid_receipt")
            if node == "T05":
                if await asyncio.to_thread(materialize, work) != item.after:
                    raise RunError("stale_workspace")
                raw = await asyncio.to_thread(get, folder / "objects", item.ref)
                return "T06", Change(frame.turn, artifact=(item.ref, len(raw.encode())))
            return "R09", Change(
                frame.turn, receipt=item.model_dump_json(), action_hash=frame.action_hash
            )
        case _:
            raise RunError("unsupported_node")
