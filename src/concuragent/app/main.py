"""ConcurAgent 的命令行入口。"""

import argparse
import asyncio
import sqlite3
import sys
from importlib.metadata import version
from io import TextIOWrapper
from pathlib import Path

from concuragent.app.bootstrap import read
from concuragent.app.serve import register_service, serve
from concuragent.app.tasks import register, task_command
from concuragent.reports.render import render


def main() -> int:
    """解析命令；环境自检只访问本地组件。"""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, TextIOWrapper) and not stream.isatty():
            stream.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(prog="concuragent", description="本地代码分析 Agent")
    parser.add_argument("--version", action="version", version=f"%(prog)s {version('concuragent')}")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="检查本地离线运行环境")
    reader = commands.add_parser("read", help="离线读取并引用一个文件片段")
    reader.add_argument("path", help="相对于工作区的文件路径")
    reader.add_argument("--root", type=Path, default=Path.cwd(), help="工作区，默认当前目录")
    reader.add_argument("--start", type=int, default=1, help="起始行号，从 1 开始")
    reader.add_argument("--end", type=int, help="最后一行（含），默认最多取 80 行")
    reader.add_argument("--json", action="store_true", help="输出结构化结果及节点轨迹")
    register(commands)
    register_service(commands)
    args = parser.parse_args()
    if args.command in {"tui", "serve"}:
        return serve(args)
    if args.command not in {"read", "doctor"}:
        return task_command(args)
    if args.command == "read":
        result = asyncio.run(read(args.root, args.path, args.start, args.end))
        success = result.status == "completed"
        output = sys.stdout if success or args.json else sys.stderr
        print(render(result, as_json=args.json), file=output)
        return 0 if success else 1

    print(f"ConcurAgent {version('concuragent')} · 离线模式")
    print(f"Python {sys.version.split()[0]} · SQLite {sqlite3.sqlite_version}")
    print(f"Pydantic {version('pydantic')} · 外部模型未启用")
    return 0
