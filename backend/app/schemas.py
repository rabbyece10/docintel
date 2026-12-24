"""Request and response models of the REST API."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, StringConstraints

from app.formatting import amount_text, quantity_text
from app.models import DocumentStatus, InvoiceStatus, Severity

# Amounts travel as strings so that no client rounds them through floating point.
Amount = Annotated[Decimal, PlainSerializer(amount_text, return_type=str, when_used="json")]
Quantity = Annotated[Decimal, PlainSerializer(quantity_text, return_type=str, when_used="json")]
InputAmount = Annotated[Decimal, Field(max_digits=18, decimal_places=4)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class ApiModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class UploadResult(ApiModel):
    filename: str
    outcome: Literal["accepted", "duplicate", "rejected"]
    document_id: uuid.UUID | None = None
    error_code: str | None = None
    message: str | None = None


class DocumentStatusOut(ApiModel):
    id: uuid.UUID
    status: DocumentStatus
    stage: str
    page_count: int
    pages_done: int
    attempts: int
    error_code: str | None
    error_message: str | None
    processing_ms: int | None


class DocumentOut(DocumentStatusOut):
    filename: str
    kind: str
    size_bytes: int
    uploaded_by: str
    created_at: datetime
    finished_at: datetime | None
    invoice_count: int = 0
    review_count: int = 0


class EventOut(ApiModel):
    stage: str
    level: str
    message: str
    duration_ms: int | None
    created_at: datetime


class InvoiceSummary(ApiModel):
    id: uuid.UUID
    document_id: uuid.UUID
    position: int
    page_start: int
    page_end: int
    invoice_number: str | None
    invoice_date: date | None
    supplier_name: str | None
    customer_name: str | None
    currency: str | None
    total: Amount | None
    status: InvoiceStatus


class InvoiceListItem(InvoiceSummary):
    filename: str


class DocumentDetail(DocumentOut):
    invoices: list[InvoiceSummary]
    events: list[EventOut]


class PageOut(ApiModel):
    number: int
    source: str
    text: str
    confidence: float
    sheet: str | None
    error: str | None


class FieldMeta(BaseModel):
    confidence: float
    source: str
    page: int | None = None
    evidence: str | None = None


class LineItemOut(ApiModel):
    description: str | None
    quantity: Quantity | None
    unit_price: Amount | None
    amount: Amount | None
    page: int | None


class IssueOut(ApiModel):
    code: str
    severity: Severity
    field: str | None
    message: str
    expected: str | None
    actual: str | None
    related_document_id: uuid.UUID | None


class CorrectionOut(ApiModel):
    field: str
    old_value: str | None
    new_value: str | None
    corrected_by: str
    created_at: datetime


class InvoiceDetail(InvoiceSummary):
    filename: str
    subtotal: Amount | None
    discount: Amount | None
    shipping: Amount | None
    tax: Amount | None
    line_items: list[LineItemOut]
    issues: list[IssueOut]
    corrections: list[CorrectionOut]
    field_meta: dict[str, FieldMeta]
    version: int


class LineItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = None
    quantity: InputAmount | None = None
    unit_price: InputAmount | None = None
    amount: InputAmount | None = None


class InvoiceCorrection(BaseModel):
    """Only the fields that are sent are changed. Send null to clear a field."""

    model_config = ConfigDict(extra="forbid")

    version: int = Field(description="The version you were looking at. Protects against lost updates.")
    invoice_number: Annotated[Name, Field(max_length=100)] | None = None
    invoice_date: date | None = None
    supplier_name: Name | None = None
    customer_name: Name | None = None
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")] | None = None
    subtotal: InputAmount | None = None
    discount: InputAmount | None = None
    shipping: InputAmount | None = None
    tax: InputAmount | None = None
    total: InputAmount | None = None
    line_items: Annotated[list[LineItemIn], Field(max_length=5000)] | None = None


class ApprovalIn(BaseModel):
    version: int


class SearchHit(BaseModel):
    document_id: uuid.UUID
    filename: str
    page_number: int | None
    invoice: InvoiceSummary | None
    snippet: str
    score: float
    matched_by: list[str]


class CrossCheckIn(BaseModel):
    left_document_ids: Annotated[list[uuid.UUID], Field(min_length=1, max_length=200)]
    right_document_ids: Annotated[list[uuid.UUID], Field(min_length=1, max_length=200)]


class CrossCheckSummary(ApiModel):
    id: uuid.UUID
    left_documents: list[dict]
    right_documents: list[dict]
    summary: dict[str, int]
    created_by: str
    created_at: datetime


class CrossCheckDetail(CrossCheckSummary):
    results: list[dict]


class Paged[T](BaseModel):
    """One page of a longer list."""

    items: list[T]
    total: int
    limit: int
    offset: int


class Stats(BaseModel):
    documents: dict[str, int]
    invoices: dict[str, int]
    pages: int
    average_processing_ms: int | None
