import json

import httpx
import pytest
from pydantic import ValidationError

from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.run import RunError
from concuragent.model.responses import Responses
from concuragent.model.stream import normalize

SPEC = AgentSpec(prompt="inspect", model="demo")


async def test_stream_is_visible_but_only_final_call_is_executable() -> None:
    output = [dict(type="function_call", name="read", arguments='{"path":"a.py"}')]
    body = dict(id="r1", output=output, usage=dict(input_tokens=100, output_tokens=13))
    events = [
        dict(type="response.output_text.delta", delta="检查"),
        dict(type="response.function_call_arguments.delta", delta="bad"),
        dict(type="response.completed", response=body),
    ]

    def serve(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/v1/responses" and "authorization" not in req.headers
        return httpx.Response(
            200,
            text="".join(f"data: {json.dumps(e)}\n\n" for e in events),
            headers={"content-type": "text/event-stream"},
        )

    visible: list[str] = []
    reply = await Responses(httpx.MockTransport(serve)).send(SPEC, b"{}", "one", visible.append)
    assert reply.usage == 113 and visible == ["检查"]
    assert reply.name == "read" and reply.arguments == output[0]["arguments"]


@pytest.mark.parametrize(
    ("code", "content", "error"),
    [
        (200, 'data: {"type":"response.function_call_arguments.delta"}\n\n', "stream_interrupted"),
        (200, "data: broken\n\n", "invalid_response"),
        (429, "", "http_429"),
        (200, 'data: {"type":"error"}\n\n', "provider_error"),
    ],
)
async def test_no_automatic_retry(code: int, content: str, error: str) -> None:
    calls = []

    def serve(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        return httpx.Response(code, text=content, headers={"content-type": "text/event-stream"})

    with pytest.raises(RunError, match=error):
        await Responses(httpx.MockTransport(serve)).send(SPEC, b"{}", "one", print)
    assert len(calls) == 1


def test_no_implicit_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CONCURAGENT_API_KEY", raising=False)
    with pytest.raises(RunError, match="missing_api_key"):
        Responses().headers(SPEC)
    monkeypatch.setenv("CONCURAGENT_API_KEY", "fake")
    assert Responses().headers(SPEC)["Authorization"] == "Bearer fake"
    assert not Responses().headers(
        AgentSpec(prompt="x", model="a", endpoint="http://localhost:123")
    )
    with pytest.raises(ValidationError):
        AgentSpec(prompt="x", model="m", endpoint="http://example.net")


def test_empty_incomplete_and_multiple_calls_are_not_success() -> None:
    assert normalize({}).failed == "empty_response"
    assert normalize({"status": "incomplete"}).failed == "incomplete_response"
    assert normalize({"output": [{"type": "function_call"}] * 2}).failed == "multiple_actions"
