"""Bootstrap-cookie authentication for the local BFF."""

import json
import logging
import re
import secrets
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from time import monotonic
from typing import Annotated, Literal

from fastapi import Depends, HTTPException, Request
from fastapi.security import APIKeyCookie
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from concuragent.storage.artifacts import publish

SESSION_COOKIE = "concuragent_session"
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_DEV_ORIGIN = re.compile(r"http://127\.0\.0\.1(?::([1-9][0-9]{0,4}))?/?")
_CODE_RE = re.compile(r"(\bcode=)[^&\s#\"']+", re.IGNORECASE)
logger = logging.getLogger(__name__)

type Clock = Callable[[], float | datetime]


class BffConfig(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    host: Literal["127.0.0.1"] = "127.0.0.1"
    port: int = Field(ge=1, le=65535)
    dev_origin: str | None = None
    bootstrap_ttl_seconds: int = Field(default=60, ge=1, le=60)

    @field_validator("dev_origin")
    @classmethod
    def local_dev_origin(cls, value: str | None) -> str | None:
        if value is None:
            return None
        match = _DEV_ORIGIN.fullmatch(value)
        if match is None or (match[1] is not None and int(match[1]) > 65535):
            raise ValueError("dev_origin must be a loopback HTTP origin")
        return "http://127.0.0.1" if match[1] in (None, "80") else value.rstrip("/")

    @property
    def origin(self) -> str:
        return f"http://{self.host}" if self.port == 80 else f"http://{self.host}:{self.port}"


class SessionManager:
    """All operations run without suspension on the Core event loop."""

    def __init__(self, ttl_seconds: int = 60, *, clock: Clock = monotonic) -> None:
        self._clock = clock
        self.bootstrap_code: str | None = secrets.token_urlsafe(32)
        self._expires = self._now() + ttl_seconds
        self._sessions: dict[str, str] = {}

    def _now(self) -> float:
        value = self._clock()
        return value.timestamp() if isinstance(value, datetime) else value

    def consume_bootstrap(self, supplied: str) -> str | None:
        code = self.bootstrap_code
        if code is None:
            return None
        if self._now() >= self._expires:
            self.bootstrap_code = None
            return None
        if not secrets.compare_digest(code.encode(), supplied.encode()):
            return None
        self.bootstrap_code = None
        session_id = secrets.token_urlsafe(32)
        self._sessions[session_id] = secrets.token_urlsafe(32)
        return session_id

    def csrf_for(self, session_id: str) -> str | None:
        return self._sessions.get(session_id)


def write_bff_info(home: Path, config: BffConfig, bootstrap_url: str) -> Path:
    """Atomically publish the local launcher's connection information."""
    target = home / "bff.json"
    metadata = {
        "host": config.host,
        "port": config.port,
        "dev_origin": config.dev_origin,
        "bootstrap_url": bootstrap_url,
    }
    publish(target, (json.dumps(metadata, ensure_ascii=False) + "\n").encode())
    return target


def redact_bootstrap(text: str) -> str:
    """Remove bootstrap code values from launcher diagnostics."""
    return _CODE_RE.sub(r"\1[REDACTED]", text)


async def require_session(
    request: Request,
    cookie: Annotated[str | None, Depends(APIKeyCookie(name=SESSION_COOKIE, auto_error=False))],
) -> str:
    """Authenticate at the router boundary and describe the cookie in OpenAPI."""
    sessions: SessionManager = request.app.state.sessions
    csrf = sessions.csrf_for(cookie or "")
    if csrf is None:
        raise HTTPException(401, "unauthenticated")
    return csrf


class SecurityMiddleware:
    """Check the actual Host header, without trusting forwarding headers."""

    def __init__(self, app: ASGIApp, config: BffConfig, sessions: SessionManager) -> None:
        self.app = app
        self.sessions = sessions
        self.hosts = {f"{config.host}:{config.port}"}
        if config.port == 80:
            self.hosts.add(config.host)
        self.origins = {config.origin, config.dev_origin} - {None}

    def _check(self, request: HTTPConnection, method: str) -> JSONResponse | None:
        hosts = request.headers.getlist("host")
        if len(hosts) != 1 or hosts[0] not in self.hosts:
            return JSONResponse({"detail": "forbidden_host"}, status_code=403)
        origins = request.headers.getlist("origin")
        if origins and (len(origins) != 1 or origins[0] not in self.origins):
            return JSONResponse({"detail": "forbidden_origin"}, status_code=403)
        if method not in _SAFE_METHODS:
            csrf = self.sessions.csrf_for(request.cookies.get(SESSION_COOKIE, ""))
            if csrf is None:
                return JSONResponse({"detail": "unauthenticated"}, status_code=401)
            supplied = request.headers.getlist("x-csrf-token")
            if len(supplied) != 1 or not secrets.compare_digest(
                csrf.encode(), supplied[0].encode()
            ):
                return JSONResponse({"detail": "csrf_required"}, status_code=403)
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = finished = False

        async def send_response(message: Message) -> None:
            nonlocal started, finished
            if message["type"] == "http.response.start":
                started = True
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                finished = True
            await send(message)

        try:
            rejected = self._check(HTTPConnection(scope), scope["method"])
            await (rejected if rejected is not None else self.app)(scope, receive, send_response)
        except Exception:
            # Never pass an exception with request data to Uvicorn's traceback logger.
            logger.error("BFF request failed")
            if finished:
                return
            if started:
                await send({"type": "http.response.body", "body": b"", "more_body": False})
            else:
                await JSONResponse({"detail": "internal_error"}, status_code=500)(
                    scope, receive, send
                )
