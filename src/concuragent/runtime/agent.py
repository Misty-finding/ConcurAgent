"""与脚本共用事务推进与 T01–T06 的自主模型路径。"""

import asyncio
import time
from dataclasses import dataclass
from pathlib import Path

from concuragent.app.bindings import experiments
from concuragent.budget.remote import Charge, Request, account
from concuragent.context.compact import build
from concuragent.contracts.agent import AgentSpec, Reply
from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import Edit, Experiment, Test, check_tool
from concuragent.contracts.run import RunError
from concuragent.memory.facts import recall
from concuragent.model.plan import AGENT_ACTION as ACTION
from concuragent.model.plan import check_call, tool_call
from concuragent.model.responses import Responses
from concuragent.model.stream import Delta
from concuragent.policy.approvals import identity, require
from concuragent.reports import diagnosis
from concuragent.runtime.cancel import check_cancel, interruptible
from concuragent.runtime.tick import tool_tick
from concuragent.storage.artifacts import digest, get, put
from concuragent.storage.journal import Change, Journal
from concuragent.verification.checks import assess
from concuragent.workspace.copy import materialize


@dataclass
class Agent:
    log: Journal
    spec: AgentSpec
    folder: Path
    provider: Responses
    emit: Delta
    project: str
    deadline: float

    async def send(self, frame: Frame) -> None:
        payload = (await asyncio.to_thread(get, self.folder / "objects", frame.packet_ref)).encode()
        ticket = Request(self.log.db, self.log.id, frame.turn)
        reply = await ticket.claim(payload)
        if reply is None:
            start = time.monotonic()
            try:
                async with asyncio.timeout(max(0, self.deadline - time.time())):
                    reply = await interruptible(
                        self.log,
                        self.provider.send(
                            self.spec, payload, f"{self.log.id}-{frame.turn}", self.emit
                        ),
                    )
            except (RunError, TimeoutError, asyncio.CancelledError):
                await ticket.finish(None, int((time.monotonic() - start) * 1000))
                raise
            await ticket.finish(reply, int((time.monotonic() - start) * 1000))
        frame.response = reply.model_dump_json()

    def retry(self, frame: Frame, reason: str) -> str:
        if frame.correction_used:
            raise RunError(reason)
        frame.correction_used = True
        frame.feedback = (
            "read the requested file and cite its exact path"
            if reason == "missing_citation"
            else reason
        )
        return self.next_turn(frame)

    def next_turn(self, frame: Frame) -> str:
        frame.turn += 1
        frame.response = frame.approved_hash = frame.patch_ref = frame.expected_after = ""
        frame.auto_test = False
        return "R03"

    def decode(self, frame: Frame) -> str:
        reply = Reply.model_validate_json(frame.response)
        if reply.failed:
            return self.retry(frame, reply.failed)
        if not reply.name:
            if frame.role == "review":
                frame.review = reply.text
                return "V04"
            frame.answer = reply.text
            return "V01"
        try:
            action = tool_call(reply)
        except ValueError:
            return self.retry(frame, "invalid_tool_arguments")
        check_tool(action, self.spec.goal, frame.role == "review", self.spec.experimental)
        frame.feedback = ""
        frame.call_id = reply.call_id or f"call_{frame.turn}"
        frame.response = action.model_dump_json()
        return "T01"

    async def step(self, node: str, f: Frame) -> tuple[str, Change]:
        db, key = self.log.db, self.log.id
        turn = f.turn
        empty = Change(turn)
        # 取消发生在后台运行时，先签收 worker 的终态和清理证据。R10 之前
        # 不启动任何新动作，停止标志也不会触发下一轮模型请求。
        diagnosing = self.spec.goal == "diagnose"
        collecting = (self.spec.business or diagnosing) and (
            (node == "R12" and f.waiting == "job")
            or (node in {"T05", "T06", "R09"} and f.pending and f.pending.tool == "experiment")
        )
        if node != "R11" and not collecting:
            await check_cancel(self.log)
            if time.time() > self.deadline:
                raise RunError("deadline")
        work = self.folder / "work"
        if node in {"R03", "R04", "T02", "V01", "V04"}:
            if await asyncio.to_thread(materialize, work) != f.snapshot:
                raise RunError("stale_workspace")
        match node:
            case "R01":
                return "R02", empty
            case "R02":
                return "R03", empty
            case "R03":
                if f.stalls >= 2:
                    raise RunError("no_progress")
                return "R04", empty
            case "R04":
                self.provider.headers(self.spec)
                f.notes = (
                    []
                    if self.spec.matrix or self.spec.intake
                    else await recall(db, self.project, work)
                )
                remaining = (await account(db, key))["remaining"]
                payload = await asyncio.to_thread(
                    build, self.spec, f, self.folder, min(self.spec.window, remaining)
                )
                f.packet_ref = await asyncio.to_thread(
                    put, self.folder / "objects", payload.decode()
                )
                return "R05", empty
            case "R05":
                raw = await asyncio.to_thread(get, self.folder / "objects", f.packet_ref)
                return "R06", Change(
                    turn, charge=Charge(turn, f.role, raw.encode(), self.spec.max_output)
                )
            case "R06":
                await self.send(f)
                return "R07", empty
            case "R07":
                pool = await account(db, key)
                if pool["remaining"] < 0:
                    raise RunError("usage_overrun")
                return "R08", empty

            case "R08":
                return self.decode(f), empty
            case "R09":
                if not f.pending:
                    raise RunError("missing_receipt")
                r = f.pending
                repeated = any(
                    x.ref == r.ref and x.after == r.after and x.tool == r.tool for x in f.history
                )
                f.stalls = f.stalls + 1 if repeated else 0
                f.snapshot = r.after
                f.history.append(r)
                if not f.auto_test:
                    f.last_call = f.response
                    f.last_call_id = f.call_id
                f.pending = None
                if r.tool == "edit":
                    f.verification = "stale"
                return "R10", empty
            case "R10":
                if self.spec.intake and f.history[-1].tool == "experiment":
                    return "V03", empty
                return ("V01" if f.auto_test else self.next_turn(f)), empty
            case "V01":
                if diagnosing:
                    # 只读诊断也能交付缺口。旧契约没有获批的独立补证槽。
                    if not any(r.tool == "read" for r in f.history):
                        return self.retry(f, "missing_citation"), empty
                    return (
                        "V03" if any(r.tool == "experiment" for r in f.history) else "V02"
                    ), empty
                f.verification = (
                    experiments.assess(f, business=bool(self.spec.business))
                    if self.spec.experimental and self.spec.goal == "repair"
                    else assess(self.spec, f)
                )
                if f.verification == "missing_citation":
                    return self.retry(f, "missing_citation"), empty
                if f.verification == "retest" and not f.check_requested:
                    return "V02", empty
                if f.verification not in {"cited", "verified"} and not (
                    self.spec.business
                    and f.verification == "not_reproduced"
                    and f.snapshot == f.origin
                ):
                    raise RunError(f.verification)
                return ("V03" if self.spec.review else "V04"), empty
            case "V02":
                if diagnosing:
                    return "V03", empty
                f.check_requested = f.auto_test = True
                f.response = (
                    Experiment(hypothesis="Repeat original contract on the patch")
                    if self.spec.experimental
                    else Test()
                ).model_dump_json()
                return "T01", empty
            case "V03":
                if diagnosing:
                    await diagnosis.verify(self.log, self.folder, self.spec, f)
                    return "V04", empty
                f.role = "review"
                f.last_call = f.last_call_id = ""
                f.review_start = len(f.history)
                f.feedback = ""
                return self.next_turn(f), empty
            case "V04":
                if diagnosing:
                    await diagnosis.verify(self.log, self.folder, self.spec, f, publish=True)
                elif self.spec.review and f.review.split(maxsplit=1)[:1] != ["PASS"]:
                    raise RunError("review_revise")
                f.outcome = "completed"
                return "R11", empty
            case "R11":
                if (
                    f.outcome == "completed"
                    and await asyncio.to_thread(materialize, work) != f.snapshot
                ):
                    raise RunError("stale_workspace")
                return "END", empty
            case "R12":
                if f.waiting == "job":
                    if self.spec.intake and await db.execute_fetchall(
                        "SELECT 1 FROM jobs WHERE id=? AND state='cancelled'", (f.job_id,)
                    ):
                        raise RunError("cancelled")
                    try:
                        return "T05", await experiments.collect(self.log, f, self.folder, self.spec)
                    except ValueError as exc:
                        raise RunError("invalid_evidence") from exc
                f.waiting = ""
                target, f.resume_at = f.resume_at, None
                if not target:
                    raise RunError("missing_resume_point")
                return target, empty

        try:
            action = ACTION.validate_json(f.response)
        except ValueError as exc:
            raise RunError("invalid_tool_arguments") from exc
        if node in {"T01", "T02", "T03", "T04"}:
            if self.spec.experimental:
                try:
                    experiments.check(self.spec, f, action)
                except RunError as exc:
                    from concuragent.domains.concurrency.intake.agent import CORRECTABLE

                    if self.spec.intake and node == "T01" and str(exc) in CORRECTABLE:
                        await check_call(self.log, f, action, unique=True)
                        return self.retry(f, str(exc)), empty
                    raise
            else:
                check_tool(action, self.spec.goal, f.role == "review", False)
            if diagnosing:
                await check_call(self.log, f, action, unique=bool(self.spec.intake))
        if node in {"T02", "T03", "T04"}:
            restricted = (isinstance(action, Edit) and not f.allow_edit) or (
                isinstance(action, (Test, Experiment)) and (diagnosing or not f.allow_test)
            )
            if restricted:
                if self.spec.matrix or self.spec.collect_jvm or self.spec.intake:
                    try:
                        f.experiment_plan = await asyncio.to_thread(
                            experiments.freeze, self.folder, self.spec, f
                        )
                    except RunError as exc:
                        from concuragent.domains.concurrency.intake.agent import CORRECTABLE

                        if (
                            self.spec.intake
                            and node == "T02"
                            and not f.experiment_plan
                            and str(exc) in CORRECTABLE
                        ):
                            return self.retry(f, str(exc)), empty
                        raise
                if self.spec.intake:
                    from concuragent.domains.concurrency.intake.evidence import JobProfile
                    from concuragent.storage.intake import bind_plan

                    await bind_plan(
                        db, key, JobProfile.model_validate_json(f.experiment_plan).plan_ref
                    )
                ticket = identity(self.spec, key, turn, f.snapshot, f.response, f.experiment_plan)
                if not await require(db, key, turn, ticket):
                    f.waiting = "approval"
                    f.resume_at = "T02"
                    return "R12", empty
                f.approved_hash = ticket
        if self.spec.experimental and isinstance(action, Experiment) and node == "T04":
            if f.action_hash != digest((f.snapshot + action.model_dump_json()).encode()):
                raise RunError("action_changed")
            await experiments.submit(self.log, f, self.spec, folder=self.folder)
            return "R12", empty
        return await tool_tick(node, f, self.spec.goal, self.folder, action)
