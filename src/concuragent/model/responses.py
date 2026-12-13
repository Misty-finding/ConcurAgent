"""无 SDK 隐式重试的单次 Responses 调用。"""

import os
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from concuragent.contracts.agent import AgentSpec, Reply
from concuragent.contracts.run import RunError
from concuragent.model.stream import Delta, decode_sse, normalize


@dataclass(frozen=True)
class Responses:
    transport: httpx.AsyncBaseTransport | None = None

    def headers(self, spec: AgentSpec) -> dict[str, str]:
        if self.transport is None and spec.endpoint == "https://offline.invalid":
            raise RunError("demo_requires_offline_provider")
        if self.transport is not None or urlsplit(spec.endpoint).hostname in {
            "localhost",
            "127.0.0.1",
            "::1",
        }:
            return {}
        if spec.endpoint != os.getenv("CONCURAGENT_BASE_URL", "https://api.openai.com/v1").rstrip(
            "/"
        ):
            raise RunError("endpoint_not_authorized")
        key = os.getenv("CONCURAGENT_API_KEY")
        if not key:
            raise RunError("missing_api_key")
        return {"Authorization": f"Bearer {key}"}

    async def send(self, spec: AgentSpec, payload: bytes, identity: str, emit: Delta) -> Reply:
        headers = {
            **self.headers(spec),
            "Content-Type": "application/json",
            "X-Client-Request-Id": identity,
        }
        try:
            async with httpx.AsyncClient(
                transport=self.transport, trust_env=False, follow_redirects=False, timeout=60
            ) as client:
                async with client.stream(
                    "POST", spec.endpoint + "/responses", headers=headers, content=payload
                ) as response:
                    response.raise_for_status()
                    if "text/event-stream" in response.headers.get("content-type", ""):
                        return await decode_sse(response.aiter_lines(), emit)
                    await response.aread()
                    return normalize(response.json())
        except httpx.HTTPStatusError as exc:
            raise RunError(f"http_{exc.response.status_code}") from None
        except httpx.HTTPError:
            raise RunError("transport_error") from None
        except (ValueError, TypeError, AttributeError, KeyError):
            raise RunError("invalid_response") from None
