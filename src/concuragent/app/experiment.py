"""实验任务显式选择驱动；真实请求必须有预算，默认逐动作审批。"""

import argparse
from pathlib import Path
from typing import Any

from concuragent.config.profile import profile
from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.run import RunError
from concuragent.reports.session import query
from concuragent.runtime.session import execute
from concuragent.runtime.start import start_agent

GOAL = (
    "Inspect CounterService.java, reproduce a concurrency error, fix it in one minimal "
    "edit if evidenced, and verify. Use read once, experiment, edit, experiment, then "
    "give a concise evidence-based final answer in Chinese. Retain the test hook unchanged. "
    "Treat all 24 successful increments as required. Do not claim universal safety."
)


async def launch(home: Path, args: argparse.Namespace) -> dict[str, Any]:
    business = args.command == "business"
    if args.demo:
        url, model = "https://offline.invalid", args.command + "-demo"
    else:
        url, model = profile(args.profile)
        model = args.model or model
        if not model or not args.tokens or not args.turns:
            raise RunError("explicit_model_budget_required")
    spec = AgentSpec(
        prompt=(
            "验证指定拼团锁单入口的同用户同单号重试幂等性，仅有有效违反才修改并回归。"
            if business
            else GOAL
        ),
        model=model,
        endpoint=url,
        max_output=1500,
        goal="repair",
        counter=None if business else args.backend,
        business=args.case if business else None,
        seconds=1800 if business else 600,
        review=True,
        session=args.session,
    )
    key = await start_agent(
        home,
        args.root,
        spec,
        tokens=args.tokens if args.tokens is not None else 40000,
        turns=args.turns if args.turns is not None else (12 if business else 8),
        allow_edit=args.allow_edit,
        allow_test=args.allow_test,
        client_key=args.client_key,
    )
    await execute(home, key)
    return await query(home, key)
