"""启动模型委托，绑定会话、输入指纹、预算和截止时间。"""

import asyncio
import time
from pathlib import Path
from uuid import uuid4

from concuragent.app.bindings import business
from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.frame import Frame
from concuragent.contracts.run import RunError
from concuragent.memory.facts import previous, project_id
from concuragent.policy.approvals import task_identity
from concuragent.runtime.session import run_folder
from concuragent.storage.artifacts import put
from concuragent.storage.db import database, transaction
from concuragent.storage.intake import PREFIX, grant, one
from concuragent.workspace.copy import materialize


def inventory(work: Path) -> list[str]:
    return sorted(p.relative_to(work).as_posix() for p in work.rglob("*") if p.is_file())[:128]


async def start_agent(
    home: Path,
    root: Path,
    spec: AgentSpec,
    *,
    tokens: int,
    turns: int,
    client_key: str = "",
    allow_edit: bool = False,
    allow_test: bool = False,
    intake_reserved: bool = False,
) -> str:
    if not 0 < tokens <= 10_000_000 or not 0 < turns <= 100:
        raise RunError("invalid_budget")
    if spec.goal != "repair":
        allow_edit = allow_test = False
    key = client_key or uuid4().hex
    if key.startswith(PREFIX) != intake_reserved or (intake_reserved and not spec.intake):
        raise RunError("intake_grant_mismatch")
    root = await asyncio.to_thread(root.resolve, strict=True)
    project = project_id(root)
    signature = task_identity(
        project, spec.model_dump_json(), tokens, turns, allow_edit, allow_test
    )
    async with database(home) as db:
        async with db.execute(
            "SELECT run_id,goal_hash FROM agent_runs WHERE client_key=?", (key,)
        ) as cur:
            old = await cur.fetchone()
        if old:
            if old["goal_hash"] != signature:
                raise RunError("client_key_conflict")
            return str(old["run_id"])
        if intake_reserved:
            await grant(db, key, project, spec.model_dump_json(), tokens, turns)
        run = uuid4().hex
        session = spec.session or run
        prior = [] if spec.intake else await previous(db, session, project)
        work = run_folder(home, run) / "work"
        scope_ref = ""
        if spec.intake:
            from concuragent.domains.concurrency.intake.registry import prepare

            module, scope_ref = await asyncio.to_thread(
                prepare, root, work.parent, spec.intake, spec.intake_plan_only
            )
            original = snapshot = module.snapshot
            files = [module.source]
        elif spec.business:
            original, snapshot = await asyncio.to_thread(
                business.prepare, root, work, spec.business == "injected"
            )
            files = list(business.focus(spec.matrix))
        else:
            original = ""
            snapshot = await asyncio.to_thread(materialize, root, work)
            files = await asyncio.to_thread(inventory, work)
        frame = Frame(
            input_snapshot=original,
            origin=snapshot,
            snapshot=snapshot,
            allow_edit=allow_edit,
            allow_test=allow_test,
            files=files,
            prior=[] if spec.matrix else prior,
            intake_scope=scope_ref,
        )

        if spec.matrix:
            from concuragent.domains.concurrency.study import catalog

            folder = business.native(work.parent)
            manifest = await asyncio.to_thread(
                catalog.index, folder, run, snapshot, spec.matrix == "settlement"
            )
            frame.study_ref = put(folder / "objects", catalog.encode(manifest))

        async with transaction(db):
            if intake_reserved:
                old = await one(
                    db, "SELECT run_id,goal_hash FROM agent_runs WHERE client_key=?", (key,)
                )
                if old:
                    if old["goal_hash"] != signature:
                        raise RunError("client_key_conflict")
                    return str(old["run_id"])
                deadline = await grant(db, key, project, spec.model_dump_json(), tokens, turns)
            else:
                deadline = time.time() + spec.seconds
            await db.execute(
                "INSERT OR IGNORE INTO sessions(id,project) VALUES(?,?)", (session, project)
            )
            if not spec.intake:
                await previous(db, session, project)
            await db.execute(
                """INSERT INTO runs(id,root,plan,status,cursor,frame)
                VALUES(?,?,?,'running','R01',?)""",
                (run, str(root), spec.model_dump_json(), frame.model_dump_json()),
            )
            await db.execute("INSERT INTO pools VALUES(?,?,?)", (run, tokens, turns))
            await db.execute(
                """INSERT INTO agent_runs(run_id,session_id,client_key,goal_hash,deadline)
                VALUES(?,?,?,?,?)""",
                (run, session, key, signature, deadline),
            )
    return run
