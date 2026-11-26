"""ASGI app: dashboard API at /api, MCP at /mcp, React dashboard at /."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import config, db, repocopy, ssh, status
from .agent.runner import runner
from .api.routes import needs_setup, router
from .mcpserver import BearerAuth, build_app, mcp

log = logging.getLogger("vpsmon")
STATIC = Path(__file__).parent / "static"

mcp_app = build_app()
_tasks: list[asyncio.Task] = []


def start_background() -> None:
    """Start the code-copy watcher and server checks once setup is done. Safe to call twice."""
    if _tasks or needs_setup():
        return
    config.load(force=True)
    runner.recover()
    _tasks.append(repocopy.start(runner.on_commit))
    _tasks.append(asyncio.create_task(status.loop(), name="status-loop"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    app.state.start_background = start_background
    start_background()
    async with mcp.session_manager.run():
        yield
    for t in _tasks:
        t.cancel()
    if runner.busy():
        runner.task.cancel()  # type: ignore[union-attr]
    await ssh.close_all()


api = FastAPI(title="VPS Monitor", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
api.include_router(router)


@api.exception_handler(Exception)
async def _unhandled(request, exc):
    log.exception("unhandled error")
    return JSONResponse({"detail": f"internal error: {type(exc).__name__}"}, status_code=500)


if (STATIC / "assets").is_dir():
    api.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")


@api.get("/{path:path}", include_in_schema=False)
async def spa(path: str):
    if path.startswith("api/"):
        return JSONResponse({"detail": "not found"}, status_code=404)
    f = STATIC / path
    if path and f.is_file() and STATIC in f.resolve().parents:
        return FileResponse(f)
    index = STATIC / "index.html"
    if index.is_file():
        return FileResponse(index)
    return JSONResponse({"detail": "dashboard not built; run: cd frontend && npm install && npm run build"}, 404)


_mcp = BearerAuth(mcp_app)


async def app(scope, receive, send):
    """Send /mcp to the MCP server (token auth), everything else to the dashboard app."""
    if scope["type"] == "http" and (scope["path"] == "/mcp" or scope["path"].startswith("/mcp/")):
        if needs_setup():
            await send({"type": "http.response.start", "status": 409, "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": b'{"detail":"setup_required"}'})
            return
        return await _mcp(scope, receive, send)
    return await api(scope, receive, send)
