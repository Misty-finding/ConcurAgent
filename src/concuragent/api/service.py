"""Run the loopback HTTP listener on the Core's event loop."""

import asyncio
import socket
import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import FastAPI
from uvicorn import Server

from concuragent.contracts.run import RunError

from .app import create_bff_app, publish_bff_info, uvicorn_config
from .auth import BffConfig

if TYPE_CHECKING:
    from concuragent.app.workflow_browser import BrowserWorkflow


class _EmbeddedServer(Server):
    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        # asyncio.run in the CLI owns Ctrl+C and cancels the enclosing Core task.
        yield

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        try:
            await super().startup(sockets=sockets)
        except SystemExit:
            raise RunError("bff_startup_failed") from None


@dataclass(frozen=True, slots=True)
class BffService:
    app: FastAPI
    task: asyncio.Task[None]
    server: _EmbeddedServer

    def publish(self) -> None:
        publish_bff_info(self.app)

    def stop(self) -> None:
        self.server.should_exit = True

    async def wait_for_stop(self, stop: asyncio.Event) -> None:
        waiter = asyncio.create_task(stop.wait())
        try:
            done, _ = await asyncio.wait({waiter, self.task}, return_when=asyncio.FIRST_COMPLETED)
            if self.task in done:
                await self.task
                raise RunError("bff_stopped")
        finally:
            waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)


@asynccontextmanager
async def serve_bff(
    home: Path,
    config: BffConfig,
    *,
    run_root: Path,
    dist: Path | None,
    artifacts_dir: Path | None,
    browser_workflow: "BrowserWorkflow | None" = None,
) -> AsyncIterator[BffService]:
    # Call only with the Core service writer lock held.
    path = home / "bff.json"
    app = create_bff_app(
        home,
        config,
        run_root=run_root,
        artifacts_dir=artifacts_dir,
        dist=dist,
        publish_metadata=False,
        browser_workflow=browser_workflow,
    )
    with socket.socket() as sock:
        if sys.platform == "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((config.host, config.port))
        server = _EmbeddedServer(uvicorn_config(app, config))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        if task.done():
                            await task
                            raise RunError("bff_startup_failed")
                        await asyncio.sleep(0.01)
            except TimeoutError:
                task.cancel()
                raise RunError("bff_startup_timeout") from None
            yield BffService(app, task, server)
        finally:
            try:
                path.unlink(missing_ok=True)
            finally:
                server.should_exit = True
                await asyncio.gather(task, return_exceptions=True)
