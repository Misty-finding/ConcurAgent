"""前台离线工作流命令。"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
from pathlib import Path

from pydantic import ValidationError

from concuragent.app.agent_cli import AGENT_COMMANDS, agent_command, register_agent
from concuragent.app.workflow_cli import (
    WORKFLOW_COMMAND,
    register_workflow,
    reject_workflow_resume,
    workflow_command,
)
from concuragent.config.profile import profile
from concuragent.contracts.plan import Plan
from concuragent.contracts.run import RunError
from concuragent.contracts.tools import ReadError
from concuragent.reports.session import query, recent, render_session
from concuragent.runtime.session import NODES, create_run, execute, run_folder


def register(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    register_agent(commands)
    register_workflow(commands)
    for name, description in {
        "run": "在独立副本运行 JSON 计划",
        "resume": "从上次检查点继续",
        "runs": "列出最近 20 条任务",
        "status": "查看预算、回执和进度",
        "trace": "按序回放持久事件",
        "evidence": "按轮次或完整摘要读取工件",
    }.items():
        sub = commands.add_parser(name, help=description)
        sub.add_argument("--state-dir", type=Path, help="可信的本地状态目录")
        sub.add_argument("--json", action="store_true")
        if name not in {"run", "runs"}:
            sub.add_argument("run_id")
        if name in {"run", "resume"}:
            if name == "resume":
                sub.add_argument("--profile", type=Path)
            sub.add_argument("--pause-after", choices=sorted(NODES - {"R11", "R12"}))
        if name == "run":
            sub.add_argument("plan", type=Path)
            sub.add_argument("--root", required=True, type=Path)
            sub.add_argument("--allow-edit", action="store_true", help="允许精确修改副本")
            sub.add_argument(
                "--allow-test", action="store_true", help="仅授权可信代码的本地 unittest"
            )
            sub.add_argument("--tokens", type=int, default=100000, help="离线模拟字节额度")
            sub.add_argument("--turns", type=int, default=32)
        if name == "evidence":
            sub.add_argument("ref")
            sub.add_argument("--start", type=int, default=1)
            sub.add_argument("--lines", type=int, default=20)


def default_home() -> Path:
    state = os.getenv("LOCALAPPDATA") or os.getenv("XDG_STATE_HOME")
    return (Path(state) if state else Path.home() / ".local" / "state") / "ConcurAgent"


def load_plan(path: Path) -> Plan:
    with path.open("rb") as stream:
        raw = stream.read(256 * 1024 + 1)
    if len(raw) > 256 * 1024:
        raise RunError("plan_too_large")
    return Plan.model_validate_json(raw)


async def dispatch(args: argparse.Namespace) -> int:
    home = (args.state_dir or default_home()).resolve()
    if args.command == WORKFLOW_COMMAND:
        return await workflow_command(home, args)
    if args.command in AGENT_COMMANDS:
        data = await agent_command(home, args)
        print(render_session(data, args.json))
        return int(data.get("status") in {"failed", "partial", "cancelled"})
    if args.command == "resume":
        profile(args.profile)
        run_folder(home, args.run_id)
        await reject_workflow_resume(home, args.run_id)
    if args.command == "runs":
        print(render_session(await recent(home), args.json))
        return 0
    if args.command == "run":
        plan = await asyncio.to_thread(load_plan, args.plan)
        key = await create_run(
            home,
            args.root.resolve(),
            plan,
            tokens=args.tokens,
            turns=args.turns,
            allow_edit=args.allow_edit,
            allow_test=args.allow_test,
        )
    else:
        key = args.run_id
    if args.command in {"run", "resume"}:
        await execute(home, key, args.pause_after)
    if args.command == "evidence":
        result = await query(
            home, key, "evidence", ref=args.ref, start=args.start, lines=args.lines
        )
    else:
        result = await query(home, key, args.command)
    print(render_session(result, args.json))
    return int(args.command in {"run", "resume"} and result["status"] in {"failed", "partial"})


def task_command(args: argparse.Namespace) -> int:
    try:
        return asyncio.run(dispatch(args))
    except (RunError, ReadError, ValueError, OSError, sqlite3.Error, OverflowError) as err:
        if isinstance(err, (RunError, ReadError)):
            code = str(err)
        elif isinstance(err, ValidationError):
            code = "invalid_plan_or_checkpoint"
        else:
            code = type(err).__name__
        if args.json:
            print(json.dumps({"status": "failed", "error": code}))
        else:
            print(f"任务失败：{code}", file=sys.stderr)
        return 1
