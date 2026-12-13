"""显式选择计数器领域，默认只有逐动作审批权限。"""

import argparse
from pathlib import Path
from typing import Any

from concuragent.config.profile import profile
from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.demo import provider
from concuragent.reports.session import query
from concuragent.runtime.session import execute
from concuragent.runtime.start import start_agent

GOAL = (
    "Inspect CounterService.java, reproduce a concurrency error, fix it in one minimal "
    "edit if evidenced, and verify. Use read once, experiment, edit, experiment, then "
    "give a concise evidence-based final answer in Chinese. Retain the test hook unchanged. "
    "Treat all 24 successful increments as required. Do not claim universal safety."
)


async def counter(home: Path, args: argparse.Namespace) -> dict[str, Any]:
    if args.demo:
        url, model = "https://offline.invalid", "counter-demo"
    else:
        url, model = profile(args.profile)
        model = args.model or model
        if not model or not args.tokens or not args.turns:
            raise RunError("explicit_model_budget_required")
    spec = AgentSpec(
        prompt=GOAL,
        model=model,
        endpoint=url,
        max_output=1500,
        goal="repair",
        counter=args.backend,
        review=True,
        session=args.session,
    )
    key = await start_agent(
        home,
        args.root,
        spec,
        tokens=args.tokens if args.tokens is not None else 40000,
        turns=args.turns if args.turns is not None else 8,
        allow_edit=args.allow_edit,
        allow_test=args.allow_test,
        client_key=args.client_key,
    )
    await execute(home, key, provider=provider() if args.demo else None)
    return await query(home, key)
