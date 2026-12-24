"""Health checks and overview numbers."""

from fastapi import APIRouter, Response, status
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.api.common import AppSettings, DbSession
from app.models import Document, Invoice, Page
from app.processing.ocr import tesseract_version
from app.schemas import Stats
from app.security import CurrentUser

health = APIRouter(prefix="/health", tags=["system"])
router = APIRouter(tags=["system"])


@health.get("/live")
def live() -> dict[str, str]:
    return {"status": "ok"}


@health.get("/ready")
def ready(response: Response, session: DbSession, settings: AppSettings) -> dict[str, str]:
    """Check the services that processing depends on."""
    checks = {"database": "ok", "ocr": "ok" if tesseract_version(settings) else "missing"}
    try:
        session.execute(text("SELECT 1"))
    except SQLAlchemyError:
        checks["database"] = "unavailable"
    if settings.queue_backend == "celery":
        checks["queue"] = _redis_status(settings.redis_url)
    if any(value != "ok" for value in checks.values()):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return checks


@router.get("/stats")
def stats(session: DbSession, _: CurrentUser) -> Stats:
    documents = session.execute(select(Document.status, func.count()).group_by(Document.status))
    invoices = session.execute(select(Invoice.status, func.count()).group_by(Invoice.status))
    average = session.scalar(select(func.avg(Document.processing_ms)))
    return Stats(
        documents={name: count for name, count in documents},
        invoices={name: count for name, count in invoices},
        pages=session.scalar(select(func.count()).select_from(Page)) or 0,
        average_processing_ms=round(average) if average is not None else None,
    )


def _redis_status(url: str) -> str:
    import redis

    try:
        redis.Redis.from_url(url, socket_connect_timeout=2).ping()
    except redis.RedisError:
        return "unavailable"
    return "ok"
