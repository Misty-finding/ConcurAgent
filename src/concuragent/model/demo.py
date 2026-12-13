"""TUI 的显式本地示范模式，不接触任何远程服务。"""

import json

import httpx

from concuragent.model.responses import Responses


def offline() -> Responses:
    def handle(req: httpx.Request) -> httpx.Response:
        data = json.loads(req.content)
        context = json.loads(data["input"][0]["content"][0]["text"])
        path = context["files"][0]
        item: dict[str, object]
        if not context["evidence"] and len(data["input"]) == 1:
            item = {
                "type": "function_call",
                "name": "read",
                "arguments": json.dumps({"path": path}),
                "call_id": "demo_read",
            }
        else:
            item = {
                "type": "message",
                "content": [
                    {"type": "output_text", "text": f"本地演示：已读取 {path}。按 F6 查看源码。"}
                ],
            }
        return httpx.Response(
            200, json={"output": [item], "usage": {"input_tokens": 50, "output_tokens": 20}}
        )

    return Responses(httpx.MockTransport(handle))
