"""FastAPI application factory. Serves the JSON API and, when present, the built UI."""
from __future__ import annotations

import logging
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Mapping, Optional

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

from . import api
from .auth import LoginLimiter
from .blocking import Blocker
from .config import ConfigError, Settings
from .ingest import Ingestor, Poller

log = logging.getLogger("app")

# Emotion (MUI's styling engine) injects <style> tags, so style-src needs 'unsafe-inline'.
CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


@dataclass
class Context:
    settings: Settings
    ingestor: Ingestor
    poller: Poller
    blocker: Blocker
    limiter: LoginLimiter
    # Held across "read current blocks -> apply -> update DB" so concurrent
    # block/unblock requests cannot overwrite each other's change.
    block_lock: threading.Lock = field(default_factory=threading.Lock)


class SecurityHeaders(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", CSP)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cache-Control", "no-store")
        return response


def create_app(env: Optional[Mapping[str, str]] = None, start_poller: bool = True) -> FastAPI:
    # Raises ConfigError (and so refuses to start) when ADMIN_PASSWORD is missing.
    settings = Settings.from_env(env)

    ingestor = Ingestor(settings)
    poller = Poller(ingestor)
    blocker = Blocker(settings)
    ctx = Context(settings, ingestor, poller, blocker, LoginLimiter())

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_poller:
            poller.start()
        try:
            yield
        finally:
            poller.stop()

    app = FastAPI(
        title="Caddy Log Monitor",
        lifespan=lifespan,
        docs_url=None, redoc_url=None, openapi_url=None,  # no schema exposure on the LAN
    )
    app.state.ctx = ctx
    app.add_middleware(SecurityHeaders)
    app.include_router(api.router)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        log.exception("unhandled error on %s", request.url.path)
        return JSONResponse({"detail": "Internal error"}, status_code=500)

    static = settings.static_dir
    if static and static.is_dir():
        index = static / "index.html"
        if (static / "assets").is_dir():
            app.mount("/assets", StaticFiles(directory=static / "assets"), name="assets")

        @app.get("/", include_in_schema=False)
        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str = ""):
            if path == "api" or path.startswith("api/"):
                return JSONResponse({"detail": "Not found"}, status_code=404)
            candidate = (static / path).resolve()
            if path and candidate.is_file() and static.resolve() in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(index)

    return app


def load_app():
    """Entry point for uvicorn. Fails fast with a readable message on bad config."""
    try:
        return create_app()
    except ConfigError as exc:
        raise SystemExit(f"Configuration error: {exc}")
    except OSError as exc:
        # Usually a missing or unwritable DATA_DIR or BLOCKLIST_DIR (check the volume mounts).
        raise SystemExit(f"Cannot use a data or blocklist directory: {exc}")
