"""Extracted results, manual corrections, approval and CSV export."""

import csv
import io
import uuid
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, selectinload
from sqlalchemy.orm.exc import StaleDataError

from app.api.common import AppSettings, DbSession, Limit, Offset, get_or_404
from app.extraction.normalize import name_key, number_key
from app.formatting import quantity_text, to_text
from app.models import Correction, Document, DocumentStatus, Invoice, InvoiceStatus, LineItem, Page
from app.schemas import (
    ApprovalIn,
    InvoiceCorrection,
    InvoiceDetail,
    InvoiceListItem,
    InvoiceSummary,
    LineItemIn,
    Paged,
)
from app.search import InvoiceFilters, reindex_invoice
from app.security import CurrentUser
from app.validation import apply_issues, find_duplicates, validate

router = APIRouter(prefix="/invoices", tags=["invoices"])

EXPORT_COLUMNS = (
    "invoice_number", "invoice_date", "supplier_name", "customer_name", "currency",
    "subtotal", "discount", "shipping", "tax", "total", "status",
)  # fmt: skip


def invoice_filters(
    supplier: Annotated[str | None, Query(max_length=200)] = None,
    customer: Annotated[str | None, Query(max_length=200)] = None,
    invoice_number: Annotated[str | None, Query(max_length=100)] = None,
    currency: Annotated[str | None, Query(pattern="^[A-Za-z]{3}$")] = None,
    invoice_status: Annotated[InvoiceStatus | None, Query(alias="status")] = None,
    date_from: date | None = None,
    date_to: date | None = None,
    min_total: Decimal | None = None,
    max_total: Decimal | None = None,
) -> InvoiceFilters:
    return InvoiceFilters(
        supplier, customer, invoice_number, currency, invoice_status, date_from, date_to, min_total, max_total
    )


Filters = Annotated[InvoiceFilters, Depends(invoice_filters)]


@router.get("")
def list_invoices(
    session: DbSession, filters: Filters, _: CurrentUser, limit: Limit = 50, offset: Offset = 0
) -> Paged[InvoiceListItem]:
    conditions = filters.conditions()
    total = session.scalar(select(func.count()).select_from(Invoice).where(*conditions)) or 0
    invoices = session.scalars(
        select(Invoice)
        .options(joinedload(Invoice.document))
        .where(*conditions)
        .order_by(Invoice.created_at.desc(), Invoice.document_id, Invoice.position)
        .limit(limit)
        .offset(offset)
    )
    items = [
        InvoiceListItem(**InvoiceSummary.model_validate(i).model_dump(), filename=i.document.filename)
        for i in invoices
    ]
    return Paged(items=items, total=total, limit=limit, offset=offset)


@router.get("/export.csv", response_class=StreamingResponse)
def export_invoices(session: DbSession, filters: Filters, _: CurrentUser) -> StreamingResponse:
    """Download the filtered invoices as CSV."""
    query = (
        select(Invoice)
        .options(joinedload(Invoice.document))
        .where(*filters.conditions())
        .order_by(Invoice.invoice_date, Invoice.id)
        .execution_options(yield_per=500)
    )

    def rows() -> Iterator[str]:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow([*EXPORT_COLUMNS, "source_file", "page"])
        for invoice in session.scalars(query):
            values = [to_text(getattr(invoice, name)) for name in EXPORT_COLUMNS]
            writer.writerow(
                [*map(_safe_cell, values), _safe_cell(invoice.document.filename), invoice.page_start]
            )
            if buffer.tell() > 64_000:
                yield buffer.getvalue()
                buffer.seek(0)
                buffer.truncate()
        yield buffer.getvalue()

    headers = {"Content-Disposition": 'attachment; filename="invoices.csv"'}
    return StreamingResponse(rows(), media_type="text/csv; charset=utf-8", headers=headers)


@router.get("/{invoice_id}")
def get_invoice(invoice_id: uuid.UUID, session: DbSession, _: CurrentUser) -> InvoiceDetail:
    return _detail(session, invoice_id)


@router.patch("/{invoice_id}")
def correct_invoice(
    invoice_id: uuid.UUID,
    correction: InvoiceCorrection,
    session: DbSession,
    settings: AppSettings,
    user: CurrentUser,
) -> InvoiceDetail:
    """Save manual corrections, record them, and validate the invoice again."""
    invoice = _load_for_change(session, invoice_id, correction.version)
    changes = correction.model_dump(exclude_unset=True, exclude={"version", "line_items"})
    field_meta = dict(invoice.field_meta)
    changed = False
    for name, value in changes.items():
        old = getattr(invoice, name)
        if old == value:
            continue
        setattr(invoice, name, value)
        _record(invoice, name, to_text(old), to_text(value), user)
        field_meta[name] = {"confidence": 1.0, "source": "manual", "page": None, "evidence": None}
        changed = True

    if "line_items" in correction.model_fields_set:
        old_rows, new_rows = _rows_text(invoice.line_items), _rows_text(correction.line_items or [])
        if old_rows != new_rows:
            invoice.line_items = [
                LineItem(position=i, **item.model_dump())
                for i, item in enumerate(correction.line_items or [])
            ]
            _record(invoice, "line_items", old_rows, new_rows, user)
            field_meta["line_items"] = {"confidence": 1.0, "source": "manual"}
            changed = True

    if not changed:
        return _detail(session, invoice_id)
    invoice.field_meta = field_meta
    invoice.number_key = number_key(invoice.invoice_number)
    invoice.supplier_key = name_key(invoice.supplier_name)
    session.flush()
    duplicates = find_duplicates(session, [invoice]).get(invoice.id, [])
    apply_issues(invoice, [*validate(invoice, settings), *duplicates])
    reindex_invoice(session, invoice)
    _commit(session, invoice.document_id)
    return _detail(session, invoice_id)


@router.post("/{invoice_id}/approve")
def approve_invoice(
    invoice_id: uuid.UUID, approval: ApprovalIn, session: DbSession, user: CurrentUser
) -> InvoiceDetail:
    """Accept an invoice as it is. Open issues stay visible next to the approval."""
    invoice = _load_for_change(session, invoice_id, approval.version)
    if invoice.status != InvoiceStatus.APPROVED:
        _record(invoice, "status", invoice.status, InvoiceStatus.APPROVED, user)
        invoice.status = InvoiceStatus.APPROVED
        session.flush()
        _commit(session, invoice.document_id)
    return _detail(session, invoice_id)


def _load_for_change(session: Session, invoice_id: uuid.UUID, version: int) -> Invoice:
    invoice = get_or_404(session, Invoice, invoice_id)
    if invoice.version != version:
        raise _conflict()
    if invoice.document.status in (DocumentStatus.QUEUED, DocumentStatus.PROCESSING):
        raise HTTPException(status.HTTP_409_CONFLICT, "The document is being processed again.")
    return invoice


def _commit(session: Session, document_id: uuid.UUID) -> None:
    """Close the document's review once none of its invoices is waiting any more."""
    try:
        session.flush()
        waiting = session.scalar(
            select(func.count()).where(
                Invoice.document_id == document_id, Invoice.status == InvoiceStatus.NEEDS_REVIEW
            )
        )
        unreadable = session.scalar(
            select(func.count()).where(Page.document_id == document_id, Page.error.is_not(None))
        )
        document = session.get_one(Document, document_id)
        open_review = waiting or unreadable
        document.status = DocumentStatus.NEEDS_REVIEW if open_review else DocumentStatus.COMPLETED
        session.commit()
    except StaleDataError as exc:
        session.rollback()
        raise _conflict() from exc


def _conflict() -> HTTPException:
    return HTTPException(
        status.HTTP_409_CONFLICT, "Someone else changed this invoice. Reload it and try again."
    )


def _detail(session: Session, invoice_id: uuid.UUID) -> InvoiceDetail:
    session.expire_all()
    invoice = session.scalar(
        select(Invoice)
        .options(
            joinedload(Invoice.document),
            selectinload(Invoice.line_items),
            selectinload(Invoice.issues),
            selectinload(Invoice.corrections),
        )
        .where(Invoice.id == invoice_id)
    )
    if invoice is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invoice not found.")
    invoice.filename = invoice.document.filename
    return InvoiceDetail.model_validate(invoice)


def _record(invoice: Invoice, field: str, old: str | None, new: str | None, user: str) -> None:
    invoice.corrections.append(Correction(field=field, old_value=old, new_value=new, corrected_by=user))


def _rows_text(items: list[LineItem] | list[LineItemIn]) -> str:
    rows = []
    for item in items:
        quantity = None if item.quantity is None else quantity_text(item.quantity)
        values = (item.description, quantity, to_text(item.unit_price), to_text(item.amount))
        rows.append(" | ".join(value or "-" for value in values))
    return "\n".join(rows)


def _safe_cell(value: str | None) -> str:
    """Stop spreadsheet programs from running text as a formula."""
    text = value or ""
    is_number = text.lstrip("-").replace(".", "", 1).isdigit()
    return f"'{text}" if text[:1] in "=+-@\t\r" and text and not is_number else text
