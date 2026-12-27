"""启动 Core 或只连接已有服务。"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from concuragent.api.auth import BffConfig
from concuragent.app.daemon import Core
from concuragent.app.tasks import default_home
from concuragent.app.workflow_cli import image_id_arg
from concuragent.app.workflow_service import WorkflowConfig
from concuragent.config.profile import profile
from concuragent.contracts.run import RunError
from concuragent.model.demo import offline


def register_service(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = commands.add_parser("serve", help="启动本机 Core")
    p.add_argument("--root", type=Path, required=True)
    p.add_argument(
        "--workflow-image-id", type=image_id_arg, help="Enable local M1a RPC with a pinned image"
    )
    p.add_argument("--workflow-class-major", type=int, help="Observed target bytecode class major")
    p.add_argument("--workflow-jvm-flag", action="append", default=[], help="Observed JVM flag")
    p.add_argument("--state-dir", type=Path)
    p.add_argument("--demo", action="store_true")
    p.add_argument("--intake-root", type=Path, help="受信登记样例所在的 ConcurAgent 仓库")
    p.add_argument("--intake-execute", action="store_true", help="开放登记样例实跑，逐轮审批")
    p.add_argument("--intake-model", action="store_true", help="允许登记样例使用已配置的真实模型")
    p.add_argument("--profile", type=Path)
    p.add_argument("--model")
    p.add_argument("--tokens", type=int)
    p.add_argument("--turns", type=int)
    p.add_argument("--bff", action="store_true", help="启用只读本机 BFF（入口见 bff.json）")
    p.add_argument(
        "--bff-managed-m1a",
        action="store_true",
        help="Allow browser plan, approval and start for the trusted --root and M1a configuration",
    )
    p.add_argument("--bff-port", type=int, help="BFF 回环端口，默认 8765")
    browser = p.add_mutually_exclusive_group()
    browser.add_argument("--bff-dev", action="store_true", help="允许 Vite 127.0.0.1:5173 的来源")
    browser.add_argument("--bff-dist", type=Path, help="显式指定生产构建目录（包含 index.html）")
    p.add_argument("--bff-artifacts", type=Path, help="BFF 工件目录，默认 <state-dir>/artifacts")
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
        if (args.intake_execute or args.intake_model) and not args.intake_root:
            raise RunError("需要指定 --intake-root")
        bff_config = _bff_config(args)
        workflow = _workflow_config(args)
        if args.bff_managed_m1a and workflow is None:
            raise RunError(
                "--bff-managed-m1a requires --workflow-image-id and --workflow-class-major"
            )
        opts = dict(
            intake_root=args.intake_root,
            intake_execute=args.intake_execute,
            intake_model=args.intake_model,
        )
        if args.demo:
            core = Core(
                home,
                args.root,
                "demo",
                "https://offline.invalid",
                40000,
                8,
                offline(),
                workflow=workflow,
                **opts,
            )
        else:
            url, model = profile(args.profile)
            if not (args.tokens and args.turns and (args.model or model)):
                raise RunError("需要指定模型、--tokens 和 --turns")
            core = Core(
                home,
                args.root,
                args.model or model,
                url,
                args.tokens,
                args.turns,
                workflow=workflow,
                **opts,
            )
        print(f"ConcurAgent Core · {core.root.name} · {core.model} · Ctrl+C 退出", flush=True)
        asyncio.run(
            core.serve(
                asyncio.Event(),
                bff=bff_config,
                bff_dist=args.bff_dist,
                bff_artifacts=args.bff_artifacts,
                bff_managed_m1a=args.bff_managed_m1a,
            )
        )
    except KeyboardInterrupt:
        return 0
    except (RunError, OSError) as exc:
        print(f"Core: {exc}", file=sys.stderr)
        return 1
    return 0


def _bff_config(args: argparse.Namespace) -> BffConfig | None:
    if not args.bff:
        if (
            args.bff_port is not None
            or args.bff_dev
            or args.bff_dist
            or args.bff_artifacts
            or args.bff_managed_m1a
        ):
            raise RunError("BFF 选项需要指定 --bff")
        return None
    port = 8765 if args.bff_port is None else args.bff_port
    if not 1 <= port <= 65535:
        raise RunError("--bff-port 必须在 1 到 65535 之间")
    return BffConfig(port=port, dev_origin="http://127.0.0.1:5173" if args.bff_dev else None)


def _workflow_config(args: argparse.Namespace) -> WorkflowConfig | None:
    image, major = args.workflow_image_id, args.workflow_class_major
    if image is not None and major is not None:
        return WorkflowConfig(image, major, tuple(args.workflow_jvm_flag))
    if image is not None or major is not None or args.workflow_jvm_flag:
        raise RunError("M1a requires --workflow-image-id and --workflow-class-major")
    return None
