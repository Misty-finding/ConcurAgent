"""Responses SSE 解码。增量仅用于展示，执行以 completed 中的完整 output 为准。"""

import json
from collections.abc import AsyncIterable, Callable
from typing import Any

from concuragent.contracts.agent import Reply
from concuragent.contracts.run import RunError

Delta = Callable[[str], None]


def normalize(body: dict[str, Any]) -> Reply:
    usage = body.get("usage") or {}
    items = body.get("output", [])
    calls = [i for i in items if i.get("type") == "function_call"]
    text = "".join(
        c["text"]
        for i in items
        if i.get("type") == "message"
        for c in i.get("content", [])
        if c.get("type") == "output_text"
    )
    error = ""
    if body.get("status", "completed") != "completed":
        error = "incomplete_response"
    elif len(calls) > 1:
        error = "multiple_actions"
    elif not calls and not text.strip():
        error = "empty_response"
    call = calls[0] if calls else {}
    return Reply(
        call_id=call.get("call_id", ""),
        response_id=body.get("id", ""),
        text=text,
        name=call.get("name", ""),
        arguments=call.get("arguments", ""),
        input_tokens=usage.get("input_tokens"),
        output_tokens=usage.get("output_tokens"),
        failed=error,
    )


async def decode_sse(lines: AsyncIterable[str], emit: Delta) -> Reply:
    """合并同一 SSE 事件的多行 data，拒绝半截工具和异常大的输入。"""
    data: list[str] = []
    size = 0
    async for line in lines:
        size += len(line)
        if size > 4_000_000:
            raise RunError("response_limit")
        if line.startswith("data:"):
            data.append(line[5:].lstrip())
        if line or not data:
            continue
        payload = "\n".join(data)
        data.clear()
        if payload == "[DONE]":
            break
        item = json.loads(payload)
        match item.get("type"):
            case "response.output_text.delta":
                emit(str(item["delta"]))
            case "response.completed" | "response.incomplete" | "response.failed":
                body = item["response"]
                if item["type"] != "response.completed":
                    body["status"] = "incomplete"
                return normalize(body)
            case "error":
                raise RunError("provider_error")
    raise RunError("stream_interrupted")
