"""The job that turns an uploaded file into validated, searchable invoices.

Every step commits its own work. If a worker stops halfway through a long document, the next
attempt continues after the last saved page.
"""

import logging
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import timedelta

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.errors import DocumentError, RetryLater, TransientError
from app.extraction.llm import LlmClient
from app.extraction.normalize import name_key, number_key
from app.extraction.schema import FIELDS, ExtractedInvoice
from app.extraction.service import extract_from_pages, extract_from_sheets
from app.models import (
    Document,
    DocumentStatus,
    Invoice,
    InvoiceStatus,
    LineItem,
    Page,
    ProcessingEvent,
    now,
)
from app.processing.images import frame_count, read_image_file
from app.processing.pdf import PdfFile, read_pdf
from app.processing.spreadsheets import Sheet, read_sheets, sheet_pages
from app.processing.types import FileKind, PageContent, PageSource
from app.search import index_document
from app.storage import file_path
from app.validation import apply_issues, find_duplicates, validate

logger = logging.getLogger(__name__)

PAGES_PER_COMMIT = 20
SAVE_LOCK = 7_301_922  # Any fixed number. It makes the duplicate check safe across workers.


class Pipeline:
    def __init__(
        self, sessions: sessionmaker[Session], settings: Settings, llm: LlmClient | None = None
    ) -> None:
        self.sessions = sessions
        self.settings = settings
        self.llm = llm

    def run(self, document_id: uuid.UUID) -> None:
        """Process one document. Running the same job twice is safe.

        Raises RetryLater when the queue should try the same job again.
        """
        attempt = self._claim(document_id)
        if attempt is None:
            return
        started = time.perf_counter()
        try:
            sheets = self._read(document_id)
            invoices = self._extract(document_id, sheets)
            self._save(document_id, invoices, started)
        except DocumentError as exc:
            self._fail(document_id, exc.code, exc.message)
        except TransientError as exc:
            if attempt >= self.settings.max_attempts:
                self._fail(document_id, "service_unavailable", str(exc))
                return
            self._update(document_id, status=DocumentStatus.QUEUED, stage="queued")
            self._log(document_id, "queued", f"{exc} The job will be retried.", level="warning")
            raise RetryLater(self.settings.retry_seconds * 2 ** (attempt - 1)) from exc
        except Exception:
            if self._exists(document_id):  # Otherwise it was deleted while it was processed.
                logger.exception("Unexpected error while processing %s", document_id)
                message = "Processing stopped because of an unexpected error."
                self._fail(document_id, "internal_error", message)

    # --- Steps -------------------------------------------------------------------------------

    def _read(self, document_id: uuid.UUID) -> list[Sheet] | None:
        """Read all pages that are not stored yet. Spreadsheets also return their rows."""
        started = time.perf_counter()
        with self.sessions() as session:
            document = session.get_one(Document, document_id)
            done = set(session.scalars(select(Page.number).where(Page.document_id == document_id)))
        path, kind = file_path(document.stored_name, self.settings), FileKind(document.kind)
        if not path.exists():
            raise DocumentError("file_missing", "The stored file could not be found.")

        sheets = None
        pages: Iterator[PageContent]
        if kind.is_spreadsheet:
            sheets = read_sheets(path, kind, self.settings)
            all_pages = list(sheet_pages(sheets))
            count, pages = len(all_pages), (p for p in all_pages if p.number not in done)
        elif kind is FileKind.PDF:
            with PdfFile(path) as pdf:
                count = pdf.page_count
            if count > self.settings.max_pdf_pages:
                raise DocumentError(
                    "file_too_large", f"PDFs are limited to {self.settings.max_pdf_pages:,} pages."
                )
            pages = read_pdf(path, self.settings, done)
        else:
            count, pages = (
                frame_count(path, self.settings),
                read_image_file(path, self.settings, done),
            )

        self._update(document_id, stage="reading", page_count=count, pages_done=len(done))
        batch: list[PageContent] = []
        for page in pages:
            batch.append(page)
            if len(batch) >= PAGES_PER_COMMIT:
                self._store_pages(document_id, batch)
                batch = []
        self._store_pages(document_id, batch)
        self._check_readable(document_id, count)
        self._log(document_id, "reading", f"Read {count} page(s).", started)
        return sheets

    def _extract(self, document_id: uuid.UUID, sheets: list[Sheet] | None) -> list[ExtractedInvoice]:
        started = time.perf_counter()
        self._update(document_id, stage="extracting")
        if sheets is not None:
            invoices = extract_from_sheets(sheets, self.settings, self.llm)
        else:
            with self.sessions() as session:
                rows = session.scalars(
                    select(Page).where(Page.document_id == document_id).order_by(Page.number)
                )
                pages = [PageContent(r.number, r.text, PageSource(r.source), r.confidence) for r in rows]
            invoices = extract_from_pages(
                pages, self.settings, self.llm, on_progress=self._heartbeat(document_id)
            )
        self._log(document_id, "extracting", f"Found {len(invoices)} invoice(s).", started)
        return invoices

    def _save(self, document_id: uuid.UUID, extracted: list[ExtractedInvoice], started: float) -> None:
        step = time.perf_counter()
        self._update(document_id, stage="validating")
        with self.sessions() as session, session.begin():
            if session.get_bind().dialect.name == "postgresql":
                session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": SAVE_LOCK})
            document = session.get_one(Document, document_id)
            first_saved = session.scalar(
                select(func.min(Invoice.created_at)).where(Invoice.document_id == document_id)
            )
            session.execute(delete(Invoice).where(Invoice.document_id == document_id))
            session.expire_all()

            saved_at = first_saved or now()
            invoices = [
                to_record(document_id, position, item, saved_at) for position, item in enumerate(extracted)
            ]
            session.add_all(invoices)
            session.flush()
            duplicates = find_duplicates(session, invoices)
            for invoice in invoices:
                apply_issues(invoice, [*validate(invoice, self.settings), *duplicates.get(invoice.id, [])])
            session.flush()
            index_document(session, document_id, invoices)

            waiting = sum(i.status == InvoiceStatus.NEEDS_REVIEW for i in invoices)
            unreadable = session.scalar(
                select(func.count()).where(Page.document_id == document_id, Page.error.is_not(None))
            )
            complete = invoices and not waiting and not unreadable
            document.status = DocumentStatus.COMPLETED if complete else DocumentStatus.NEEDS_REVIEW
            document.stage = "done"
            document.finished_at = now()
            document.processing_ms = _elapsed(started)
            document.error_code = document.error_message = None
            message = f"{waiting} of {len(invoices)} invoice(s) need review."
            if not invoices:
                message = "No invoice data was found. The text can still be searched."
            elif unreadable:
                message += f" {unreadable} page(s) could not be read."
            session.add(
                ProcessingEvent(
                    document_id=document_id,
                    stage="validating",
                    level="info" if complete else "warning",
                    message=message,
                    duration_ms=_elapsed(step),
                )
            )

    # --- Job state ---------------------------------------------------------------------------

    def _claim(self, document_id: uuid.UUID) -> int | None:
        """Take the job and return the attempt number, or None when there is nothing to do.

        A job that is already running is only taken over when its worker has gone silent.
        """
        stale = now() - timedelta(seconds=self.settings.stale_after_seconds)
        waiting = Document.status == DocumentStatus.QUEUED
        abandoned = (Document.status == DocumentStatus.PROCESSING) & (Document.heartbeat_at < stale)
        with self.sessions() as session, session.begin():
            claimed = session.execute(
                update(Document)
                .where(Document.id == document_id, or_(waiting, abandoned))
                .values(
                    status=DocumentStatus.PROCESSING,
                    stage="reading",
                    attempts=Document.attempts + 1,
                    heartbeat_at=now(),
                    error_code=None,
                    error_message=None,
                )
            )
            document = session.get(Document, document_id)
        if document is None:
            return None
        if not claimed.rowcount:
            if document.status == DocumentStatus.PROCESSING:
                raise RetryLater(self.settings.stale_after_seconds)
            return None
        if document.attempts > self.settings.max_attempts:  # It keeps crashing the worker.
            self._fail(document_id, "too_many_attempts", "Processing was interrupted too many times.")
            return None
        return document.attempts

    def _fail(self, document_id: uuid.UUID, code: str, message: str) -> None:
        self._update(
            document_id,
            status=DocumentStatus.FAILED,
            stage="failed",
            error_code=code,
            error_message=message,
            finished_at=now(),
        )
        self._log(document_id, "failed", message, level="error")

    def _heartbeat(self, document_id: uuid.UUID, every: float = 5.0) -> Callable[[], None]:
        """Return a function that shows the job is alive without writing on every call."""
        last = time.monotonic()

        def beat() -> None:
            nonlocal last
            if time.monotonic() - last >= every:
                last = time.monotonic()
                self._update(document_id)

        return beat

    def _exists(self, document_id: uuid.UUID) -> bool:
        with self.sessions() as session:
            return session.get(Document, document_id) is not None

    def _update(self, document_id: uuid.UUID, **values: object) -> None:
        with self.sessions() as session, session.begin():
            session.execute(
                update(Document).where(Document.id == document_id).values(heartbeat_at=now(), **values)
            )

    def _log(
        self,
        document_id: uuid.UUID,
        stage: str,
        message: str,
        started: float | None = None,
        level: str = "info",
    ) -> None:
        duration = _elapsed(started) if started is not None else None
        with self.sessions() as session, session.begin():
            session.add(
                ProcessingEvent(
                    document_id=document_id, stage=stage, level=level, message=message, duration_ms=duration
                )
            )

    def _store_pages(self, document_id: uuid.UUID, pages: list[PageContent]) -> None:
        if not pages:
            return
        with self.sessions() as session, session.begin():
            session.add_all(
                Page(
                    document_id=document_id,
                    number=page.number,
                    source=page.source,
                    text=page.text.replace("\x00", ""),
                    confidence=page.confidence,
                    sheet=page.sheet,
                    error=page.error,
                )
                for page in pages
            )
            session.execute(
                update(Document)
                .where(Document.id == document_id)
                .values(pages_done=Document.pages_done + len(pages), heartbeat_at=now())
            )

    def _check_readable(self, document_id: uuid.UUID, count: int) -> None:
        with self.sessions() as session:
            failed = session.scalar(
                select(func.count()).where(Page.document_id == document_id, Page.error.is_not(None))
            )
            has_text = session.scalar(
                select(Page.id).where(Page.document_id == document_id, Page.text != "").limit(1)
            )
        if failed == count:
            raise DocumentError("unreadable", "None of the pages could be read.")
        if has_text is None:
            raise DocumentError("no_text", "No text was found in the document.")


def to_record(
    document_id: uuid.UUID, position: int, extracted: ExtractedInvoice, created_at: object
) -> Invoice:
    values = {name: extracted.get(name) for name in FIELDS}
    for name, limit in (("invoice_number", 100), ("supplier_name", 255), ("customer_name", 255)):
        values[name] = values[name][:limit] if isinstance(values[name], str) else values[name]
    return Invoice(
        id=uuid.uuid4(),
        document_id=document_id,
        position=position,
        page_start=extracted.page_start,
        page_end=extracted.page_end,
        **values,
        number_key=number_key(values["invoice_number"]),
        supplier_key=name_key(values["supplier_name"]),
        field_meta={
            name: {
                "confidence": float(value.confidence),
                "source": value.source,
                "page": value.page,
                "evidence": value.evidence,
            }
            for name, value in extracted.fields.items()
        },
        notes=[{"code": n.code, "message": n.message, "field": n.field} for n in extracted.notes],
        line_items=[
            LineItem(
                position=index,
                description=item.description,
                quantity=item.quantity,
                unit_price=item.unit_price,
                amount=item.amount,
                page=item.page,
            )
            for index, item in enumerate(extracted.line_items)
        ],
        created_at=created_at,
    )


def _elapsed(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)
