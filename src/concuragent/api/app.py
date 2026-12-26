"""FastAPI application and Uvicorn configuration for the Core's event loop."""

from asyncio import Lock
from pathlib import Path
from time import monotonic
from weakref import WeakValueDictionary

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from uvicorn import Config

from concuragent.workflow.recovery import Cleanup, Inspector

from .auth import (
    SESSION_COOKIE,
    BffConfig,
    Clock,
    SecurityMiddleware,
    SessionManager,
    write_bff_info,
)
from .routes_control import router as control_router
from .routes_read import router

_BOOTSTRAP_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def create_bff_app(
    home: Path,
    config: BffConfig,
    *,
    artifacts_dir: Path | None = None,
    clock: Clock = monotonic,
    enable_control: bool = False,
    cleanup: Cleanup | None = None,
    inspect_side_effect: Inspector | None = None,
) -> FastAPI:
    """Create a fresh local session boundary and publish metadata for the launcher."""
    root = home.resolve()
    sessions = SessionManager(config.bootstrap_ttl_seconds, clock=clock)
    bootstrap_url = f"{config.origin}/__bootstrap?code={sessions.bootstrap_code}"
    write_bff_info(root, config, bootstrap_url)
    app = FastAPI(title="ConcurAgent BFF", version="0.1.0", docs_url=None, redoc_url=None)
    app.state.home = root
    app.state.artifacts_dir = (artifacts_dir or root / "artifacts").resolve()
    app.state.config = config
    app.state.sessions = sessions
    app.state.enable_control = enable_control
    app.add_middleware(SecurityMiddleware, config=config, sessions=sessions)
    app.include_router(router)
    if enable_control:
        app.state.cleanup = cleanup
        app.state.inspect_side_effect = inspect_side_effect
        app.state.recovery_locks = WeakValueDictionary[str, Lock]()
        app.include_router(control_router)

    @app.get("/__bootstrap", include_in_schema=False)
    async def bootstrap(request: Request) -> Response:
        codes = request.query_params.getlist("code")
        session_id = sessions.consume_bootstrap(codes[0]) if len(codes) == 1 else None
        if session_id is None:
            return JSONResponse(
                {"detail": "invalid_bootstrap"}, status_code=401, headers=_BOOTSTRAP_HEADERS
            )
        location = f"{config.dev_origin}/" if config.dev_origin else "/"
        response = RedirectResponse(location, status_code=303, headers=_BOOTSTRAP_HEADERS)
        response.set_cookie(
            SESSION_COOKIE, session_id, httponly=True, samesite="strict", path="/api"
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, __: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": "invalid_request"}, status_code=422)

    return app


def uvicorn_config(app: FastAPI, config: BffConfig) -> Config:
    """Keep bootstrap URLs out of access logs when the Core embeds Uvicorn."""
    return Config(app, host=config.host, port=config.port, access_log=False, proxy_headers=False)
