"""Run the deterministic M1a workflow as the sole local service writer."""

from __future__ import annotations

import argparse
import json
from asyncio import create_task, to_thread
from pathlib import Path
from uuid import uuid4

from concuragent.app.workflow_service import (
    IMAGE_ID,
    WORKFLOW_KIND,
    WorkflowConfig,
    execute_workflow,
    validate_outputs,
    wait_quiescent,
)
from concuragent.contracts.run import RunError
from concuragent.storage.db import database
from concuragent.storage.journal import Journal
from concuragent.storage.lock import writer
from concuragent.workflow import M1aRunner
from concuragent.workflow.startup import recover_workflow_runs

WORKFLOW_COMMAND = "workflow-run"


def image_id_arg(value: str) -> str:
    if not IMAGE_ID.fullmatch(value):
        raise argparse.ArgumentTypeError("需要完整本地镜像 ID：sha256:<64 位小写十六进制>")
    return value


def register_workflow(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    sub = commands.add_parser(WORKFLOW_COMMAND, help="独占本机状态目录运行 M1a 锁单入口")
    sub.add_argument(
        "--root", type=Path, required=True, help="suite 根目录或 group-buy-market 目录"
    )
    sub.add_argument(
        "--image-id", type=image_id_arg, required=True, help="已锁定的本地 Docker 镜像 ID"
    )
    sub.add_argument(
        "--class-major", type=int, required=True, help="实测 class major（M1a 期望 52）"
    )
    sub.add_argument("--jvm-flag", action="append", default=[], help="实测 JVM 参数，可重复指定")
    sub.add_argument("--state-dir", type=Path, help="与 Core 共用的本地状态目录；先停止 Core")
    sub.add_argument("--json", action="store_true", help="输出运行 ID、状态及工件引用")


async def reject_workflow_resume(home: Path, run_id: str) -> None:
    async with database(home) as db:
        row = await Journal(db, run_id).load()
    if json.loads(row["plan"]).get("workflow") == WORKFLOW_KIND:
        raise RunError("workflow_resume_unsupported")


async def workflow_command(home: Path, args: argparse.Namespace) -> int:
    source = await to_thread(args.root.resolve)
    run_id = uuid4().hex
    service = home / "service"
    artifacts = home / "artifacts"
    await validate_outputs(home, source, artifacts, home / "runs" / run_id / "work")
    await to_thread(service.mkdir, mode=0o700, parents=True, exist_ok=True)

    config = WorkflowConfig(args.image_id, args.class_major, tuple(args.jvm_flag))
    with writer(service):
        await wait_quiescent(create_task(recover_workflow_runs(home, source)))
        outcome, error = await wait_quiescent(
            create_task(execute_workflow(home, run_id, source, artifacts, config, M1aRunner))
        )

    workflow_status = outcome.status if outcome else "failed"
    report_ref = outcome.report_ref.sha256 if outcome else None
    manifest_ref = outcome.manifest_ref.sha256 if outcome else None
    if args.json:
        print(
            json.dumps(
                {
                    "run_id": run_id,
                    "status": workflow_status,
                    "error": error,
                    "report_ref": report_ref,
                    "manifest_ref": manifest_ref,
                },
                ensure_ascii=False,
            )
        )
    else:
        print(f"Run: {run_id}   {workflow_status}")
        if error:
            print(f"停止原因: {error}")
        if report_ref:
            print(f"报告: {report_ref}\n清单: {manifest_ref}")
    return int(workflow_status != "done")
