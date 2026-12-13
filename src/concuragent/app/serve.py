"""启动 Core 或只连接已有服务。"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from concuragent.app.daemon import Core
from concuragent.app.tasks import default_home
from concuragent.config.profile import profile
from concuragent.contracts.run import RunError
from concuragent.model.demo import offline


def register_service(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = commands.add_parser("serve", help="启动本机 Core")
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--state-dir", type=Path)
    p.add_argument("--demo", action="store_true")
    p.add_argument("--profile", type=Path)
    p.add_argument("--model")
    p.add_argument("--tokens", type=int)
    p.add_argument("--turns", type=int)
    ui = commands.add_parser("tui", help="连接本机 Core")
    ui.add_argument("--state-dir", type=Path)
    ui.add_argument("--run-id", default="")


def serve(args: argparse.Namespace) -> int:
    home = (args.state_dir or default_home()).resolve()
    if args.command == "tui":
        from concuragent.ui.app import ConcurApp

        ConcurApp(home, args.run_id).run()
        return 0
    try:
        if args.demo:
            core = Core(home, args.root, "demo", "https://offline.invalid", 32000, 4, offline())
        else:
            url, model = profile(args.profile)
            if not (args.tokens and args.turns and (args.model or model)):
                raise RunError("需要指定模型、--tokens 和 --turns")
            core = Core(home, args.root, args.model or model, url, args.tokens, args.turns)
        print(f"ConcurAgent Core · {core.root.name} · {core.model} · Ctrl+C 退出", flush=True)
        asyncio.run(core.serve(asyncio.Event()))
    except KeyboardInterrupt:
        return 0
    except (RunError, OSError) as exc:
        print(f"Core: {exc}", file=sys.stderr)
        return 1
    return 0
