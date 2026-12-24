"""Celery worker. Start it with: celery -A app.worker worker --loglevel=info"""

import uuid

from celery import Celery
from celery.signals import worker_process_init

from app.config import get_settings
from app.db import get_engine
from app.errors import RetryLater
from app.jobs import get_pipeline

settings = get_settings()

celery = Celery("docintel", broker=settings.redis_url)
celery.conf.update(
    task_ignore_result=True,  # Results live in the database.
    task_acks_late=True,  # A job lost with its worker goes back to the queue.
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,  # Long jobs should not wait behind each other.
    broker_connection_retry_on_startup=True,
    broker_transport_options={"visibility_timeout": 6 * 3600},
    timezone="UTC",
)


@celery.task(bind=True, max_retries=None, name="docintel.process_document")
def process_document(self, document_id: str) -> None:
    try:
        get_pipeline().run(uuid.UUID(document_id))
    except RetryLater as exc:
        raise self.retry(countdown=exc.seconds) from exc


@worker_process_init.connect
def use_own_connections(**_: object) -> None:
    """Worker processes are forked and must not share the parent's database connections."""
    get_engine().dispose(close=False)
