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
from .api.monitor_routes import router as monitor_router
from .api.routes import needs_setup, router
from .monitor.runner import manager as inv_manager
from .mcpserver import BearerAuth, build_app, mcp

log = logging.getLogger("vpsmon")
STATIC = Path(__file__).parent / "static"

_tasks: list[asyncio.Task] = []


def start_background() -> None:
    """Start the code-copy watcher and server checks once setup is done. Safe to call twice."""
    if _tasks or needs_setup():
        return
    config.load(force=True)
    runner.recover()
    inv_manager.recover()
    from .graph import store as _store
    _store.merge_alias_summaries()
    from .writeflow import apply as applymod
    cut = applymod.recover_interrupted()
    if cut:
        log.warning("changes %s were interrupted by a stop or crash; restore them from the Activity page", cut)
    _tasks.append(repocopy.start(runner.on_commit))
    _tasks.append(asyncio.create_task(status.loop(), name="status-loop"))
    inv_manager.schedule()   # queued investigations left from before a restart


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    from . import sandbox
    sb_ok, sb_msg = sandbox.self_test()
    if not sb_ok:
        log.error("SANDBOX BROKEN: %s. Agent scripts and write dry runs will fail until this is fixed.", sb_msg)
    app.state.start_background = start_background
    start_background()
    global _mcp
    _mcp = BearerAuth(build_app())   # a session manager can only run once, so make a fresh one per start
    async with mcp.session_manager.run():
        yield
    for t in _tasks:
        t.cancel()
    if runner.busy():
        runner.task.cancel()  # type: ignore[union-attr]
    for t in inv_manager.tasks.values():
        t.cancel()
    await ssh.close_all()


api = FastAPI(title="VPS Monitor", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
api.include_router(router)
api.include_router(monitor_router)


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


_mcp = BearerAuth(build_app())


async def app(scope, receive, send):
    """Send /mcp to the MCP server (token auth), everything else to the dashboard app."""
    if scope["type"] == "http" and (scope["path"] == "/mcp" or scope["path"].startswith("/mcp/")):
        if needs_setup():
            await send({"type": "http.response.start", "status": 409, "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": b'{"detail":"setup_required"}'})
            return
        return await _mcp(scope, receive, send)
    return await api(scope, receive, send)
