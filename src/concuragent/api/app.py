"""FastAPI application and Uvicorn configuration for the Core's event loop."""

from asyncio import Lock
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING
from weakref import WeakValueDictionary

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.staticfiles import StaticFiles
from uvicorn import Config

from concuragent.contracts.run import RunError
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
from .routes_workflow import router as workflow_router

if TYPE_CHECKING:
    from concuragent.app.workflow_browser import BrowserWorkflow

_BOOTSTRAP_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def create_bff_app(
    home: Path,
    config: BffConfig,
    *,
    run_root: Path | None = None,
    artifacts_dir: Path | None = None,
    dist: Path | None = None,
    publish_metadata: bool = True,
    clock: Clock = monotonic,
    enable_control: bool = False,
    browser_workflow: "BrowserWorkflow | None" = None,
    cleanup: Cleanup | None = None,
    inspect_side_effect: Inspector | None = None,
) -> FastAPI:
    """Create a fresh local session boundary; Core defers publication until ready."""
    root = home.resolve()
    sessions = SessionManager(config.bootstrap_ttl_seconds, clock=clock)
    app = FastAPI(title="ConcurAgent BFF", version="0.1.0", docs_url=None, redoc_url=None)
    app.state.home = root
    app.state.run_root = run_root.resolve() if run_root is not None else None
    app.state.artifacts_dir = (artifacts_dir or root / "artifacts").resolve()
    app.state.config = config
    app.state.sessions = sessions
    app.state.enable_control = enable_control
    app.add_middleware(SecurityMiddleware, config=config, sessions=sessions)
    app.include_router(router)
    if enable_control:
        if browser_workflow is not None:
            raise RunError("incompatible_bff_controls")
        app.state.cleanup = cleanup
        app.state.inspect_side_effect = inspect_side_effect
        app.state.recovery_locks = WeakValueDictionary[str, Lock]()
        app.include_router(control_router)
    if browser_workflow is not None:
        app.state.browser_workflow = browser_workflow
        app.include_router(workflow_router)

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

    if dist is not None:
        _mount_dist(app, config, dist, root, app.state.artifacts_dir)
    if publish_metadata:
        publish_bff_info(app)
    return app


def publish_bff_info(app: FastAPI) -> None:
    home: Path = app.state.home
    config: BffConfig = app.state.config
    sessions: SessionManager = app.state.sessions
    if sessions.bootstrap_code is None:
        raise RunError("bootstrap_unavailable")
    write_bff_info(home, config, f"{config.origin}/__bootstrap?code={sessions.bootstrap_code}")


def _mount_dist(app: FastAPI, config: BffConfig, path: Path, home: Path, artifacts: Path) -> None:
    dist = path.resolve()
    if config.dev_origin is not None or any(
        dist.is_relative_to(private) or private.is_relative_to(dist)
        for private in (home, artifacts)
    ):
        raise RunError("invalid_bff_dist")
    index, assets = dist / "index.html", dist / "assets"
    if not index.is_file() or index.resolve() != index or assets.resolve() != assets:
        raise RunError("invalid_bff_dist")
    static = StaticFiles(directory=dist)

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    async def index_page(request: Request) -> Response:
        return await static.get_response("index.html", request.scope)

    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")


def uvicorn_config(app: FastAPI, config: BffConfig) -> Config:
    """Keep bootstrap URLs out of access logs when the Core embeds Uvicorn."""
    return Config(
        app,
        host=config.host,
        port=config.port,
        access_log=False,
        proxy_headers=False,
        ws="none",
        log_config=None,
        timeout_graceful_shutdown=5,
    )
