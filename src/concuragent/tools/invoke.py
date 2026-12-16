"""可恢复的工具管线：授权、准备、对账执行、归档与回执。"""

import asyncio
import os
from pathlib import Path

from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import (
    AgentAction,
    Edit,
    Experiment,
    Read,
    Receipt,
    Study,
    Test,
    ToolAction,
    check_tool,
)
from concuragent.contracts.run import RunError
from concuragent.contracts.tools import ReadRequest
from concuragent.execution.local import run_tests
from concuragent.policy.paths import resolve_source
from concuragent.storage.artifacts import digest, get, publish, put
from concuragent.tools.edit import apply, prepare
from concuragent.tools.read import read_source
from concuragent.workspace.copy import materialize


def page(text: str, start: int, lines: int) -> str:
    """使用工具回执中的行号分页，拒绝不存在的起点。"""
    parts = text.splitlines() or [""]
    if not (1 <= start <= len(parts) and 1 <= lines <= 80):
        raise RunError("invalid_range")
    return "\n".join(parts[start - 1 : start - 1 + lines])


def authorize(work: Path, action: AgentAction, frame: Frame, goal: str = "repair") -> None:
    check_tool(action, goal, frame.role == "review", isinstance(action, Experiment))
    if isinstance(action, (Read, Edit)):
        resolve_source(work, action.path)
    if isinstance(action, Edit):
        if not frame.allow_edit and not frame.approved_hash:
            raise RunError("edit_not_authorized")
        if not any(
            r.tool == "read" and r.path == action.path and r.after == frame.snapshot
            for r in frame.history
        ):
            raise RunError("read_before_edit")
    if isinstance(action, Test) and not frame.allow_test and not frame.approved_hash:
        raise RunError("test_not_authorized")


def stage(folder: Path, action: AgentAction, frame: Frame, goal: str = "repair") -> None:
    """T03 冻结请求和补丁预期结果。先提交本步状态，再触碰工作副本。"""
    check_tool(action, goal, frame.role == "review", isinstance(action, Experiment))
    work = folder / "work"
    if materialize(work) != frame.snapshot:
        raise RunError("stale_workspace")
    frame.action_hash = digest((frame.snapshot + action.model_dump_json()).encode())
    frame.expected_after = frame.snapshot
    if isinstance(action, Edit):
        path, data, patch = prepare(work, action)
        frame.expected_after = materialize(work, replacement=(path, data))
        frame.patch_ref = put(folder / "objects", patch)


def record(folder: Path, frame: Frame, action: ToolAction, text: str) -> Receipt:
    ref = put(folder / "objects", text)
    return Receipt(
        turn=frame.turn,
        tool=action.tool,
        before=frame.snapshot,
        after=frame.expected_after,
        ref=ref,
        preview=text[:300],
    )


def _test_once(folder: Path, frame: Frame, action: Test) -> Receipt:
    """启动意图存在但无完整回执时，绝不隐式重跑未知外部动作。"""
    saved = folder / f"test-{frame.turn}.json"
    intent = folder / f"test-{frame.turn}.started"
    if saved.exists():
        return Receipt.model_validate_json(saved.read_bytes())
    try:
        with intent.open("xb") as stream:
            stream.write(frame.action_hash.encode())
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError as exc:
        raise RunError("unknown_test_effect") from exc
    code, count, log, suite = run_tests(folder / "work", frame.snapshot)
    receipt = record(folder, frame, action, log).model_copy(
        update={"exit_code": code, "tests_run": count, "passed": code == 0, "suite": suite}
    )
    publish(saved, receipt.model_dump_json().encode())
    return receipt


async def invoke(folder: Path, action: ToolAction, frame: Frame, goal: str = "repair") -> Receipt:
    """T04 只执行已冻结的动作。重启时比对 T03 保存的前、后摘要。"""
    check_tool(action, goal, frame.role == "review", False)
    work = folder / "work"
    objects = folder / "objects"
    current = await asyncio.to_thread(materialize, work)
    if digest((frame.snapshot + action.model_dump_json()).encode()) != frame.action_hash:
        raise RunError("action_changed")
    if isinstance(action, Edit):
        if current == frame.snapshot:
            await asyncio.to_thread(apply, work, action, frame.expected_after)
        elif current != frame.expected_after:
            raise RunError("unknown_edit_effect")
        patch = await asyncio.to_thread(get, objects, frame.patch_ref)
        return Receipt(
            turn=frame.turn,
            tool="edit",
            path=action.path,
            before=frame.snapshot,
            after=frame.expected_after,
            ref=frame.patch_ref,
            preview=patch[:300],
        )
    if current != frame.snapshot:
        raise RunError("stale_workspace")
    if isinstance(action, Read):
        source = await read_source(
            work, ReadRequest(path=action.path, start=action.start, end=action.end)
        )
        receipt = await asyncio.to_thread(record, folder, frame, action, source.text)
        return receipt.model_copy(
            update={"path": source.path, "start": source.start, "end": source.end}
        )
    if isinstance(action, Test):
        return await asyncio.to_thread(_test_once, folder, frame, action)
    if isinstance(action, Study):
        from concuragent.app.bindings import study_page

        text = await asyncio.to_thread(study_page, folder, frame.study_ref, frame.snapshot, action)
        return await asyncio.to_thread(record, folder, frame, action, text)
    if action.turn > len(frame.history):
        raise RunError("unknown_receipt")
    raw = await asyncio.to_thread(get, objects, frame.history[action.turn - 1].ref)
    return await asyncio.to_thread(
        record, folder, frame, action, page(raw, action.start, action.lines)
    )
