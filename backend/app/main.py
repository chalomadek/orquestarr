"""Punto de entrada: API pública + frontend (puerto público) y API interna (puerto interno)."""
from __future__ import annotations

import asyncio
import logging
import logging.handlers
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .api import auth, jobs, library, maintenance, review, sources, system, publish
from .config import APP_NAME, APP_VERSION, get_config
from .db import get_conn, init_db
from .scheduler import Scheduler
from .security import ensure_internal_token, ensure_setup_token

log = logging.getLogger("orquestarr")


def setup_logging() -> None:
    cfg = get_config()
    root = logging.getLogger()
    if getattr(root, "_orq_configured", False):
        return
    root.setLevel(cfg.log_level)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(sh)
    try:
        cfg.logs_dir.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(cfg.logs_dir / "backend.log", maxBytes=5_000_000, backupCount=5,
                                                  encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass
    logging.getLogger("httpx").setLevel(logging.WARNING)
    root._orq_configured = True  # type: ignore[attr-defined]


def startup_checks() -> None:
    cfg = get_config()
    init_db()
    ensure_internal_token()
    with get_conn() as conn:
        token = ensure_setup_token(conn)
    if token:
        log.warning("=" * 70)
        log.warning("CONFIGURACIÓN INICIAL PENDIENTE. Token de un solo uso: %s", token)
        log.warning("También disponible en %s (solo lectura para el propietario).", cfg.setup_token_path)
        log.warning("=" * 70)
    if not cfg.music_root.is_dir():
        log.error("La biblioteca %s no existe o no está montada. Revise MUSIC_PATH en .env", cfg.music_root)
    elif not os.access(cfg.music_root, os.W_OK):
        log.warning("La biblioteca %s no es escribible: no se podrán guardar archivos .lrc", cfg.music_root)


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    startup_checks()
    scheduler = None
    if not get_config().disable_background:
        scheduler = Scheduler()
        await scheduler.start()
    log.info("%s %s iniciado", APP_NAME, APP_VERSION)
    yield
    if scheduler:
        await scheduler.stop()


def create_app() -> FastAPI:
    cfg = get_config()
    app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url="/api/openapi.json")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; media-src 'self' blob:; style-src 'self' 'unsafe-inline';"
            " script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    for r in (auth.router, library.router, jobs.router, review.router, sources.router, system.router,
              maintenance.router, publish.router):
        app.include_router(r)

    @app.get("/api/health")
    def health():
        return {"ok": True, "version": APP_VERSION}

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.exception("Error no controlado en %s", request.url.path)
        return JSONResponse({"detail": "error interno del servidor"}, status_code=500)

    frontend: Path = cfg.frontend_dir
    if (frontend / "index.html").is_file():
        if (frontend / "assets").is_dir():
            app.mount("/assets", StaticFiles(directory=frontend / "assets"), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa(full_path: str):
            if full_path.startswith("api/"):
                return JSONResponse({"detail": "no encontrado"}, status_code=404)
            candidate = (frontend / full_path).resolve()
            if full_path and candidate.is_file() and frontend.resolve() in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(frontend / "index.html", headers={"Cache-Control": "no-cache"})
    return app


async def serve() -> None:
    import uvicorn

    from .internal import create_internal_app

    setup_logging()
    cfg = get_config()
    forwarded = os.environ.get("ORQ_FORWARDED_ALLOW_IPS", "127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16")
    public = uvicorn.Server(uvicorn.Config(create_app(), host="0.0.0.0", port=cfg.public_port, proxy_headers=True,
                                           forwarded_allow_ips=forwarded, log_level="warning", access_log=False,
                                           server_header=False))
    internal = uvicorn.Server(uvicorn.Config(create_internal_app(), host="0.0.0.0", port=cfg.internal_port,
                                             log_level="warning", access_log=False, server_header=False))
    internal.install_signal_handlers = lambda: None  # type: ignore[method-assign]

    async def run_internal():
        # La API interna se inicia cuando la pública ya inicializó la BD.
        while not public.started:
            await asyncio.sleep(0.2)
        await internal.serve()

    task = asyncio.create_task(run_internal())
    try:
        await public.serve()
    finally:
        internal.should_exit = True
        await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(serve())
