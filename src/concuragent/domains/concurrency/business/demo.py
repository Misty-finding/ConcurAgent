"""只用于离线验收。由真实回执驱动，负对照使用明示的参考逆编辑。"""

import json
from typing import Any

import httpx

from concuragent.model.responses import Responses

from . import source


def provider(case: str) -> Responses:
    def handle(req: httpx.Request) -> httpx.Response:
        data = json.loads(req.content)
        state = json.loads(data["input"][0]["content"][0]["text"])
        last = json.loads(data["input"][-1]["output"]) if len(data["input"]) > 1 else {}
        turn = last.get("turn", 0) + 1

        def call(name: str, **args: object) -> dict[str, Any]:
            return dict(
                type="function_call", name=name, arguments=json.dumps(args), call_id=f"gb_{turn}"
            )

        def say(text: str) -> dict[str, Any]:
            return dict(type="message", content=[dict(type="output_text", text=text)])

        paths = list(state["source_windows"].items())
        tools = {t["name"] for t in data["tools"]}
        item: dict[str, Any]
        if data["instructions"].startswith("Independently"):
            item = say("PASS 离线协议回放；实验范围、判定和补丁以工件复算为准。")
        elif turn <= len(paths):
            path, (start, end) = paths[turn - 1]
            item = call("read", path=path, start=start, end=end)
        elif "experiment" not in tools:
            item = say(f"仅静态查看 {paths[0][0]}，尚无运行证据。")
        elif "study" in tools and last["tool"] == "read":
            item = call("study", view="sites", term="entry")
        elif last["tool"] in {"read", "edit", "study"}:
            item = call(
                "experiment",
                hypothesis=state.get("study", {}).get("hypothesis")
                or "同一业务键重试可能在锁内重复占位；以串行和并发终态对比验证",
            )
        elif (
            "edit" in tools and last["exit"] == 1 and turn == len(paths) + 2 and case == "injected"
        ):
            item = call("edit", **source.repair().model_dump(exclude={"tool"}))
        else:
            summary = json.loads(last["body"])
            item = say(f"离线对照 {case}：{summary['outcome']}，仅限本次锁单实验。")
        return httpx.Response(
            200, json={"output": [item], "usage": {"input_tokens": 80, "output_tokens": 20}}
        )

    return Responses(httpx.MockTransport(handle))
