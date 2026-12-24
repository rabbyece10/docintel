"""Retries, interruptions and other things that go wrong in production."""

import contextlib
import threading
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app import db, pipeline
from app.config import Settings
from app.errors import RetryLater, TransientError
from app.jobs import LocalQueue, recover_jobs
from app.models import Document, DocumentStatus, Invoice, Page, ProcessingEvent, now
from app.pipeline import Pipeline
from app.processing.pdf import read_pdf
from app.storage import save_upload
from evaluation.invoices import make_invoice


@pytest.fixture
def sessions(settings: Settings):
    return db.get_session_factory()


@pytest.fixture
def add(sessions, settings: Settings):
    """Store a file as a waiting document, without starting a job."""

    def store(path: Path, **values: object) -> uuid.UUID:
        with path.open("rb") as handle:
            stored = save_upload(handle, path.name, settings)
        with sessions() as session:
            document = Document(
                filename=path.name,
                stored_name=stored.name,
                sha256=stored.sha256,
                size_bytes=stored.size,
                kind=stored.kind,
                media_type=stored.media_type,
                uploaded_by="test",
                **values,
            )
            session.add(document)
            session.commit()
            return document.id

    return store


def load(sessions, document_id: uuid.UUID) -> Document:
    with sessions() as session:
        return session.get(Document, document_id)


class BrokenLlm:
    def complete(self, text: str) -> dict:
        raise TransientError("The LLM is not reachable.")


def test_outage_is_retried_and_then_reported(sessions, settings, add, make_pdf, invoice) -> None:
    settings = settings.model_copy(update={"extraction_mode": "llm", "max_attempts": 3})
    job = Pipeline(sessions, settings, BrokenLlm())
    document_id = add(make_pdf(invoice))
    for _ in range(2):
        with pytest.raises(RetryLater):
            job.run(document_id)
        assert load(sessions, document_id).status == DocumentStatus.QUEUED
    job.run(document_id)
    document = load(sessions, document_id)
    assert (document.status, document.error_code) == (DocumentStatus.FAILED, "service_unavailable")


def test_waiting_time_doubles(sessions, settings, add, make_pdf, invoice) -> None:
    settings = settings.model_copy(update={"extraction_mode": "llm", "retry_seconds": 10})
    job, document_id = Pipeline(sessions, settings, BrokenLlm()), add(make_pdf(invoice))
    waits = []
    for _ in range(2):
        with pytest.raises(RetryLater) as error:
            job.run(document_id)
        waits.append(error.value.seconds)
    assert waits == [10, 20]


def test_interrupted_job_continues_after_the_last_saved_page(
    sessions, settings, add, make_pdf, rng, monkeypatch
) -> None:
    document_id = add(make_pdf(*[make_invoice(rng) for _ in range(6)]))
    monkeypatch.setattr(pipeline, "PAGES_PER_COMMIT", 2)
    read_numbers: list[int] = []

    def crash_after_four(path, options, done=()):
        for page in read_pdf(path, options, done):
            if page.number == 5:
                raise TransientError("The worker lost its disk.")
            yield page

    def record(path, options, done=()):
        for page in read_pdf(path, options, done):
            read_numbers.append(page.number)
            yield page

    job = Pipeline(sessions, settings)
    monkeypatch.setattr(pipeline, "read_pdf", crash_after_four)
    with pytest.raises(RetryLater):
        job.run(document_id)
    monkeypatch.setattr(pipeline, "read_pdf", record)
    job.run(document_id)
    assert read_numbers == [5, 6]
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(Invoice)) == 6


def test_job_that_another_worker_holds_is_left_alone(sessions, settings, add, make_pdf, invoice) -> None:
    document_id = add(make_pdf(invoice), status=DocumentStatus.PROCESSING, heartbeat_at=now())
    with pytest.raises(RetryLater):
        Pipeline(sessions, settings).run(document_id)


def test_silent_worker_is_replaced(sessions, settings, add, make_pdf, invoice) -> None:
    long_ago = now() - timedelta(hours=1)
    document_id = add(make_pdf(invoice), status=DocumentStatus.PROCESSING, heartbeat_at=long_ago)
    Pipeline(sessions, settings).run(document_id)
    assert load(sessions, document_id).status == DocumentStatus.COMPLETED


def test_document_that_keeps_crashing_workers_is_given_up(sessions, settings, add, make_pdf, invoice) -> None:
    long_ago = now() - timedelta(hours=1)
    values = {"status": DocumentStatus.PROCESSING, "heartbeat_at": long_ago, "attempts": 3}
    document_id = add(make_pdf(invoice), **values)
    Pipeline(sessions, settings).run(document_id)
    assert load(sessions, document_id).error_code == "too_many_attempts"


def test_repeated_message_does_not_repeat_the_work(sessions, settings, add, make_pdf, invoice) -> None:
    document_id, job = add(make_pdf(invoice)), Pipeline(sessions, settings)
    job.run(document_id)
    job.run(document_id)
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(Invoice)) == 1
        assert session.scalar(select(func.count()).select_from(ProcessingEvent)) == 3


def test_unexpected_error_does_not_leak_details(
    sessions, settings, add, make_pdf, invoice, monkeypatch
) -> None:
    def explode(*_: object) -> None:
        raise RuntimeError("secret path /srv/data")

    monkeypatch.setattr(pipeline, "extract_from_pages", explode)
    document_id = add(make_pdf(invoice))
    Pipeline(sessions, settings).run(document_id)
    document = load(sessions, document_id)
    assert document.error_code == "internal_error"
    assert "secret" not in document.error_message


def test_one_unreadable_page_sends_the_document_to_review(
    sessions, settings, add, make_pdf, rng, monkeypatch
) -> None:
    def lose_page_two(path, options, done=()):
        for page in read_pdf(path, options, done):
            if page.number == 2:
                page.text, page.error = "", "OCR failed"
            yield page

    monkeypatch.setattr(pipeline, "read_pdf", lose_page_two)
    document_id = add(make_pdf(*[make_invoice(rng) for _ in range(3)]))
    Pipeline(sessions, settings).run(document_id)
    assert load(sessions, document_id).status == DocumentStatus.NEEDS_REVIEW


def test_restart_picks_up_interrupted_jobs(sessions, settings, add, make_pdf, rng) -> None:
    waiting = add(make_pdf(make_invoice(rng), name="a.pdf"))
    halfway = add(
        make_pdf(make_invoice(rng), name="b.pdf"), status=DocumentStatus.PROCESSING, heartbeat_at=now()
    )
    queue = LocalQueue(Pipeline(sessions, settings), workers=2)
    assert recover_jobs(sessions, queue, settings, at_startup=True) == 2
    queue._pool.shutdown(wait=True)
    assert load(sessions, waiting).status == DocumentStatus.COMPLETED
    assert load(sessions, halfway).status == DocumentStatus.COMPLETED


def test_watchdog_only_touches_silent_jobs(sessions, settings, add, make_pdf, rng) -> None:
    class Recorder(list):
        submit = list.append

    long_ago = now() - timedelta(hours=2)
    paths = [make_pdf(make_invoice(rng), name=f"{i}.pdf") for i in range(4)]
    add(paths[0])
    add(paths[1], status=DocumentStatus.PROCESSING, heartbeat_at=now())
    dead_worker = add(paths[2], status=DocumentStatus.PROCESSING, heartbeat_at=long_ago)
    lost_message = add(paths[3], created_at=long_ago)
    submitted = Recorder()
    recover_jobs(sessions, submitted, settings)
    assert set(submitted) == {dead_worker, lost_message}
    recover_jobs(sessions, submitted, settings)
    assert len(submitted) == 2  # The next round does not submit them again.


def test_two_workers_cannot_take_the_same_job(sessions, settings, add, make_pdf, rng) -> None:
    document_id = add(make_pdf(*[make_invoice(rng) for _ in range(4)]))
    job = Pipeline(sessions, settings)

    def work() -> None:
        with contextlib.suppress(RetryLater):
            job.run(document_id)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    with sessions() as session:
        assert session.get(Document, document_id).attempts == 1
        assert session.scalar(select(func.count()).select_from(Page)) == 4
        assert session.scalar(select(func.count()).select_from(Invoice)) == 4
