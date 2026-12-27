"""回环 JSON-RPC 2.0，单请求连接与长度上限。"""

import asyncio
import json
import secrets
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

from concuragent.contracts.run import RunError
from concuragent.contracts.tools import ReadError
from concuragent.storage.artifacts import publish

LIMIT = 1024 * 1024
Data = dict[str, Any]
Handler = Callable[[str, Data], Awaitable[Data]]


def encode(value: Data) -> bytes:
    buf = json.dumps(value, ensure_ascii=False).encode() + b"\n"
    if len(buf) > LIMIT:
        raise RunError("frame_limit")
    return buf


class Server:
    def __init__(self, home: Path, dispatch: Handler) -> None:
        self.path = home / "core.json"
        self.dispatch = dispatch
        self.secret = secrets.token_hex(32)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        identity = None
        try:
            async with asyncio.timeout(20):
                try:
                    msg = json.loads(await reader.readline())
                    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
                        raise RunError("bad_protocol")
                    if not secrets.compare_digest(self.secret, msg["token"]):
                        raise RunError("unauthorized")
                    identity = msg["id"]
                    if not isinstance(identity, str) or not isinstance(msg["params"], dict):
                        raise RunError("bad_request")
                    result = await self.dispatch(msg["method"], msg["params"])
                    raw = encode({"jsonrpc": "2.0", "id": identity, "result": result})
                except (RunError, ReadError, ValueError, TypeError, KeyError, OSError) as exc:
                    message = str(exc) if isinstance(exc, (RunError, ReadError)) else "bad_request"
                    raw = encode(
                        {
                            "jsonrpc": "2.0",
                            "id": identity,
                            "error": {"code": -32001, "message": message},
                        }
                    )
                writer.write(raw)
                await writer.drain()
        except (TimeoutError, ConnectionError):
            pass
        finally:
            writer.close()

    async def __aenter__(self) -> "Server":
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0, limit=LIMIT)
        port = self.server.sockets[0].getsockname()[1]
        try:
            publish(self.path, encode({"port": port, "token": self.secret}))
        except BaseException:
            self.server.close()
            await self.server.wait_closed()
            raise
        return self

    async def __aexit__(self, *args: object) -> None:
        self.server.close()
        await self.server.wait_closed()
        await asyncio.to_thread(self.path.unlink, missing_ok=True)


class Client:
    def __init__(self, home: Path) -> None:
        self.path = home / "core.json"

    async def call(self, method: str, **params: Any) -> Data:
        """每次重读服务信息，断开后只恢复订阅，不重放写请求。"""
        async with asyncio.timeout(25):
            endpoint = json.loads(await asyncio.to_thread(self.path.read_bytes))
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", endpoint["port"], limit=LIMIT
            )
            identity = uuid4().hex
            try:
                writer.write(
                    encode(
                        {
                            "jsonrpc": "2.0",
                            "id": identity,
                            "token": endpoint["token"],
                            "method": method,
                            "params": params,
                        }
                    )
                )
                await writer.drain()
                response = json.loads(await reader.readline())
            finally:
                writer.close()
                await writer.wait_closed()
        if "error" in response:
            raise RunError(response["error"]["message"])
        if response["id"] != identity or response["jsonrpc"] != "2.0":
            raise RunError("bad_response")
        result: Data = response["result"]
        return result
