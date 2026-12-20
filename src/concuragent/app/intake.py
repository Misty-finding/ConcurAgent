"""Select a registered local sample and an explicit planning mode."""

import argparse
import json
from pathlib import Path
from typing import Any

import httpx

from concuragent.config.profile import profile
from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.intake import Proposal
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.intake.registry import REGISTRY
from concuragent.model.responses import Responses
from concuragent.reports.session import query
from concuragent.runtime.session import execute
from concuragent.runtime.start import start_agent


def register(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("module", choices=tuple(REGISTRY))
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="ConcurAgent checkout")
    parser.add_argument("--target", required=True)
    parser.add_argument("--proposal", type=Path, help="local Proposal JSON for the manual baseline")
    parser.add_argument(
        "--plan-only", action="store_true", help="freeze for review without a worker"
    )
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--model")
    parser.add_argument("--tokens", type=int, required=True)
    parser.add_argument("--turns", type=int, required=True)
    parser.add_argument("--client-key", default="")


def manual_provider(proposal: Proposal) -> Responses:
    def handle(request: httpx.Request) -> httpx.Response:
        packet = json.loads(request.content)
        state = json.loads(packet["input"][0]["content"][0]["text"])
        if not state["intake"]["windows"]:
            name, args = "read", {"path": state["files"][0]}
        else:
            name, args = "experiment", {"hypothesis": proposal.reason}
        # Offline responses still use the real native call / output and budget protocol.
        return httpx.Response(
            200,
            json={
                "output": [
                    {
                        "type": "function_call",
                        "name": name,
                        "call_id": "intake_" + name,
                        "arguments": json.dumps(args, ensure_ascii=False),
                    }
                ],
                "usage": {"input_tokens": 80, "output_tokens": 20},
            },
        )

    return Responses(httpx.MockTransport(handle))


async def launch(home: Path, args: argparse.Namespace) -> dict[str, Any]:
    manual = None
    if args.proposal:
        if args.model or args.profile:
            raise RunError("manual_proposal_conflict")
        try:
            with args.proposal.open("rb") as stream:
                raw = stream.read(16385)
            if len(raw) > 16384:
                raise RunError("proposal_too_large")
            manual = Proposal.model_validate_json(raw)
        except (OSError, ValueError) as exc:
            raise RunError("invalid_proposal") from exc
        url, model = "https://offline.invalid", "intake-manual"
    else:
        url, default_model = profile(args.profile)
        model = args.model or default_model
        if not model:
            raise RunError("explicit_model_budget_required")
    spec = AgentSpec(
        goal="diagnose",
        endpoint=url,
        model=model,
        prompt=args.target,
        intake=REGISTRY[args.module][2],
        intake_manual=manual,
        intake_plan_only=args.plan_only,
    )
    key = await start_agent(
        home, args.root, spec, tokens=args.tokens, turns=args.turns, client_key=args.client_key
    )
    await execute(home, key)
    return await query(home, key)
