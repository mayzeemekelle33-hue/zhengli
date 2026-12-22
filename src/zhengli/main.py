"""FastAPI application factory serving REST/SSE APIs and the built React SPA."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from zhengli import __version__
from zhengli.ai.idle_manager import StrataAutoStopManager
from zhengli.api.routes import build_router
from zhengli.config import ConfigStore
from zhengli.db.database import Database
from zhengli.engine import EventBus, FolderWatcher, ZhengliEngine
from zhengli.harness import HarnessRunner, McpClientManager
from zhengli.storage.volumes import refresh_and_remap_volumes
from zhengli.utils import is_subpath


def _find_web_dist() -> Path | None:
    candidates = [
        Path(__file__).resolve().parents[2] / "web" / "dist",
        Path.cwd() / "web" / "dist",
    ]
    for c in candidates:
        if (c / "index.html").is_file():
            return c
    return None


def create_app(
    data_dir: Path | None = None,
    *,
    auto_start_watcher: bool = False,
) -> FastAPI:
    config_store = ConfigStore(data_dir=data_dir)
    db = Database(config_store.db_path)
    db.recover_interrupted_jobs()
    events = EventBus()
    engine = ZhengliEngine(config_store=config_store, db=db, events=events)
    watcher = FolderWatcher(engine=engine)
    strata_manager = StrataAutoStopManager(config_store=config_store, db=db, events=events)
    mcp_manager = McpClientManager(config_store=config_store)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            await asyncio.to_thread(refresh_and_remap_volumes, db, sync_checkpoints=False)
        except Exception:
            pass
        strata_manager.start()
        if auto_start_watcher and any(w["enabled"] for w in db.list_watched_folders()):
            watcher.start()
        try:
            yield
        finally:
            mcp_manager.close_all()
            strata_manager.stop()
            watcher.stop()

    app = FastAPI(
        title="Zhengli (整理) Local File Organizer",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.config_store = config_store
    app.state.db = db
    app.state.events = events
    app.state.engine = engine
    app.state.watcher = watcher
    app.state.strata_manager = strata_manager
    app.state.mcp_manager = mcp_manager
    app.state.harness_runner = HarnessRunner(
        config_store=config_store,
        db=db,
        engine=engine,
        mcp_manager=mcp_manager,
    )

    # Allow Vite local dev server on localhost/127.0.0.1 only.
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(build_router())

    web_dist = _find_web_dist()
    if web_dist is not None:
        assets_dir = web_dist / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        def serve_spa(full_path: str) -> FileResponse:
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found")
            if full_path:
                candidate = (web_dist / full_path).resolve()
                if is_subpath(candidate, web_dist) and candidate.is_file():
                    return FileResponse(str(candidate))
            return FileResponse(str(web_dist / "index.html"))
    else:

        @app.get("/")
        def missing_frontend() -> HTMLResponse:
            return HTMLResponse(
                "<html><body style='font-family:sans-serif;padding:40px;max-width:640px'>"
                "<h2>Zhengli (整理) API is running</h2>"
                "<p>Frontend bundle <code>web/dist</code> was not found yet. Build it with:</p>"
                "<pre>cd web\nnpm install\nnpm run build</pre>"
                "<p>API docs: <a href='/docs'>/docs</a></p>"
                "</body></html>"
            )

    return app
