"""FastAPI application."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware

from app.api import crosschecks, documents, invoices, search, system
from app.config import Settings, get_settings
from app.db import get_session_factory, migrate
from app.jobs import JobQueue, get_queue, recover_jobs
from app.security import add_security_headers

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    if settings.auto_migrate:
        migrate()
    queue = get_queue()
    recover_jobs(get_session_factory(), queue, settings, at_startup=True)
    watchdog = asyncio.create_task(_watch_jobs(settings, queue))
    yield
    watchdog.cancel()
    queue.close()


async def _watch_jobs(settings: Settings, queue: JobQueue) -> None:
    """Look for interrupted jobs from time to time, for as long as the API runs."""
    while True:
        await asyncio.sleep(settings.stale_after_seconds)
        try:
            await run_in_threadpool(recover_jobs, get_session_factory(), queue, settings)
        except Exception:
            logger.exception("Could not look for interrupted jobs")


def create_app() -> FastAPI:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    app = FastAPI(
        title="Document Intelligence API",
        version="1.0.0",
        description="Reads invoices and receipts, checks them and makes them searchable.",
        lifespan=lifespan,
    )
    app.middleware("http")(add_security_headers)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["X-API-Key", "Content-Type"],
    )
    app.include_router(system.health)
    for module in (documents, invoices, search, crosschecks, system):
        app.include_router(module.router, prefix="/api/v1")
    return app


app = create_app()
