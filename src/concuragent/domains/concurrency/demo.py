"""可重复离线演示：按工具回执选择动作。真实模型路径不加载参考改动。"""

import json
from typing import Any

import httpx

from concuragent.model.responses import Responses


def provider() -> Responses:
    def handle(req: httpx.Request) -> httpx.Response:
        data = json.loads(req.content)
        question = json.loads(data["input"][0]["content"][0]["text"])
        tools = {t["name"] for t in data["tools"]}
        item: dict[str, Any]

        def call(name: str, **args: str) -> dict[str, Any]:
            return {
                "type": "function_call",
                "name": name,
                "arguments": json.dumps(args),
                "call_id": "call_" + str(len(question["evidence"])) + "_" + name,
            }

        def say(text: str) -> dict[str, Any]:
            return {"type": "message", "content": [{"type": "output_text", "text": text}]}

        if data["instructions"].startswith("Independently"):
            item = say("PASS bounded counter comparison")
        elif len(data["input"]) == 1:
            item = call("read", path="CounterService.java")
        else:
            last = json.loads(data["input"][-1]["output"])
            if "experiment" in tools and last["tool"] in {"read", "edit"}:
                item = call(
                    "experiment", hypothesis="共享实例读改写可能丢失更新，检查 24 次递增终态"
                )
            elif (
                "edit" in tools
                and last["exit"] == 1
                and not any(r["tool"] == "edit" for r in question.get("history", []))
            ):
                item = call(
                    "edit",
                    path="CounterService.java",
                    old="public void increment()",
                    new="public synchronized void increment()",
                )
            else:
                item = say("CounterService.java：以原始对照与当前实验的实际记录为准。")
        return httpx.Response(
            200, json={"output": [item], "usage": {"input_tokens": 80, "output_tokens": 20}}
        )

    return Responses(httpx.MockTransport(handle))
