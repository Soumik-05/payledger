"""FastAPI application factory.

Run:  uvicorn --factory payledger.api.app:create_app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import Engine, text

from payledger.api import admin
from payledger.config import Settings, get_settings
from payledger.db import make_engine
from payledger.ingest import router as ingest_router
from payledger.observability.logging import configure_logging


def create_app(settings: Settings | None = None, engine: Engine | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    owns_engine = engine is None
    engine = engine or make_engine(settings.database_url)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        if owns_engine:
            engine.dispose()

    app = FastAPI(
        title="PayLedger",
        version="1.0.0",
        description="Idempotent payment webhook processing with a double-entry ledger.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine = engine

    app.include_router(ingest_router.router)
    app.include_router(admin.router)

    @app.get("/healthz", tags=["ops"])
    async def healthz() -> Response:
        def ping() -> None:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))

        try:
            await run_in_threadpool(ping)
        except Exception:
            return JSONResponse({"status": "database unavailable"}, status_code=503)
        return JSONResponse({"status": "ok"})

    @app.get("/metrics", tags=["ops"], include_in_schema=False)
    async def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app
