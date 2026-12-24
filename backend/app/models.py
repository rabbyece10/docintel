"""Database tables."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

EMBEDDING_SIZE = 256

Json = JSON().with_variant(JSONB(), "postgresql")
Money = Numeric(18, 4)
Embedding = Vector(EMBEDDING_SIZE).with_variant(JSON(none_as_null=True), "sqlite")


class UtcDateTime(TypeDecorator):
    """A timestamp that is always timezone-aware, also on SQLite, which does not store zones."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return value.replace(tzinfo=UTC) if value and value.tzinfo is None else value


class DocumentStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    NEEDS_REVIEW = "needs_review"
    FAILED = "failed"


class InvoiceStatus(StrEnum):
    VALID = "valid"
    NEEDS_REVIEW = "needs_review"
    APPROVED = "approved"


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


def now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    type_annotation_map = {  # noqa: RUF012
        datetime: UtcDateTime,
        Decimal: Money,
        dict: Json,
        list: Json,
    }


def _document_id() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)


def _invoice_id() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"), index=True)


class Document(Base):
    """An uploaded file and the state of its processing job."""

    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    filename: Mapped[str] = mapped_column(String(255))
    stored_name: Mapped[str] = mapped_column(String(100))
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    size_bytes: Mapped[int]
    kind: Mapped[str] = mapped_column(String(10))
    media_type: Mapped[str] = mapped_column(String(100))
    uploaded_by: Mapped[str] = mapped_column(String(100))

    status: Mapped[str] = mapped_column(String(20), default=DocumentStatus.QUEUED, index=True)
    stage: Mapped[str] = mapped_column(String(20), default="queued")
    page_count: Mapped[int] = mapped_column(default=0)
    pages_done: Mapped[int] = mapped_column(default=0)
    attempts: Mapped[int] = mapped_column(default=0)
    error_code: Mapped[str | None] = mapped_column(String(50))
    error_message: Mapped[str | None] = mapped_column(Text)
    processing_ms: Mapped[int | None]

    created_at: Mapped[datetime] = mapped_column(default=now, index=True)
    heartbeat_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]

    invoices: Mapped[list["Invoice"]] = relationship(
        back_populates="document", order_by="Invoice.position", passive_deletes=True
    )
    events: Mapped[list["ProcessingEvent"]] = relationship(
        order_by="ProcessingEvent.id", passive_deletes=True
    )


class Page(Base):
    """The text of one page, image frame or block of spreadsheet rows."""

    __tablename__ = "pages"
    __table_args__ = (UniqueConstraint("document_id", "number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    number: Mapped[int]
    source: Mapped[str] = mapped_column(String(10))
    text: Mapped[str] = mapped_column(Text)
    confidence: Mapped[float] = mapped_column(Float)
    sheet: Mapped[str | None] = mapped_column(String(100))
    error: Mapped[str | None] = mapped_column(Text)


class Invoice(Base):
    """One extracted invoice. A document can hold many."""

    __tablename__ = "invoices"
    __table_args__ = (
        Index("ix_invoices_supplier_total", "supplier_key", "total"),
        Index("ix_invoices_document_position", "document_id", "position"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    position: Mapped[int]
    page_start: Mapped[int]
    page_end: Mapped[int]

    invoice_number: Mapped[str | None] = mapped_column(String(100))
    invoice_date: Mapped[date | None] = mapped_column(Date, index=True)
    supplier_name: Mapped[str | None] = mapped_column(String(255))
    customer_name: Mapped[str | None] = mapped_column(String(255))
    currency: Mapped[str | None] = mapped_column(String(3))
    subtotal: Mapped[Decimal | None]
    discount: Mapped[Decimal | None]
    shipping: Mapped[Decimal | None]
    tax: Mapped[Decimal | None]
    total: Mapped[Decimal | None]

    # Normalised copies used to find duplicates and to match documents with each other.
    number_key: Mapped[str] = mapped_column(String(100), default="", index=True)
    supplier_key: Mapped[str] = mapped_column(String(255), default="")

    # Confidence, source, page and evidence for each field, and hints from the extractor.
    field_meta: Mapped[dict] = mapped_column(default=dict)
    notes: Mapped[list] = mapped_column(default=list)

    status: Mapped[str] = mapped_column(String(20), default=InvoiceStatus.VALID, index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(default=now)

    document: Mapped[Document] = relationship(back_populates="invoices")
    line_items: Mapped[list["LineItem"]] = relationship(
        order_by="LineItem.position", cascade="all, delete-orphan", passive_deletes=True
    )
    issues: Mapped[list["ValidationIssue"]] = relationship(
        order_by="ValidationIssue.id", cascade="all, delete-orphan", passive_deletes=True
    )
    corrections: Mapped[list["Correction"]] = relationship(
        order_by="Correction.id", cascade="all, delete-orphan", passive_deletes=True
    )

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012


class LineItem(Base):
    __tablename__ = "line_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[uuid.UUID] = _invoice_id()
    position: Mapped[int]
    description: Mapped[str | None] = mapped_column(Text)
    quantity: Mapped[Decimal | None]
    unit_price: Mapped[Decimal | None]
    amount: Mapped[Decimal | None]
    page: Mapped[int | None]


class ValidationIssue(Base):
    __tablename__ = "validation_issues"

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[uuid.UUID] = _invoice_id()
    code: Mapped[str] = mapped_column(String(50), index=True)
    severity: Mapped[str] = mapped_column(String(10))
    field: Mapped[str | None] = mapped_column(String(50))
    message: Mapped[str] = mapped_column(Text)
    expected: Mapped[str | None] = mapped_column(String(100))
    actual: Mapped[str | None] = mapped_column(String(100))
    related_document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL")
    )


class Correction(Base):
    """Audit trail of every manual change."""

    __tablename__ = "corrections"

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[uuid.UUID] = _invoice_id()
    field: Mapped[str] = mapped_column(String(50))
    old_value: Mapped[str | None] = mapped_column(Text)
    new_value: Mapped[str | None] = mapped_column(Text)
    corrected_by: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=now)


class ProcessingEvent(Base):
    """Processing history of a document."""

    __tablename__ = "processing_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[uuid.UUID] = _document_id()
    stage: Mapped[str] = mapped_column(String(20))
    level: Mapped[str] = mapped_column(String(10), default="info")
    message: Mapped[str] = mapped_column(Text)
    duration_ms: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(default=now)


class SearchChunk(Base):
    """Searchable text: one entry per page and one per invoice.

    A page that belongs to an invoice has no embedding, because the invoice entry says what it is
    about much more clearly than a page full of numbers.
    """

    __tablename__ = "search_chunks"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[uuid.UUID] = _document_id()
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("invoices.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(10))
    page_number: Mapped[int | None]
    content: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float] | None] = mapped_column(Embedding)


class CrossCheck(Base):
    """A stored comparison between two sets of documents."""

    __tablename__ = "cross_checks"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    left_documents: Mapped[list]
    right_documents: Mapped[list]
    summary: Mapped[dict]
    results: Mapped[list]
    created_by: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=now, index=True)
