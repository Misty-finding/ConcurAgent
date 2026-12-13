"""真实 loopback HTTP 和 SSE，校验原生工具回填与断流。"""

import asyncio
import json
from pathlib import Path

import pytest

from concuragent.contracts.agent import AgentSpec
from concuragent.reports.session import query
from concuragent.runtime.session import execute
from concuragent.runtime.start import start_agent


@pytest.mark.parametrize("disconnect", [False, True])
async def test_responses_server(tmp_path: Path, disconnect: bool) -> None:
    seen = []

    async def handle(reader, writer):
        headers = await reader.readuntil(b"\r\n\r\n")
        size = int(headers.lower().split(b"content-length: ")[1].split(b"\r")[0])
        packet = json.loads(await reader.readexactly(size))
        seen.append(packet)
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
        )
        if len(seen) == 1:
            item = {
                "type": "function_call",
                "call_id": "call_original",
                "name": "read",
                "arguments": json.dumps({"path": "calc.py"}),
            }
        else:
            item = {
                "type": "message",
                "content": [{"type": "output_text", "text": "calc.py returns 0"}],
            }
        event = {
            "type": "response.completed",
            "response": {"output": [item], "usage": {"input_tokens": 150, "output_tokens": 20}},
        }
        if not disconnect:
            writer.write(b"data: " + json.dumps(event).encode() + b"\n\n")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async with await asyncio.start_server(handle, "127.0.0.1", 0) as server:
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"
        spec = AgentSpec(prompt="Read calc.py", model="demo", endpoint=url, max_output=768)
        key = await start_agent(
            tmp_path, Path(__file__).parents[2] / "examples/mini", spec, tokens=12000, turns=3
        )
        await execute(tmp_path, key)
        await execute(tmp_path, key)
        result = await query(tmp_path, key)
    if disconnect:
        assert result["error"] == "stream_interrupted" and len(seen) == 1
        assert result["budget"]["unknown"] > 0
    else:
        assert result["status"] == "completed" and len(seen) == 2
        call, out = seen[1]["input"][-2:]
        assert call["call_id"] == out["call_id"] == "call_original"
        assert out["type"] == "function_call_output" and "return 0" in out["output"]
