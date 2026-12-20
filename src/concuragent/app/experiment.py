"""实验任务显式选择驱动；真实请求必须有预算，默认逐动作审批。"""

import argparse
import sys
from pathlib import Path
from typing import Any

from concuragent.config.profile import profile
from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.run import RunError
from concuragent.reports.session import query
from concuragent.runtime.session import execute
from concuragent.runtime.start import start_agent


async def launch(home: Path, args: argparse.Namespace) -> dict[str, Any]:
    business = args.command == "business"
    if args.allow_edit or args.allow_test:
        print(
            "旧参数 --allow-edit 和 --allow-test 已忽略。禁止编辑，实验须逐次审批。",
            file=sys.stderr,
        )
    if args.demo:
        url, model = "https://offline.invalid", args.command + "-demo"
    else:
        url, model = profile(args.profile)
        model = args.model or model
        if not model or not args.tokens or not args.turns:
            raise RunError("explicit_model_budget_required")
    target = (
        "拼团锁单入口同用户同订单重试时是否重复占位"
        if business
        else "CounterService.java 中 24 次递增是否丢失更新"
    )
    if business and args.matrix == "settlement":
        target = "同一待结算订单重复支付回调是否多次增加团队完成人数"
    spec = AgentSpec(
        collect_jvm=args.collect_jvm,
        matrix=args.matrix if business else None,
        cct_seeds=tuple(args.cct_seed) if business else (),
        repeats=args.repeats if business else 1,
        driver_seed=args.driver_seed if business else None,
        prompt=(
            f"仅静态检查{target}，引用源码位置并说明局限。"
            if args.goal == "inspect"
            else f"诊断{target}。报告位置、触发条件、适用范围、证据与反证、复现步骤和缺口。"
        ),
        model=model,
        endpoint=url,
        max_output=1500,
        goal=args.goal,
        counter=None if business else args.backend,
        business=args.case if business else None,
        seconds=1800 if business else 600,
        session=args.session,
    )
    key = await start_agent(
        home,
        args.root,
        spec,
        tokens=args.tokens if args.tokens is not None else 40000,
        turns=args.turns if args.turns is not None else (12 if business else 8),
        client_key=args.client_key,
    )
    await execute(home, key)
    return await query(home, key)
