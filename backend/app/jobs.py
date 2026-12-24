"""Background jobs, either on Celery workers or on threads inside the API process."""

import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from functools import lru_cache
from typing import Protocol

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.db import get_session_factory
from app.errors import RetryLater
from app.extraction.llm import create_client
from app.models import Document, DocumentStatus, now
from app.pipeline import Pipeline

logger = logging.getLogger(__name__)


class JobQueue(Protocol):
    def submit(self, document_id: uuid.UUID) -> None: ...

    def close(self) -> None: ...


class LocalQueue:
    """Thread pool for development and small installations. No extra services are needed."""

    def __init__(self, pipeline: Pipeline, workers: int) -> None:
        self._pipeline = pipeline
        self._pool = ThreadPoolExecutor(workers, thread_name_prefix="job")

    def submit(self, document_id: uuid.UUID) -> None:
        self._pool.submit(self._work, document_id)

    def close(self) -> None:
        self._pool.shutdown(wait=True, cancel_futures=True)

    def _work(self, document_id: uuid.UUID) -> None:
        while True:
            try:
                return self._pipeline.run(document_id)
            except RetryLater as exc:
                time.sleep(exc.seconds)
            except Exception:
                logger.exception("Job for document %s crashed", document_id)
                return None


class CeleryQueue:
    """Sends jobs to Redis, where any number of workers can pick them up."""

    def submit(self, document_id: uuid.UUID) -> None:
        from app.worker import process_document

        process_document.delay(str(document_id))

    def close(self) -> None:
        pass


@lru_cache
def get_pipeline() -> Pipeline:
    settings = get_settings()
    return Pipeline(get_session_factory(), settings, create_client(settings))


@lru_cache
def get_queue() -> JobQueue:
    settings = get_settings()
    if settings.queue_backend == "celery":
        return CeleryQueue()
    return LocalQueue(get_pipeline(), settings.local_workers)


def recover_jobs(
    sessions: sessionmaker[Session], queue: JobQueue, settings: Settings, at_startup: bool = False
) -> int:
    """Submit jobs again when their worker has died or their message was lost.

    Submitting a job once too often is harmless, because only one worker can claim it.
    """
    stale = now() - timedelta(seconds=settings.stale_after_seconds)
    lost = now() - timedelta(seconds=settings.queue_patience_seconds)
    last_sign = func.coalesce(Document.heartbeat_at, Document.created_at)
    interrupted = or_(
        (Document.status == DocumentStatus.PROCESSING) & (last_sign < stale),
        (Document.status == DocumentStatus.QUEUED) & (last_sign < lost),
    )
    if at_startup and settings.queue_backend == "local":  # The threads of the old process are gone.
        interrupted = Document.status.in_([DocumentStatus.QUEUED, DocumentStatus.PROCESSING])
    with sessions() as session, session.begin():
        documents = session.scalars(select(Document).where(interrupted)).all()
        for document in documents:
            document.status = DocumentStatus.QUEUED
            document.stage = "queued"
            document.heartbeat_at = now()
    for document in documents:
        queue.submit(document.id)
    if documents:
        logger.info("Resumed %d interrupted job(s)", len(documents))
    return len(documents)
