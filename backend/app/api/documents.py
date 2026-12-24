"""Uploads, processing status, page content and reprocessing."""

import io
import uuid
from typing import Annotated

from fastapi import APIRouter, File, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import FileResponse
from PIL import Image
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.common import AppSettings, DbSession, Limit, Offset, Queue, get_or_404
from app.config import Settings
from app.errors import DocumentError
from app.models import Correction, Document, DocumentStatus, Invoice, InvoiceStatus, Page
from app.processing.images import load_frame
from app.processing.pdf import PdfFile
from app.processing.types import FileKind
from app.schemas import (
    DocumentDetail,
    DocumentOut,
    DocumentStatusOut,
    EventOut,
    InvoiceSummary,
    Paged,
    PageOut,
    UploadResult,
)
from app.security import CurrentUser
from app.storage import clean_filename, delete_file, file_path, save_upload

router = APIRouter(prefix="/documents", tags=["documents"])

PREVIEW_DPI = 110


@router.post("", status_code=status.HTTP_202_ACCEPTED)
def upload_documents(
    files: Annotated[list[UploadFile], File(description="PDF, JPG, PNG, TIFF, XLSX, XLS or CSV")],
    session: DbSession,
    settings: AppSettings,
    queue: Queue,
    user: CurrentUser,
) -> list[UploadResult]:
    """Accept files and return at once. One bad file does not affect the others."""
    if len(files) > settings.max_files_per_upload:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"Upload at most {settings.max_files_per_upload} files at a time.",
        )
    results = []
    for file in files:
        filename = clean_filename(file.filename)
        try:
            results.append(_accept(session, settings, queue, file, filename, user))
        except DocumentError as exc:
            results.append(
                UploadResult(filename=filename, outcome="rejected", error_code=exc.code, message=exc.message)
            )
    return results


def _accept(
    session: Session, settings: Settings, queue: Queue, file: UploadFile, filename: str, user: str
) -> UploadResult:
    stored = save_upload(file.file, filename, settings)
    document = Document(
        filename=filename,
        stored_name=stored.name,
        sha256=stored.sha256,
        size_bytes=stored.size,
        kind=stored.kind,
        media_type=stored.media_type,
        uploaded_by=user,
    )
    session.add(document)
    try:
        session.commit()
    except IntegrityError:  # The same file is already here.
        session.rollback()
        delete_file(stored.name, settings)
        existing = session.scalars(select(Document).where(Document.sha256 == stored.sha256)).one()
        return UploadResult(
            filename=filename,
            outcome="duplicate",
            document_id=existing.id,
            message=f'This file was already uploaded as "{existing.filename}".',
        )
    queue.submit(document.id)
    return UploadResult(filename=filename, outcome="accepted", document_id=document.id)


@router.get("")
def list_documents(
    session: DbSession,
    _: CurrentUser,
    document_status: Annotated[DocumentStatus | None, Query(alias="status")] = None,
    filename: Annotated[str | None, Query(max_length=200)] = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> Paged[DocumentOut]:
    conditions = []
    if document_status:
        conditions.append(Document.status == document_status)
    if filename:
        conditions.append(Document.filename.icontains(filename, autoescape=True))
    total = session.scalar(select(func.count()).select_from(Document).where(*conditions)) or 0
    documents = session.scalars(
        select(Document)
        .where(*conditions)
        .order_by(Document.created_at.desc(), Document.id)
        .limit(limit)
        .offset(offset)
    ).all()
    counts = _invoice_counts(session, [d.id for d in documents])
    items = [_with_counts(d, counts) for d in documents]
    return Paged(items=items, total=total, limit=limit, offset=offset)


@router.get("/{document_id}")
def get_document(document_id: uuid.UUID, session: DbSession, _: CurrentUser) -> DocumentDetail:
    document = get_or_404(session, Document, document_id)
    summary = _with_counts(document, _invoice_counts(session, [document.id]))
    return DocumentDetail(
        **summary.model_dump(),
        invoices=[InvoiceSummary.model_validate(i) for i in document.invoices],
        events=[EventOut.model_validate(e) for e in document.events],
    )


@router.get("/{document_id}/status")
def get_status(document_id: uuid.UUID, session: DbSession, _: CurrentUser) -> DocumentStatusOut:
    """A small response for clients that poll while a document is processed."""
    return DocumentStatusOut.model_validate(get_or_404(session, Document, document_id))


@router.get("/{document_id}/pages")
def list_pages(
    document_id: uuid.UUID, session: DbSession, _: CurrentUser, limit: Limit = 20, offset: Offset = 0
) -> Paged[PageOut]:
    get_or_404(session, Document, document_id)
    condition = Page.document_id == document_id
    total = session.scalar(select(func.count()).select_from(Page).where(condition)) or 0
    pages = session.scalars(select(Page).where(condition).order_by(Page.number).limit(limit).offset(offset))
    items = [PageOut.model_validate(p) for p in pages]
    return Paged(items=items, total=total, limit=limit, offset=offset)


@router.get("/{document_id}/pages/{number}/image", response_class=Response)
def get_page_image(
    document_id: uuid.UUID, number: int, session: DbSession, settings: AppSettings, _: CurrentUser
) -> Response:
    """Return a page as a picture, so a reviewer can compare it with the extracted values."""
    document = get_or_404(session, Document, document_id)
    kind = FileKind(document.kind)
    if kind.is_spreadsheet or not 1 <= number <= max(document.page_count, 1):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This page has no picture.")
    path = file_path(document.stored_name, settings)
    try:
        if kind is FileKind.PDF:
            with PdfFile(path) as pdf:
                picture = Image.fromarray(pdf.render(number - 1, PREVIEW_DPI))
        else:
            picture = Image.fromarray(load_frame(path, number - 1, settings))
            picture.thumbnail((1400, 2000))
    except (DocumentError, FileNotFoundError) as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The page cannot be shown.") from exc
    buffer = io.BytesIO()
    picture.save(buffer, "PNG")
    return Response(
        buffer.getvalue(), media_type="image/png", headers={"Cache-Control": "private, max-age=3600"}
    )


@router.get("/{document_id}/file", response_class=FileResponse)
def download_file(
    document_id: uuid.UUID, session: DbSession, settings: AppSettings, _: CurrentUser
) -> FileResponse:
    document = get_or_404(session, Document, document_id)
    path = file_path(document.stored_name, settings)
    if not path.exists():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The stored file is missing.")
    return FileResponse(path, media_type=document.media_type, filename=document.filename)


@router.post("/{document_id}/reprocess", status_code=status.HTTP_202_ACCEPTED)
def reprocess_document(
    document_id: uuid.UUID,
    session: DbSession,
    queue: Queue,
    _: CurrentUser,
    read_again: Annotated[bool, Query(description="Discard the stored text and read the file again")] = False,
    discard_corrections: Annotated[bool, Query(description="Allow manual corrections to be lost")] = False,
) -> DocumentStatusOut:
    """Run a document again. A failed job continues after its last saved page."""
    document = get_or_404(session, Document, document_id)
    if document.status in (DocumentStatus.QUEUED, DocumentStatus.PROCESSING):
        raise HTTPException(status.HTTP_409_CONFLICT, "The document is already being processed.")
    corrected = session.scalar(
        select(Correction.id).join(Invoice).where(Invoice.document_id == document_id).limit(1)
    )
    if corrected and not discard_corrections:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This document has manual corrections. Send discard_corrections=true to replace them.",
        )
    unreadable = Page.error.is_not(None)
    session.execute(
        delete(Page).where(Page.document_id == document_id, *([] if read_again else [unreadable]))
    )
    document.status = DocumentStatus.QUEUED
    document.stage = "queued"
    document.attempts = 0
    document.error_code = document.error_message = None
    session.commit()
    queue.submit(document.id)
    return DocumentStatusOut.model_validate(document)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(
    document_id: uuid.UUID, session: DbSession, settings: AppSettings, _: CurrentUser
) -> None:
    document = get_or_404(session, Document, document_id)
    session.delete(document)
    session.commit()
    delete_file(document.stored_name, settings)


def _invoice_counts(session: Session, ids: list[uuid.UUID]) -> dict[uuid.UUID, tuple[int, int]]:
    review = func.count().filter(Invoice.status == InvoiceStatus.NEEDS_REVIEW)
    rows = session.execute(
        select(Invoice.document_id, func.count(), review)
        .where(Invoice.document_id.in_(ids))
        .group_by(Invoice.document_id)
    )
    return {document_id: (count, waiting) for document_id, count, waiting in rows}


def _with_counts(document: Document, counts: dict[uuid.UUID, tuple[int, int]]) -> DocumentOut:
    result = DocumentOut.model_validate(document)
    result.invoice_count, result.review_count = counts.get(document.id, (0, 0))
    return result
