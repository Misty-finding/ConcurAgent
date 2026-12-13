"""ConcurAgent 的命令行入口。"""

import argparse
import sqlite3
import sys
from importlib.metadata import version
from io import TextIOWrapper


def main() -> int:
    """解析命令；环境自检只访问本地组件。"""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, TextIOWrapper) and not stream.isatty():
            stream.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(prog="concuragent", description="本地代码分析 Agent")
    parser.add_argument("--version", action="version", version=f"%(prog)s {version('concuragent')}")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="检查本地离线运行环境")
    parser.parse_args()

    print(f"ConcurAgent {version('concuragent')} · 离线模式")
    print(f"Python {sys.version.split()[0]} · SQLite {sqlite3.sqlite_version}")
    print(f"Pydantic {version('pydantic')} · 外部模型未启用")
    return 0
