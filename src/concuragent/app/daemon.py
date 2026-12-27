"""一个受限项目的前台守护进程；任务生命周期独立于客户端连接。"""

import asyncio
import json
from contextlib import AsyncExitStack
from pathlib import Path
from uuid import uuid4

from concuragent.api.auth import BffConfig
from concuragent.api.service import serve_bff
from concuragent.app.control import approve, cancel, sessions
from concuragent.app.intake_rpc import IntakeRPC
from concuragent.app.intake_service import Planner
from concuragent.app.workflow_browser import BrowserWorkflow
from concuragent.app.workflow_service import (
    ManagedWorkflow,
    WorkflowConfig,
    validate_outputs,
    wait_quiescent,
)
from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.run import RunError
from concuragent.model.responses import Responses
from concuragent.reports.experiment import report
from concuragent.reports.session import query
from concuragent.runtime.session import execute
from concuragent.runtime.start import start_agent
from concuragent.storage.db import database
from concuragent.storage.jobs import JobStore
from concuragent.storage.lock import writer
from concuragent.transport.rpc import Data, Server
from concuragent.workflow import M1aDeps
from concuragent.workflow.startup import recover_workflow_runs

_WORK_MUTATIONS = {
    "run.start",
    "run.resume",
    "run.cancel",
    "approval.resolve",
    "intake.preview",
    "intake.submit",
    "intake.advance",
    "intake.decide",
    "intake.cancel",
}


class Core:
    def __init__(
        self,
        home: Path,
        root: Path,
        model: str,
        url: str,
        tokens: int,
        turns: int,
        provider: Responses | None = None,
        *,
        intake_root: Path | None = None,
        intake_execute: bool = False,
        intake_model: bool = False,
        workflow: WorkflowConfig | None = None,
        workflow_deps: M1aDeps | None = None,
    ) -> None:
        self.home = home
        self.root = root.resolve()
        self.model = model
        self.url = url
        self.tokens = tokens
        self.turns = turns
        self.provider = provider
        self.pending: dict[str, asyncio.Task[None]] = {}
        self.stream: dict[str, str] = {}
        self.errors: dict[str, str] = {}
        self.lock = asyncio.Lock()
        self._admission = asyncio.Lock()
        self.ready = asyncio.Event()
        self._inflight: set[asyncio.Task[None]] = set()
        self.workflow = (
            ManagedWorkflow(home, self.root, workflow, workflow_deps) if workflow else None
        )
        if intake_model and (not intake_execute or url == "https://offline.invalid"):
            raise RunError("intake_requires_explicit_model")
        self.intake = (
            IntakeRPC(
                home,
                intake_root,
                execution=intake_execute,
                model=Planner(model, url, False) if intake_model else None,
                tokens=tokens,
                turns=turns,
            )
            if intake_root is not None
            else None
        )

    async def _drive(self, key: str) -> None:
        def delta(text: str) -> None:
            self.stream[key] = (self.stream.get(key, "") + text)[-4096:]

        try:
            await execute(self.home, key, provider=self.provider, emit=delta)
        except (OSError, RunError, ValueError) as exc:
            self.errors[key] = str(exc) if isinstance(exc, RunError) else "worker_failed"
        finally:
            self.pending.pop(key, None)
            self.stream.pop(key, None)

    def launch(self, key: str) -> None:
        if key not in self.pending:
            self.errors.pop(key, None)
            self.pending[key] = asyncio.create_task(self._drive(key))

    async def _scope(self, key: str) -> None:
        async with database(self.home) as db:
            async with db.execute(
                """SELECT root,plan,client_key FROM runs JOIN agent_runs ON runs.id=agent_runs.run_id
                                WHERE runs.id=?""",
                (key,),
            ) as cursor:
                row = await cursor.fetchone()
        if not row or row["root"] != str(self.root):
            raise RunError("unknown_run")
        if row["client_key"].startswith("intake/"):
            raise RunError("use_intake_batch")
        plan = json.loads(row["plan"])
        if plan["model"] != self.model or plan["endpoint"] != self.url.rstrip("/"):
            raise RunError("profile_mismatch")

    async def dispatch(self, method: str, p: Data) -> Data:
        if method == "workflow.start":
            if self.workflow is None:
                raise RunError("workflow_start_disabled")
            async with self._admission:
                if not self.ready.is_set():
                    raise RunError("core_not_ready")
                return await self.workflow.start(p, legacy_busy=self._legacy_busy())
        if self.workflow is not None and method in _WORK_MUTATIONS:
            async with self._admission:
                if self.workflow.active:
                    raise RunError("run_busy")
                # Some legacy RPCs execute work before replying. A socket timeout
                # must not release the admission gate while that work still runs.
                return await wait_quiescent(asyncio.create_task(self._dispatch(method, p)))
        return await self._dispatch(method, p)

    def _legacy_busy(self) -> bool:
        return bool(self.pending or (self.intake and self.intake.pending))

    async def _dispatch(self, method: str, p: Data) -> Data:
        if method.startswith("intake."):
            if self.intake is None:
                raise RunError("registered_samples_not_configured")
            return await self.intake.dispatch(method.removeprefix("intake."), p)
        if method == "core.info":
            return {
                "project": self.root.name,
                "chat_root": str(self.root),
                "mode": "demo" if self.url == "https://offline.invalid" else "responses",
                "model": self.model,
                "tokens": self.tokens,
                "turns": self.turns,
                "capabilities": {
                    "local_inventory": True,
                    "registered_preview": self.intake is not None,
                    "registered_execution": bool(self.intake and self.intake.execution),
                    "workflow_start": self.workflow is not None,
                },
                **(self.intake.info() if self.intake else {"registered_modules": []}),
            }
        if method == "session.open":
            return {"session": uuid4().hex}
        if method == "session.resume":
            return {"runs": await sessions(self.home, self.root, p.get("session", ""))}
        if method == "run.start":
            counter = p.get("counter")
            business = p.get("business")
            goal = p.get("goal", "diagnose" if counter or business else "inspect")
            if (counter or business) and goal == "repair":
                raise RunError("concurrency_repair_disabled")
            spec = AgentSpec(
                model=self.model,
                endpoint=self.url,
                prompt=p["prompt"],
                goal=goal,
                counter=counter,
                business=business,
                matrix=p.get("matrix"),
                collect_jvm=p.get("collect_jvm", False),
                cct_seeds=tuple(p.get("cct_seeds", ())),
                repeats=p.get("repeats", 1),
                driver_seed=p.get("driver_seed"),
                seconds=1800 if business else 600,
                session=p.get("session", ""),
                review=p.get("review", False),
            )
            if not p.get("client_key"):
                raise RunError("missing_client_key")
            async with self.lock:
                key = await start_agent(
                    self.home,
                    self.root,
                    spec,
                    tokens=self.tokens,
                    turns=self.turns,
                    client_key=p["client_key"],
                )
                state = await query(self.home, key)
                if state["status"] == "running":
                    self.launch(key)
                return {"run_id": key, "session": state["session"]}
        key = p["run_id"]
        await self._scope(key)
        if method == "job.get":
            async with database(self.home) as db:
                return await JobStore(db).inspect(key, p["job_id"])
        if method == "approval.resolve":
            await approve(self.home, key, p["action_hash"], p["decision"])
            previous = self.pending.get(key)
            if previous is not None:
                await asyncio.shield(previous)
            self.launch(key)
            return {"submitted": True}
        if method == "run.resume":
            self.launch(key)
            return {"submitted": True}
        if method == "run.cancel":
            await cancel(self.home, key)
            return {"submitted": True}
        if method == "artifact.read":
            return await query(
                self.home,
                key,
                "evidence",
                ref=str(p["ref"]),
                start=p.get("start", 1),
                lines=p.get("lines", 20),
            )

        if method in {"trace.replay", "events.subscribe"}:
            trace = await query(self.home, key, "trace")
            trace["events"] = [e for e in trace["events"] if e["seq"] > p.get("after_seq", 0)]
            trace["timeline"] = [
                e for e in trace["timeline"] if e["seq"] > p.get("after_cursor", 0)
            ]
            trace["delta"] = self.stream.get(key, "")
            trace["active"] = key in self.pending
            trace["worker_error"] = self.errors.get(key)
            return trace
        if method == "report.get":
            return await report(self.home, key)
        if method in {"run.status", "budget.get"}:
            return await query(self.home, key)
        raise RunError("method_not_found")

    async def _served_dispatch(self, method: str, params: Data) -> Data:
        if not self.ready.is_set():
            raise RunError("core_not_ready")
        task = asyncio.current_task()
        assert task is not None
        self._inflight.add(task)
        try:
            return await self.dispatch(method, params)
        finally:
            self._inflight.discard(task)

    async def _shutdown(self, listeners: AsyncExitStack) -> None:
        try:
            await listeners.aclose()
        finally:
            # An admitted RPC may still be registering its job. Drain those before
            # taking the worker snapshot, and do not cancel threads or subprocess waits.
            await asyncio.gather(*self._inflight, return_exceptions=True)
            # A browser request may have disconnected during protected admission.
            # Wait for its gate before taking the final worker snapshot.
            async with self._admission:
                pass
            tasks = list(self.pending.values())
            if self.intake:
                tasks.extend(self.intake.pending.values())
            if self.workflow and self.workflow.task is not None:
                tasks.append(self.workflow.task)
            await asyncio.gather(*tasks, return_exceptions=True)

    async def serve(
        self,
        stop: asyncio.Event,
        *,
        bff: BffConfig | None = None,
        bff_dist: Path | None = None,
        bff_artifacts: Path | None = None,
        bff_managed_m1a: bool = False,
    ) -> None:
        if bff_managed_m1a and (bff is None or self.workflow is None):
            raise RunError("managed_m1a_requires_bff_and_workflow_config")
        browser_workflow = (
            BrowserWorkflow(self.workflow, self._admission, self.ready, self._legacy_busy)
            if bff_managed_m1a and self.workflow is not None
            else None
        )
        directory = self.home / "service"
        artifacts = (bff_artifacts or self.home / "artifacts").resolve()
        if self.workflow:
            await validate_outputs(self.home, self.root, artifacts, self.home / "runs")
        await asyncio.to_thread(directory.mkdir, mode=0o700, parents=True, exist_ok=True)
        with writer(directory):
            if self.workflow:
                self.workflow.artifacts = artifacts
            if bff is not None:
                (self.home / "bff.json").unlink(missing_ok=True)
                if (self.home / "state.sqlite3").is_file():
                    # The read-only connections cannot upgrade an older state directory.
                    async with database(self.home):
                        pass
            await recover_workflow_runs(self.home, self.root)
            listeners = AsyncExitStack()
            browser = None
            try:
                browser = (
                    await listeners.enter_async_context(
                        serve_bff(
                            self.home,
                            bff,
                            run_root=self.root,
                            dist=bff_dist,
                            artifacts_dir=bff_artifacts,
                            browser_workflow=browser_workflow,
                        )
                    )
                    if bff is not None
                    else None
                )
                await listeners.enter_async_context(Server(self.home, self._served_dispatch))
                if browser is not None:
                    browser.publish()
                self.ready.set()
                if browser is None:
                    await stop.wait()
                else:
                    await browser.wait_for_stop(stop)
            finally:
                self.ready.clear()
                if browser is not None:
                    browser.stop()
                await wait_quiescent(asyncio.create_task(self._shutdown(listeners)))
