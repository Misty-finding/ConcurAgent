"""自然语言任务入口。预算必填，密钥不作命令行参数。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from concuragent.app.control import approve, cancel, patch, sessions
from concuragent.budget.remote import reconcile
from concuragent.config.profile import profile
from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.run import RunError
from concuragent.memory.facts import remember
from concuragent.reports.experiment import markdown, report
from concuragent.reports.session import query
from concuragent.runtime.session import execute
from concuragent.runtime.start import start_agent
from concuragent.storage.db import database

AGENT_COMMANDS = (
    "ask",
    "gc",
    "counter",
    "business",
    "intake",
    "intake-batch",
    "report",
    "approve",
    "deny",
    "cancel",
    "sessions",
    "remember",
    "reconcile",
    "patch",
)


def register_agent(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    for name in AGENT_COMMANDS:
        p = commands.add_parser(name)
        p.add_argument("--state-dir", type=Path)
        p.add_argument("--json", action="store_true")
        if name == "intake-batch":
            from concuragent.app.intake_batch import register

            register(p)
            continue
        if name == "intake":
            from concuragent.app.intake import register

            register(p)
            continue
        if name in ("ask", "counter", "business", "approve", "deny"):
            p.add_argument("--profile", type=Path)
        if name in ("ask", "counter", "business", "remember", "sessions"):
            p.add_argument("--root", type=Path, required=True)
        if name in ("ask", "counter", "business", "sessions"):
            p.add_argument("--session", default="")
        if name in ("counter", "business"):
            p.add_argument(
                "--collect-jvm", action="store_true", help="审批前冻结受限采集方案；默认关闭"
            )
            if name == "counter":
                p.add_argument("--backend", choices=("local", "docker"), default="docker")
            else:
                p.add_argument(
                    "--case", choices=("original", "injected", "dirty"), default="original"
                )
                p.add_argument("--matrix", choices=("lock", "settlement"))
                p.add_argument("--cct-seed", type=int, action="append", default=[])
                p.add_argument("--driver-seed", type=int)
                p.add_argument("--repeats", type=int, choices=(1, 2), default=1)
            p.add_argument("--demo", action="store_true")
            p.add_argument("--model")
            p.add_argument("--tokens", type=int)
            p.add_argument("--turns", type=int)
            p.add_argument("--client-key", default="")
            p.add_argument(
                "--goal",
                choices=("diagnose", "inspect"),
                default="diagnose",
                help="默认诊断，每次实验单独审批。inspect 仅查看源码",
            )
            p.add_argument("--allow-edit", action="store_true", help="仅兼容旧命令，不授予编辑权限")
            p.add_argument("--allow-test", action="store_true", help="仅兼容旧命令，不授予实验权限")
        elif name == "ask":
            p.add_argument("prompt")
            p.add_argument("--model")
            p.add_argument("--repair", action="store_true")
            p.add_argument("--review", action="store_true")
            p.add_argument("--tokens", type=int, required=True)
            p.add_argument("--turns", type=int, required=True)
            p.add_argument("--max-output", type=int, default=768)
            p.add_argument("--client-key", default="")
        elif name == "gc":
            p.add_argument("--days", type=int, default=14)
        elif name == "remember":
            p.add_argument("path")
            p.add_argument("text")
        elif name == "reconcile":
            p.add_argument("request_id")
            p.add_argument("actual", type=int)
        elif name != "sessions":
            p.add_argument("run_id")
            if name in ("approve", "deny"):
                p.add_argument("action_hash")


async def agent_command(home: Path, args: argparse.Namespace) -> dict[str, Any]:
    name = args.command
    if name == "gc":
        from concuragent.storage.gc import collect_orphans

        return {"text": f"已回收缓存与无引用工件：{await collect_orphans(home,args.days)}"}
    if name == "intake-batch":
        from concuragent.app.intake_batch import launch as launch_batch

        return await launch_batch(home, args)
    if name == "intake":
        from concuragent.app.intake import launch as launch_intake

        return await launch_intake(home, args)
    if name in ("counter", "business"):
        from concuragent.app.experiment import launch

        return await launch(home, args)
    if name == "report":
        result = await report(home, args.run_id)
        return result if args.json else {"text": markdown(result)}
    if name == "sessions":
        return {"runs": await sessions(home, args.root, args.session)}
    if name == "patch":
        return {"text": await patch(home, args.run_id)}
    if name == "cancel":
        await cancel(home, args.run_id)
        return await query(home, args.run_id)
    if name in {"remember", "reconcile"}:
        async with database(home) as db:
            if name == "remember":
                await remember(db, args.root, args.path, args.text)
            else:
                await reconcile(db, args.request_id, args.actual)
        return {"text": "已保存"}
    if name == "ask":
        url, model = profile(args.profile)
        if not (args.model or model):
            raise RunError("missing_model")
        spec = AgentSpec(
            prompt=args.prompt,
            model=args.model or model,
            endpoint=url,
            max_output=args.max_output,
            goal="repair" if args.repair else "inspect",
            review=args.review,
            session=args.session,
        )
        key = await start_agent(
            home, args.root, spec, tokens=args.tokens, turns=args.turns, client_key=args.client_key
        )
    else:
        key = args.run_id
        async with database(home) as db:
            batched = bool(
                await db.execute_fetchall(
                    """SELECT 1 FROM agent_runs a JOIN intake_rounds r USING(client_key)
                WHERE a.run_id=?""",
                    (key,),
                )
            )
        if not batched:
            profile(args.profile)
        await approve(home, key, args.action_hash, "allow" if name == "approve" else "deny")
        if batched:
            return await query(home, key)

    def emit(delta: str) -> None:
        if not args.json and sys.stderr.isatty():
            print(delta, end="", file=sys.stderr, flush=True)

    await execute(home, key, emit=emit)
    return await query(home, key)
